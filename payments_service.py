import hashlib
import hmac
import json
import secrets
from datetime import datetime, time, timedelta, timezone
from urllib.parse import quote, urlparse

import requests

import config
from db import utcnow


class PaymentServiceError(Exception):
    """Safe, user-facing payment-provider failure."""


def verify_paystack_signature(raw_body: bytes, signature_header: str, secret_key: str) -> bool:
    if not isinstance(raw_body, bytes) or not signature_header or not secret_key:
        return False
    expected = hmac.new(
        secret_key.encode("utf-8"), raw_body, hashlib.sha512
    ).hexdigest()
    return hmac.compare_digest(expected, signature_header.strip())


def _credentials(secret_key=None, base_url=None):
    secret_key = config.PAYSTACK_SECRET_KEY if secret_key is None else secret_key
    base_url = config.PAYSTACK_BASE_URL if base_url is None else base_url
    if not secret_key:
        raise PaymentServiceError("Online checkout is not configured yet.")
    parsed = urlparse(base_url)
    if parsed.scheme != "https" or not parsed.netloc:
        raise PaymentServiceError("Payment provider configuration is unavailable.")
    return secret_key, base_url.rstrip("/")


def _provider_json(response, expected_message):
    try:
        response.raise_for_status()
        payload = response.json()
    except (requests.RequestException, ValueError):
        raise PaymentServiceError(expected_message) from None
    if not isinstance(payload, dict) or payload.get("status") is not True:
        raise PaymentServiceError(expected_message)
    return payload


def initialize_transaction(
    email,
    amount_minor,
    currency,
    reference,
    callback_url,
    metadata=None,
    *,
    secret_key=None,
    base_url=None,
):
    secret_key, base_url = _credentials(secret_key, base_url)
    payload = {
        "email": email,
        "amount": int(amount_minor),
        "currency": currency,
        "reference": reference,
        "callback_url": callback_url,
        "metadata": metadata or {},
    }
    try:
        response = requests.post(
            f"{base_url}/transaction/initialize",
            json=payload,
            headers={"Authorization": f"Bearer {secret_key}", "Content-Type": "application/json"},
            timeout=15,
        )
    except requests.RequestException:
        raise PaymentServiceError("The payment provider could not be reached. Please try again.") from None
    body = _provider_json(response, "The payment provider could not start checkout.")
    data = body.get("data")
    if not isinstance(data, dict):
        raise PaymentServiceError("The payment provider returned an invalid checkout response.")
    return data


def verify_transaction(reference, *, secret_key=None, base_url=None):
    secret_key, base_url = _credentials(secret_key, base_url)
    safe_reference = quote(str(reference), safe="")
    try:
        response = requests.get(
            f"{base_url}/transaction/verify/{safe_reference}",
            headers={"Authorization": f"Bearer {secret_key}", "Content-Type": "application/json"},
            timeout=15,
        )
    except requests.RequestException:
        raise PaymentServiceError("The payment provider could not verify this transaction.") from None
    body = _provider_json(response, "The payment provider could not verify this transaction.")
    data = body.get("data")
    if not isinstance(data, dict):
        raise PaymentServiceError("The payment provider returned an invalid verification response.")
    return data


def _json_access(value):
    try:
        grants = json.loads(value or "[]")
    except (TypeError, json.JSONDecodeError):
        raise PaymentServiceError("Existing access records could not be safely updated.") from None
    if not isinstance(grants, list):
        raise PaymentServiceError("Existing access records could not be safely updated.")
    return grants


def _parse_expiry(value):
    if not value:
        return None
    try:
        if len(str(value)) == 10:
            parsed = datetime.combine(
                datetime.fromisoformat(value).date(), time.max, tzinfo=timezone.utc
            )
        else:
            parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        raise PaymentServiceError("Existing access expiry could not be safely updated.") from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _track_expiry(grants, track, user):
    matching = []
    permanent = False
    for grant in grants:
        if grant == track:
            permanent = True
        elif isinstance(grant, dict) and grant.get("track") == track:
            matching.append(grant)
            if not grant.get("expires_at"):
                permanent = True
    if track == user["primary_track"] and user["plan_tier"] == "paid":
        if not user["access_expires_at"]:
            permanent = True
        else:
            expiry = _parse_expiry(user["access_expires_at"])
            if expiry:
                matching.append({"track": track, "expires_at": expiry.isoformat()})
    if permanent:
        return None, True, matching
    expiries = [
        expiry for expiry in (_parse_expiry(item.get("expires_at")) for item in matching)
        if expiry is not None
    ]
    return (max(expiries) if expiries else None), False, matching


