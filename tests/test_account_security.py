import hashlib
import json
import os
import re
import secrets
from datetime import datetime, timedelta, timezone

import bcrypt
import pyotp
from db import get_db, utcnow


def _insert_user(app, email, role="student", password="student-pass-123", **fields):
    with app.app_context():
        db = get_db()
        referral_code = fields.get("referral_code")
        cursor = db.execute(
            """INSERT INTO users
               (email, password_hash, role, primary_track, referral_code, active_session_token,
                totp_secret, totp_enabled, backup_codes_json, is_active, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)""",
            (
                email,
                bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode(),
                role,
                fields.get("primary_track"),
                referral_code,
                fields.get("active_session_token"),
                fields.get("totp_secret"),
                fields.get("totp_enabled", 0),
                json.dumps(fields.get("backup_codes", [])),
                utcnow(),
            ),
        )
        db.commit()
        return cursor.lastrowid


def _user(app, user_id):
    with app.app_context():
        return dict(get_db().execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone())


def _register(client, email="student@example.com", **overrides):
    payload = {
        "email": email,
        "password": "student-pass-123",
        "password_confirm": "student-pass-123",
        "full_name": "Avery Student",
        "track": "teas7",
    }
    payload.update(overrides)
    return client.post("/register", data=payload)


def _enable_2fa(app, client, user_id):
    setup = client.get("/account/security")
    assert setup.status_code == 200
    assert "<svg" in setup.get_data(as_text=True)
    with client.session_transaction() as session:
        secret = session["totp_enroll_secret"]
    response = client.post(
        "/account/security",
        data={"action": "enable", "code": pyotp.TOTP(secret).now()},
    )
    assert response.status_code == 200
    codes = re.findall(
        r'<li><code>([A-F0-9]+)</code></li>', response.get_data(as_text=True)
    )
    assert len(codes) == 8
    record = _user(app, user_id)
    assert record["totp_enabled"] == 1
    stored_hashes = json.loads(record["backup_codes_json"])
    assert len(stored_hashes) == 8
    assert all(value.startswith(("$2a$", "$2b$", "$2y$")) for value in stored_hashes)
    assert all(
        bcrypt.checkpw(code.encode(), encoded_hash.encode())
        for code, encoded_hash in zip(codes, stored_hashes)
    )
    assert not any(code in record["backup_codes_json"] for code in codes)
    return secret, codes


def _reset_token(app, user_id, expires_at=None):
    raw_token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    expiration = expires_at or (now + timedelta(minutes=30)).isoformat()
    with app.app_context():
        db = get_db()
        db.execute(
            """INSERT INTO password_reset_tokens
               (user_id, token_hash, expires_at, created_at)
               VALUES (?, ?, ?, ?)""",
            (
                user_id,
                hashlib.sha256(raw_token.encode()).hexdigest(),
                expiration,
                now.isoformat(),
            ),
        )
        db.commit()
    return raw_token


def test_registration_forces_student_creates_referral_and_signs_in(app, client):
    referrer_id = _insert_user(
        app, "referrer@example.com", referral_code="PFNE-REF12345"
    )
    response = _register(
        client,
        email="new-student@example.com",
        role="admin",
        track="hesi_a2",
        ref="PFNE-REF12345",
    )
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/student")
    created = _user_by_email(app, "new-student@example.com")
    assert created["role"] == "student"
    assert created["primary_track"] == "hesi_a2"
    assert re.fullmatch(r"PFNE-[A-Z0-9]{8}", created["referral_code"])
    assert created["referral_code"] != "PFNE-REF12345"
    assert created["active_session_token"]
    assert created["last_login_at"]
    assert created["referred_by_user_id"] == referrer_id
    with app.app_context():
        referral = get_db().execute(
            "SELECT * FROM referrals WHERE referred_user_id=?", (created["id"],)
        ).fetchone()
        assert referral["referrer_user_id"] == referrer_id
        assert referral["status"] == "pending"
    with client.session_transaction() as session:
        assert session["user_id"] == created["id"]
        assert session["role"] == "student"
        assert session["session_token"] == created["active_session_token"]


