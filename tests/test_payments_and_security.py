import hashlib
import hmac
import json
import secrets
from datetime import datetime, timedelta, timezone

import pytest

import config
from db import get_db, utcnow
from payments_service import fulfill_payment, verify_paystack_signature
from routes.student import user_has_track_access


def _create_user(app, *, role="student", track="teas7", access=None,
                 plan_tier="free", expires_at=None, email=None):
    token = secrets.token_urlsafe(24)
    with app.app_context():
        db = get_db()
        cursor = db.execute(
            """INSERT INTO users
               (email,full_name,role,primary_track,active_track_access_json,plan_tier,
                access_expires_at,active_session_token,created_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                email or f"{secrets.token_hex(6)}@example.test",
                "Payment Student", role, track, json.dumps(access or []),
                plan_tier, expires_at, token, utcnow(),
            ),
        )
        db.commit()
        return cursor.lastrowid, token


def _login(client, user_id, token, role="student"):
    with client.session_transaction() as browser_session:
        browser_session["user_id"] = user_id
        browser_session["session_token"] = token
        browser_session["role"] = role


def _pending_payment(app, user_id, *, track="teas7", amount=8900,
                     currency="USD", days=60, reference=None):
    reference = reference or "PFNE-" + secrets.token_hex(8).upper()
    with app.app_context():
        get_db().execute(
            """INSERT INTO payments
               (user_id,reference,track,plan_name,amount_minor,currency,access_days,status,created_at)
               VALUES (?,?,?,?,?,?,?,'pending',?)""",
            (user_id, reference, track, "60 Days Access", amount, currency, days, utcnow()),
        )
        get_db().commit()
    return reference


def _signed_payload(reference, secret, *, track="teas7", status="success",
                    amount=8900, currency="USD"):
    payload = {
        "event": "charge.success",
        "data": {
            "reference": reference,
            "status": status,
            "amount": amount,
            "currency": currency,
            "metadata": {"track": track},
        },
    }
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    signature = hmac.new(secret.encode("utf-8"), raw, hashlib.sha512).hexdigest()
    return raw, signature


class _ProviderResponse:
    def __init__(self, data, status_code=200):
        self.payload = data
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError("provider error")

    def json(self):
        return self.payload


def test_checkout_uses_server_catalog_and_handles_unconfigured_provider(app, monkeypatch):
    user_id, token = _create_user(app)
    client = app.test_client()
    _login(client, user_id, token)
    app.config["PAYSTACK_SECRET_KEY"] = "test-paystack-secret-placeholder"
    captured = {}
    pricing = client.get("/pricing?track=hesi_a2").get_data(as_text=True)
    assert 'action="/billing/checkout"' in pricing
    assert 'name="csrf_token"' in pricing
    assert 'name="track" value="hesi_a2"' in pricing

    def initialize(url, **kwargs):
        captured["url"] = url
        captured["kwargs"] = kwargs
        return _ProviderResponse({
            "status": True,
            "data": {"authorization_url": "https://checkout.paystack.com/one-time"},
        })

    monkeypatch.setattr("payments_service.requests.post", initialize)
    response = client.post(
        "/billing/checkout",
        data={
            "plan_id": "days_60",
            "track": "hesi_a2",
            "amount_minor": "1",
            "currency": "KES",
            "access_days": "1",
        },
    )
    assert response.status_code == 302
    assert response.location == "https://checkout.paystack.com/one-time"
    assert captured["url"].endswith("/transaction/initialize")
    assert captured["kwargs"]["timeout"] == 15
    assert captured["kwargs"]["headers"]["Authorization"] == "Bearer test-paystack-secret-placeholder"
    assert captured["kwargs"]["json"]["amount"] == 8900
    assert captured["kwargs"]["json"]["currency"] == "USD"
    assert captured["kwargs"]["json"]["callback_url"] == (
        config.SITE_CONFIG["canonical_base_url"].rstrip("/") + "/billing/callback"
    )
    with app.app_context():
        pending = get_db().execute(
            "SELECT amount_minor,currency,access_days,track,status,reference FROM payments"
        ).fetchone()
        assert tuple(pending[:5]) == (8900, "USD", 60, "hesi_a2", "pending")
        assert pending["reference"].startswith("PFNE-")

    teas_checkout = client.post(
        "/billing/checkout", data={"plan_id": "days_30", "track": "teas7"}
    )
    assert teas_checkout.status_code == 302
    assert teas_checkout.location == "https://checkout.paystack.com/one-time"
    bundle_checkout = client.post(
        "/billing/checkout", data={"plan_id": "days_30", "track": "bundle"}
    )
    assert bundle_checkout.status_code == 400
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM payments").fetchone()[0] == 2

    app.config["PAYSTACK_SECRET_KEY"] = ""
    unavailable = client.post(
        "/billing/checkout", data={"plan_id": "days_30", "track": "teas7"}
    )
    assert unavailable.status_code == 302
    message = client.get("/pricing?track=teas7").get_data(as_text=True)
    assert "Online checkout is not configured yet." in message
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM payments").fetchone()[0] == 2


@pytest.mark.parametrize("track", ["teas7", "hesi_a2", "bundle"])
def test_signed_success_webhook_unlocks_only_ordered_tracks_and_rewards_once(app, track):
    secret = "test-paystack-webhook-secret"
    app.config["PAYSTACK_SECRET_KEY"] = secret
    buyer_id, _ = _create_user(app, track="teas7")
    referrer_expiry = (datetime.now(timezone.utc) + timedelta(days=5)).isoformat()
    referrer_id, _ = _create_user(
        app,
        track="teas7",
        access=[{"track": "teas7", "expires_at": referrer_expiry}],
        plan_tier="paid",
        expires_at=referrer_expiry,
    )
    reference = _pending_payment(app, buyer_id, track=track)
    with app.app_context():
        get_db().execute(
            """INSERT INTO referrals
               (referrer_user_id,referred_user_id,status,created_at)
               VALUES (?,?,'pending',?)""",
            (referrer_id, buyer_id, utcnow()),
        )
        get_db().commit()
    raw, signature = _signed_payload(reference, secret, track=track)
    client = app.test_client()
    response = client.post(
        "/webhooks/paystack",
        data=raw,
        content_type="application/json",
        headers={"x-paystack-signature": signature},
    )
    assert response.status_code == 200
    assert response.json["status"] == "processed"
    with app.app_context():
        db = get_db()
        buyer = db.execute("SELECT * FROM users WHERE id=?", (buyer_id,)).fetchone()
        referrer = db.execute("SELECT * FROM users WHERE id=?", (referrer_id,)).fetchone()
        payment = db.execute("SELECT * FROM payments WHERE reference=?", (reference,)).fetchone()
        referral = db.execute("SELECT * FROM referrals WHERE referred_user_id=?", (buyer_id,)).fetchone()
        allowed = {"teas7", "hesi_a2"} if track == "bundle" else {track}
        assert {candidate for candidate in ("teas7", "hesi_a2") if user_has_track_access(buyer, candidate)} == allowed
        assert buyer["plan_tier"] == "paid"
        assert payment["status"] == "success"
        assert payment["verified_at"]
        assert json.loads(payment["raw_webhook_json"])["event"] == "charge.success"
        assert referral["status"] == "rewarded"
        assert referral["bonus_days_awarded"] == config.REFERRAL_BONUS_DAYS
        first_buyer_access = buyer["active_track_access_json"]
        first_buyer_expiry = buyer["access_expires_at"]
        first_referrer_access = referrer["active_track_access_json"]
        first_referrer_expiry = referrer["access_expires_at"]
    replay = client.post(
        "/webhooks/paystack", data=raw, content_type="application/json",
        headers={"x-paystack-signature": signature},
    )
    assert replay.status_code == 200
    assert replay.json["status"] == "already_processed"
    with app.app_context():
        buyer = get_db().execute("SELECT * FROM users WHERE id=?", (buyer_id,)).fetchone()
        referrer = get_db().execute("SELECT * FROM users WHERE id=?", (referrer_id,)).fetchone()
        assert buyer["active_track_access_json"] == first_buyer_access
        assert buyer["access_expires_at"] == first_buyer_expiry
        assert referrer["active_track_access_json"] == first_referrer_access
        assert referrer["access_expires_at"] == first_referrer_expiry


def test_missing_invalid_signature_and_payment_mismatch_leave_access_unchanged(app):
    secret = "test-paystack-signature-secret"
    app.config["PAYSTACK_SECRET_KEY"] = secret
    user_id, _ = _create_user(app)
    reference = _pending_payment(app, user_id)
    client = app.test_client()
    assert client.post("/webhooks/paystack", data=b"{}", content_type="application/json").status_code == 401
    invalid = client.post(
        "/webhooks/paystack", data=b"{}", content_type="application/json",
        headers={"x-paystack-signature": "bad-signature"},
    )
    assert invalid.status_code == 401
    with app.app_context():
        db = get_db()
        assert db.execute("SELECT status FROM payments WHERE reference=?", (reference,)).fetchone()["status"] == "pending"
        user = db.execute("SELECT active_track_access_json,plan_tier FROM users WHERE id=?", (user_id,)).fetchone()
        assert user["active_track_access_json"] == "[]"
        assert user["plan_tier"] == "free"
        result, _ = fulfill_payment(
            db, reference,
            {"reference": reference, "status": "success", "amount": 8900, "currency": "KES"},
        )
        assert result == "rejected"
        db.rollback()
    raw, signature = _signed_payload(reference, secret, amount=8899)
    mismatch = client.post(
        "/webhooks/paystack", data=raw, content_type="application/json",
        headers={"x-paystack-signature": signature},
    )
    assert mismatch.status_code == 400
    with app.app_context():
        db = get_db()
        assert db.execute("SELECT status FROM payments WHERE reference=?", (reference,)).fetchone()["status"] == "pending"
        assert db.execute("SELECT plan_tier FROM users WHERE id=?", (user_id,)).fetchone()["plan_tier"] == "free"


def test_checkout_enforces_csrf_but_signed_webhook_is_exempt(tmp_path, monkeypatch):
    monkeypatch.setenv("FLASK_ENV", "development")
    from app import create_app

    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "csrf-payments-secret-at-least-32-characters",
        "DATABASE": str(tmp_path / "csrf-payments.db"),
        "UPLOAD_DIR": str(tmp_path / "uploads"),
        "FLASK_ENV": "development",
        "WTF_CSRF_ENABLED": True,
        "RATELIMIT_ENABLED": False,
        "PAYSTACK_SECRET_KEY": "test-paystack-csrf-secret",
    })
    user_id, token = _create_user(app)
    client = app.test_client()
    _login(client, user_id, token)
    denied = client.post(
        "/billing/checkout", data={"plan_id": "days_30", "track": "teas7"}
    )
    assert denied.status_code == 400
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM payments").fetchone()[0] == 0
    reference = _pending_payment(app, user_id, days=30, amount=5900)
    raw, signature = _signed_payload(reference, app.config["PAYSTACK_SECRET_KEY"], amount=5900)
    webhook = client.post(
        "/webhooks/paystack", data=raw, content_type="application/json",
        headers={"x-paystack-signature": signature},
    )
    assert webhook.status_code == 200
    assert webhook.json["status"] == "processed"


def test_callback_verifies_owned_transaction_and_billing_shows_history(app, monkeypatch):
    app.config["PAYSTACK_SECRET_KEY"] = "test-paystack-callback-secret"
    user_id, token = _create_user(app)
    reference = _pending_payment(app, user_id, days=30, amount=5900)
    monkeypatch.setattr(
        "payments_service.requests.get",
        lambda *args, **kwargs: _ProviderResponse({
            "status": True,
            "data": {
                "reference": reference, "status": "success",
                "amount": 5900, "currency": "USD",
            },
        }),
    )
    client = app.test_client()
    _login(client, user_id, token)
    response = client.get(f"/billing/callback?reference={reference}")
    assert response.status_code == 302
    assert response.location.endswith("/student/billing")
    billing = client.get("/student/billing")
    assert billing.status_code == 200
    assert reference in billing.get_data(as_text=True)
    other_id, other_token = _create_user(app)
    other_client = app.test_client()
    _login(other_client, other_id, other_token)
    assert other_client.get(f"/billing/callback?reference={reference}").status_code == 404


@pytest.mark.parametrize("secret", [None, "short"])
def test_production_app_rejects_missing_or_short_secret_key(tmp_path, monkeypatch, secret):
    monkeypatch.setenv("FLASK_ENV", "development")
    if secret is None:
        monkeypatch.delenv("SECRET_KEY", raising=False)
    else:
        monkeypatch.setenv("SECRET_KEY", secret)
    from app import create_app

    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        create_app({
            "TESTING": True,
            "FLASK_ENV": "production",
            "DATABASE": str(tmp_path / "production.db"),
            "SECRET_KEY": secret,
        })


def test_production_bootstrap_rejects_weak_admin_password(tmp_path, monkeypatch):
    monkeypatch.setenv("FLASK_ENV", "development")
    monkeypatch.setenv("ADMIN_EMAIL", "admin@example.test")
    monkeypatch.setenv("ADMIN_PASSWORD", "password123")
    monkeypatch.setenv("ADMIN_NAME", "Admin")
    from app import create_app

    with pytest.raises(RuntimeError, match="ADMIN_PASSWORD is too weak"):
        create_app({
            "TESTING": True,
            "FLASK_ENV": "production",
            "SECRET_KEY": "production-test-secret-at-least-32-characters",
            "DATABASE": str(tmp_path / "weak-admin.db"),
        })


def test_paystack_signature_uses_hmac_sha512_and_constant_time_match():
    raw = b'{"event":"charge.success"}'
    secret = "test-secret"
    signature = hmac.new(secret.encode(), raw, hashlib.sha512).hexdigest()
    assert verify_paystack_signature(raw, signature, secret)
    assert not verify_paystack_signature(raw + b" ", signature, secret)
    assert not verify_paystack_signature(raw, "", secret)