def _extend_user_access(conn, user_id, tracks, days, set_paid=False):
    user = conn.execute(
        """SELECT id,primary_track,plan_tier,access_expires_at,active_track_access_json
           FROM users WHERE id=?""",
        (user_id,),
    ).fetchone()
    if not user:
        raise PaymentServiceError("The payment account could not be found.")
    grants = _json_access(user["active_track_access_json"])
    now = datetime.now(timezone.utc)
    updated = []
    updated_expiries = {}
    for track in tracks:
        expiry, permanent, matching = _track_expiry(grants, track, user)
        if permanent:
            updated.append(track)
            updated_expiries[track] = None
            continue
        base = max(now, expiry) if expiry else now
        new_expiry = base + timedelta(days=days)
        updated.append({
            "track": track,
            "expires_at": new_expiry.isoformat(),
            "granted_at": now.isoformat(),
            "source": "payment",
        })
        updated_expiries[track] = new_expiry.isoformat()
    track_set = set(tracks)
    preserved = [
        grant for grant in grants
        if not (
            isinstance(grant, str) and grant in track_set
            or isinstance(grant, dict) and grant.get("track") in track_set
        )
    ]
    merged = preserved + updated
    primary_expiry = user["access_expires_at"]
    if user["primary_track"] in updated_expiries:
        primary_expiry = updated_expiries[user["primary_track"]]
    elif (
        set_paid
        and user["primary_track"] in {"teas7", "hesi_a2"}
        and user["plan_tier"] != "paid"
        and not primary_expiry
    ):
        primary_expiry = (now - timedelta(seconds=1)).isoformat()
    plan_tier = "paid" if set_paid else user["plan_tier"]
    conn.execute(
        """UPDATE users SET active_track_access_json=?,access_expires_at=?,plan_tier=?
           WHERE id=?""",
        (json.dumps(merged, ensure_ascii=False), primary_expiry, plan_tier, user_id),
    )
    return updated_expiries


def _payment_tracks(track):
    if track == "bundle":
        return ("teas7", "hesi_a2")
    if track in {"teas7", "hesi_a2"}:
        return (track,)
    raise PaymentServiceError("This payment does not match an available study track.")


def fulfill_payment(conn, reference, verified_payload, raw_webhook_json=None):
    conn.execute("BEGIN IMMEDIATE")
    try:
        payment = conn.execute(
            "SELECT * FROM payments WHERE reference=?", (reference,)
        ).fetchone()
        if not payment:
            conn.rollback()
            return "not_found", None
        if payment["status"] == "success":
            conn.rollback()
            return "already_processed", payment
        if payment["status"] != "pending" or not isinstance(verified_payload, dict):
            conn.rollback()
            return "rejected", payment
        try:
            amount = int(verified_payload.get("amount"))
            expected_amount = int(payment["amount_minor"])
        except (TypeError, ValueError, OverflowError):
            conn.rollback()
            return "rejected", payment
        if (
            verified_payload.get("status") != "success"
            or verified_payload.get("currency") != payment["currency"]
            or amount < expected_amount
            or verified_payload.get("reference") != reference
        ):
            conn.rollback()
            return "rejected", payment
        tracks = _payment_tracks(payment["track"])
        user = conn.execute(
            "SELECT id FROM users WHERE id=?", (payment["user_id"],)
        ).fetchone()
        if not user:
            conn.rollback()
            return "rejected", payment
        now = datetime.now(timezone.utc).isoformat()
        encoded_webhook = raw_webhook_json
        if isinstance(encoded_webhook, (dict, list)):
            encoded_webhook = json.dumps(encoded_webhook, ensure_ascii=False)
        channel = verified_payload.get("channel")
        if not channel and isinstance(verified_payload.get("data"), dict):
            channel = verified_payload["data"].get("channel")
        conn.execute(
            """UPDATE payments SET status='success',verified_at=?,raw_webhook_json=?,channel=COALESCE(channel,?)
               WHERE id=? AND status='pending'""",
            (now, encoded_webhook, channel, payment["id"]),
        )
        _extend_user_access(
            conn, payment["user_id"], tracks, int(payment["access_days"]), set_paid=True
        )
        referral = conn.execute(
            """SELECT id,referrer_user_id FROM referrals
               WHERE referred_user_id=? AND status='pending'""",
            (payment["user_id"],),
        ).fetchone()
        if referral:
            referrer = conn.execute(
                "SELECT id,primary_track,active_track_access_json FROM users WHERE id=?",
                (referral["referrer_user_id"],),
            ).fetchone()
            if referrer:
                referrer_tracks = {
                    track for track in _payment_tracks(referrer["primary_track"])
                } if referrer["primary_track"] in {"teas7", "hesi_a2"} else set()
                for grant in _json_access(referrer["active_track_access_json"]):
                    if isinstance(grant, str) and grant in {"teas7", "hesi_a2"}:
                        referrer_tracks.add(grant)
                    elif isinstance(grant, dict) and grant.get("track") in {"teas7", "hesi_a2"}:
                        referrer_tracks.add(grant["track"])
                if referrer_tracks and config.REFERRAL_BONUS_DAYS:
                    _extend_user_access(
                        conn, referrer["id"], tuple(sorted(referrer_tracks)),
                        config.REFERRAL_BONUS_DAYS,
                    )
                conn.execute(
                    """UPDATE referrals SET status='rewarded',bonus_days_awarded=?,
                       rewarded_at=?
                       WHERE id=? AND status='pending'""",
                    (config.REFERRAL_BONUS_DAYS, utcnow(), referral["id"]),
                )
        conn.commit()
        updated_payment = conn.execute(
            "SELECT * FROM payments WHERE id=?", (payment["id"],)
        ).fetchone()
        return "processed", updated_payment
    except Exception:
        conn.rollback()
        raise


def new_payment_reference():
    return "PFNE-" + secrets.token_hex(12).upper()