def test_login_rejects_inactive_accounts_with_generic_error(app, client):
    user_id = _insert_user(app, "inactive@example.com")
    with app.app_context():
        db = get_db()
        db.execute("UPDATE users SET is_active=0 WHERE id=?", (user_id,))
        db.commit()
    response = client.post(
        "/login", data={"email": "inactive@example.com", "password": "student-pass-123"}
    )
    assert response.status_code == 200
    assert "Email or password is incorrect." in response.get_data(as_text=True)
    with client.session_transaction() as session:
        assert "user_id" not in session


def test_registration_blocks_self_referral_and_duplicate_email(app, client):
    _register(client, email="owner@example.com")
    with client.session_transaction() as session:
        owner_id = session["user_id"]
    owner = _user(app, owner_id)
    response = _register(
        client,
        email="owner-alias@example.com",
        ref=owner["referral_code"],
    )
    assert response.status_code == 302
    created_id = _user_by_email(app, "owner-alias@example.com")["id"]
    assert _user(app, created_id)["referred_by_user_id"] is None
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM referrals").fetchone()[0] == 0
    duplicate = _register(client, email="owner@example.com")
    assert duplicate.status_code == 200
    assert "already exists" in duplicate.get_data(as_text=True)


def test_login_rotates_single_session_and_blocks_open_redirect(app):
    user_id = _insert_user(app, "login@example.com")
    first_client = app.test_client()
    first_response = first_client.post(
        "/login", data={"email": "login@example.com", "password": "student-pass-123"}
    )
    assert first_response.headers["Location"].endswith("/student")
    first_token = _user(app, user_id)["active_session_token"]
    second_client = app.test_client()
    second_response = second_client.post(
        "/login",
        data={
            "email": "login@example.com",
            "password": "student-pass-123",
            "next": "https://evil.example/steal",
        },
    )
    assert second_response.headers["Location"].endswith("/student")
    second_token = _user(app, user_id)["active_session_token"]
    assert first_token != second_token
    assert first_client.get("/student").status_code == 401
    with first_client.session_transaction() as session:
        assert "user_id" not in session


def test_login_allows_safe_next_path(app):
    _insert_user(app, "safe-next@example.com")
    response = app.test_client().post(
        "/login",
        data={
            "email": "safe-next@example.com",
            "password": "student-pass-123",
            "next": "/account/password",
        },
    )
    assert response.headers["Location"].endswith("/account/password")


def test_two_factor_enrollment_requires_valid_code_and_stores_hashed_recovery_codes(
    app, client
):
    _register(client, email="enroll@example.com")
    user_id = _user_by_email(app, "enroll@example.com")["id"]
    response = client.get("/account/security")
    assert "<svg" in response.get_data(as_text=True)
    with client.session_transaction() as session:
        secret = session["totp_enroll_secret"]
    invalid = client.post(
        "/account/security", data={"action": "enable", "code": "000000"}
    )
    assert "valid six-digit" in invalid.get_data(as_text=True)
    assert _user(app, user_id)["totp_enabled"] == 0
    _, recovery_codes = _enable_2fa(app, client, user_id)
    assert len(recovery_codes) == 8


def test_two_factor_login_pauses_until_totp_is_verified(app, client):
    _register(client, email="totp-login@example.com")
    user_id = _user_by_email(app, "totp-login@example.com")["id"]
    secret, _ = _enable_2fa(app, client, user_id)
    client.post("/logout")
    response = client.post(
        "/login",
        data={
            "email": "totp-login@example.com",
            "password": "student-pass-123",
            "next": "/account/password",
        },
    )
    assert response.headers["Location"].endswith("/login/2fa")
    with client.session_transaction() as session:
        assert session["pending_2fa_user_id"] == user_id
        assert "user_id" not in session
    verified = client.post(
        "/login/2fa", data={"code": pyotp.TOTP(secret).now()}
    )
    assert verified.headers["Location"].endswith("/account/password")
    with client.session_transaction() as session:
        assert session["user_id"] == user_id
        assert "pending_2fa_user_id" not in session


def test_backup_code_is_consumed_once(app, client):
    _register(client, email="backup@example.com")
    user_id = _user_by_email(app, "backup@example.com")["id"]
    _, codes = _enable_2fa(app, client, user_id)
    client.post("/logout")
    client.post(
        "/login", data={"email": "backup@example.com", "password": "student-pass-123"}
    )
    accepted = client.post("/login/2fa", data={"code": codes[0]})
    assert accepted.headers["Location"].endswith("/student")
    remaining = json.loads(_user(app, user_id)["backup_codes_json"])
    assert len(remaining) == 7
    client.post("/logout")
    client.post(
        "/login", data={"email": "backup@example.com", "password": "student-pass-123"}
    )
    rejected = client.post("/login/2fa", data={"code": codes[0]})
    assert rejected.status_code == 200
    assert "not valid" in rejected.get_data(as_text=True)
    with client.session_transaction() as session:
        assert "user_id" not in session


def test_disabling_two_factor_requires_password_and_valid_code(app, client):
    _register(client, email="disable@example.com")
    user_id = _user_by_email(app, "disable@example.com")["id"]
    secret, _ = _enable_2fa(app, client, user_id)
    missing_code = client.post(
        "/account/security",
        data={"action": "disable", "current_password": "student-pass-123"},
    )
    assert "current password and a valid" in missing_code.get_data(as_text=True)
    assert _user(app, user_id)["totp_enabled"] == 1
    wrong_password = client.post(
        "/account/security",
        data={
            "action": "disable",
            "current_password": "wrong-password",
            "code": pyotp.TOTP(secret).now(),
        },
    )
    assert "current password and a valid" in wrong_password.get_data(as_text=True)
    assert _user(app, user_id)["totp_enabled"] == 1
    disabled = client.post(
        "/account/security",
        data={
            "action": "disable",
            "current_password": "student-pass-123",
            "code": pyotp.TOTP(secret).now(),
        },
    )
    assert disabled.status_code == 200
    assert _user(app, user_id)["totp_enabled"] == 0


def test_pending_two_factor_state_expires_after_five_minutes(app):
    user_id = _insert_user(
        app,
        "expired-2fa@example.com",
        totp_secret=pyotp.random_base32(),
        totp_enabled=1,
    )
    client = app.test_client()
    client.post(
        "/login",
        data={"email": "expired-2fa@example.com", "password": "student-pass-123"},
    )
    with client.session_transaction() as session:
        session["pending_2fa_at"] = (
            datetime.now(timezone.utc) - timedelta(minutes=6)
        ).isoformat()
    response = client.get("/login/2fa")
    assert response.headers["Location"].endswith("/login")
    with client.session_transaction() as session:
        assert "pending_2fa_user_id" not in session


def test_forgot_password_is_neutral_and_stores_only_hash(app, client):
    user_id = _insert_user(app, "reset-request@example.com")
    known = client.post(
        "/forgot-password", data={"email": "reset-request@example.com"}
    )
    unknown = client.post(
        "/forgot-password", data={"email": "missing-reset@example.com"}
    )
    assert known.status_code == unknown.status_code == 200
    assert known.get_data() == unknown.get_data()
    assert b"password reset instructions will arrive shortly" in known.data
    assert b"/reset-password/" not in known.data
    with app.app_context():
        row = get_db().execute(
            "SELECT token_hash, used_at FROM password_reset_tokens WHERE user_id=?",
            (user_id,),
        ).fetchone()
        assert re.fullmatch(r"[a-f0-9]{64}", row["token_hash"])
        assert row["used_at"] is None


def test_reset_password_works_once_and_clears_active_session(app, client):
    user_id = _insert_user(
        app, "reset-once@example.com", active_session_token="existing-session-token"
    )
    raw_token = _reset_token(app, user_id)
    response = client.post(
        f"/reset-password/{raw_token}",
        data={"new_password": "new-student-pass", "password_confirm": "new-student-pass"},
    )
    assert response.headers["Location"].endswith("/login")
    updated = _user(app, user_id)
    assert updated["active_session_token"] is None
    assert bcrypt.checkpw(b"new-student-pass", updated["password_hash"].encode())
    reused = client.post(
        f"/reset-password/{raw_token}",
        data={"new_password": "another-new-pass", "password_confirm": "another-new-pass"},
    )
    assert reused.status_code == 400
    assert bcrypt.checkpw(b"new-student-pass", _user(app, user_id)["password_hash"].encode())


def test_reset_password_rejects_expired_token(app, client):
    user_id = _insert_user(app, "expired-reset@example.com")
    raw_token = _reset_token(
        app,
        user_id,
        (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(),
    )
    assert client.get(f"/reset-password/{raw_token}").status_code == 400


def test_admin_password_reset_requires_twelve_characters(app, client):
    user_id = _insert_user(app, "admin-reset@example.com", role="admin")
    raw_token = _reset_token(app, user_id)
    weak = client.post(
        f"/reset-password/{raw_token}",
        data={"new_password": "shortpass", "password_confirm": "shortpass"},
    )
    assert weak.status_code == 200
    assert "at least 12 characters" in weak.get_data(as_text=True)
    accepted = client.post(
        f"/reset-password/{raw_token}",
        data={
            "new_password": "admin-new-pass-123",
            "password_confirm": "admin-new-pass-123",
        },
    )
    assert accepted.headers["Location"].endswith("/login")


def test_preferences_persist_and_portal_applies_them(app, client):
    _register(client, email="preferences@example.com", track="hesi_a2")
    response = client.post(
        "/account/preferences",
        data={
            "dark_mode": "1",
            "font_scale": "lg",
            "email_nudges_opt_in": "1",
        },
        headers={"Accept": "application/json"},
    )
    assert response.json == {
        "dark_mode": 1,
        "font_scale": "lg",
        "email_nudges_opt_in": 1,
    }
    with client.session_transaction() as session:
        user_id = session["user_id"]
    saved = _user(app, user_id)
    assert (saved["dark_mode"], saved["font_scale"], saved["email_nudges_opt_in"]) == (
        1,
        "lg",
        1,
    )
    portal = client.get("/student").get_data(as_text=True)
    assert 'data-theme="dark"' in portal
    assert 'data-font-scale="lg"' in portal
    assert 'data-track="hesi_a2"' in portal


def test_student_is_blocked_from_admin_and_examiner(app, client):
    _register(client, email="rbac-student@example.com")
    assert client.get("/admin").status_code == 403
    assert client.get("/examiner").status_code == 403


def test_admin_and_examiner_role_landing_access(app):
    admin_id = _insert_user(app, "role-admin@example.com", role="admin")
    examiner_id = _insert_user(app, "role-examiner@example.com", role="examiner")
    admin = app.test_client()
    admin_login = admin.post(
        "/login",
        data={"email": "role-admin@example.com", "password": "student-pass-123"},
    )
    assert admin_login.headers["Location"].endswith("/admin")
    assert admin.get("/admin").status_code == 200
    assert admin.get("/examiner").status_code == 200
    examiner = app.test_client()
    examiner_login = examiner.post(
        "/login",
        data={"email": "role-examiner@example.com", "password": "student-pass-123"},
    )
    assert examiner_login.headers["Location"].endswith("/examiner")
    assert examiner.get("/examiner").status_code == 200
    assert examiner.get("/admin").status_code == 403
    assert _user(app, admin_id)["role"] == "admin"
    assert _user(app, examiner_id)["role"] == "examiner"


def test_password_change_rotates_session_and_requires_role_minimum(app, client):
    user_id = _insert_user(app, "password-change@example.com", primary_track="teas7")
    client.post(
        "/login",
        data={"email": "password-change@example.com", "password": "student-pass-123"},
    )
    old_token = _user(app, user_id)["active_session_token"]
    weak = client.post(
        "/account/password",
        data={
            "current_password": "student-pass-123",
            "new_password": "short",
            "password_confirm": "short",
        },
    )
    assert "at least 8 characters" in weak.get_data(as_text=True)
    changed = client.post(
        "/account/password",
        data={
            "current_password": "student-pass-123",
            "new_password": "student-password-new",
            "password_confirm": "student-password-new",
        },
    )
    assert changed.status_code == 302
    assert _user(app, user_id)["active_session_token"] != old_token
    assert client.get("/student").status_code == 200


def test_logout_is_post_only_and_csrf_protected(tmp_path):
    os.environ["FLASK_ENV"] = "development"
    from app import create_app

    app = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "csrf-test-secret-key-at-least-thirty-two-characters",
            "DATABASE": str(tmp_path / "csrf-test.db"),
            "FLASK_ENV": "development",
            "RATELIMIT_ENABLED": False,
            "WTF_CSRF_ENABLED": True,
        }
    )
    client = app.test_client()
    assert client.get("/logout").status_code == 405
    assert client.post("/logout").status_code == 400


def _user_by_email(app, email):
    with app.app_context():
        row = get_db().execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        return dict(row)
