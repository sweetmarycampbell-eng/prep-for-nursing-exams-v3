import hashlib
import json
import re
import secrets
import smtplib
import sqlite3
import string
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr
from io import BytesIO
from urllib.parse import urljoin

import bcrypt
import pyotp
import qrcode
from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from markupsafe import Markup
from qrcode.image.svg import SvgPathImage

import config
from db import get_db, utcnow
from exam_redirects import is_exam_next, safe_exam_next, safe_internal_path
from extensions import limiter
from mailer import send_password_reset
from security import is_safe_url, login_required, role_required

auth = Blueprint("auth", __name__)

TRACKS = {"teas7", "hesi_a2"}
FONT_SCALES = {"sm", "md", "lg"}
ROLE_DESTINATIONS = {"admin": "/admin", "examiner": "/examiner", "student": "/student"}
GENERIC_LOGIN_ERROR = "Email or password is incorrect."
RESET_CONFIRMATION = (
    "If an account matches that email, password reset instructions will arrive shortly."
)


def _page_meta(title, description, path):
    base = config.SITE_CONFIG["canonical_base_url"].rstrip("/") + "/"
    return {
        "page_title": title,
        "meta_description": description,
        "canonical_url": urljoin(base, path.lstrip("/")),
        "og_image_url": urljoin(base, "static/img/og-share.png"),
    }


def _portal_meta(title, path):
    return _page_meta(
        f"{title} | PrepForNursingExams",
        "Secure account and study workspace for PrepForNursingExams.",
        path,
    )


def _password_error(password, role):
    minimum = 12 if role in {"admin", "examiner"} else 8
    if len(password) < minimum:
        return f"Use at least {minimum} characters for this account."
    if len(password.encode("utf-8")) > 72:
        return "Passwords must be no more than 72 UTF-8 bytes."
    return None


def _hash_password(password):
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("ascii")


def _password_matches(password, encoded_hash):
    if len(password.encode("utf-8")) > 72 or not encoded_hash:
        return False
    return bcrypt.checkpw(
        password.encode("utf-8"), encoded_hash.encode("ascii")
    )


def _new_referral_code():
    alphabet = string.ascii_uppercase + string.digits
    return "PFNE-" + "".join(secrets.choice(alphabet) for _ in range(8))


def _fresh_session_token():
    return secrets.token_urlsafe(32)


def _sign_in(user, token=None):
    token = token or _fresh_session_token()
    now = utcnow()
    db = get_db()
    previous_token = user["active_session_token"] if "active_session_token" in user.keys() else None
    kick_count = int(user["single_session_kick_count"] or 0) if "single_session_kick_count" in user.keys() else 0
    if previous_token and previous_token != token:
        kick_count += 1
        db.execute(
            """INSERT INTO login_security_events
               (user_id,event_type,details,created_at) VALUES (?,?,?,?)""",
            (user["id"], "single_session_kick", "Existing session invalidated by a new login", now),
        )
    ip = (request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
          or request.remote_addr or "")
    ip_hash = hashlib.sha256(ip.encode("utf-8")).hexdigest()[:12] if ip else ""
    country = (request.headers.get("CF-IPCountry") or request.headers.get("X-Country-Code") or "")[:8]
    location = f"{country}:{ip_hash}" if country or ip_hash else ""
    try:
        recent = json.loads(user["recent_login_locations_json"] or "[]")
    except (KeyError, json.JSONDecodeError, TypeError):
        recent = []
    if location and location not in recent:
        recent = (recent + [location])[-5:]
    db.execute(
        """UPDATE users SET active_session_token=?, last_login_at=?, last_active_at=?,
           single_session_kick_count=?, recent_login_locations_json=?,
           failed_login_count=0, locked_until=NULL WHERE id=?""",
        (token, now, now, kick_count, json.dumps(recent), user["id"]),
    )
    db.commit()
    session.clear()
    session.update(user_id=user["id"], role=user["role"], session_token=token)
    return token


def _safe_login_next(target):
    if not safe_internal_path(target) or not is_safe_url(target):
        return ""
    if is_exam_next(target):
        return safe_exam_next(target)
    return target


def _role_destination(role, target=None, user=None):
    target = _safe_login_next(target)
    if target and is_exam_next(target):
        # The exam page only opens exams in the user's own track.
        target = safe_exam_next(target, user["primary_track"] or "") if user else ""
    if target:
        return target
    return ROLE_DESTINATIONS.get(role, "/student")


def _clear_pending_2fa():
    for key in ("pending_2fa_user_id", "pending_2fa_at", "pending_2fa_next"):
        session.pop(key, None)


def _valid_pending_2fa():
    user_id = session.get("pending_2fa_user_id")
    created = session.get("pending_2fa_at")
    if not user_id or not created:
        return None
    try:
        pending_at = datetime.fromisoformat(created)
    except (TypeError, ValueError):
        _clear_pending_2fa()
        return None
    if pending_at.tzinfo is None:
        pending_at = pending_at.replace(tzinfo=timezone.utc)
    age = datetime.now(timezone.utc) - pending_at
    if age < timedelta(0) or age > timedelta(minutes=5):
        _clear_pending_2fa()
        return None
    row = get_db().execute(
        "SELECT * FROM users WHERE id=? AND is_active=1 AND totp_enabled=1",
        (user_id,),
    ).fetchone()
    if not row:
        _clear_pending_2fa()
        return None
    return row


def _consume_backup_code(user, submitted):
    code = (submitted or "").strip().upper()
    if not code or len(code.encode("utf-8")) > 72:
        return False, None
    hashes = json.loads(user["backup_codes_json"] or "[]")
    for index, encoded_hash in enumerate(hashes):
        if bcrypt.checkpw(code.encode("utf-8"), encoded_hash.encode("ascii")):
            return True, hashes[:index] + hashes[index + 1 :]
    return False, hashes


def _verify_totp_or_backup(user, submitted):
    code = (submitted or "").strip()
    if re.fullmatch(r"\d{6}", code) and user["totp_secret"]:
        if pyotp.TOTP(user["totp_secret"]).verify(code, valid_window=1):
            return True, None
    valid, remaining_hashes = _consume_backup_code(user, code)
    return valid, remaining_hashes if valid else None


def _otp_qr_svg(uri):
    qr = qrcode.QRCode(box_size=5, border=2, image_factory=SvgPathImage)
    qr.add_data(uri)
    qr.make(fit=True)
    image = qr.make_image()
    return Markup(image.to_string().decode("utf-8"))


def _no_store(response):
    response.headers["Cache-Control"] = "no-store"
    return response


def _auth_page(template, title, description, path, **context):
    return render_template(
        template, **_page_meta(title, description, path), **context
    )


def _login_track(value):
    return value if value in TRACKS else ""


@auth.route("/register", methods=["GET", "POST"])
@limiter.limit("10 per hour", methods=["POST"])
def register():
    track = _login_track(request.values.get("track", ""))
    ref_code = (request.values.get("ref", "") or "").strip().upper()[:32]
    next_url = safe_exam_next(request.values.get("next", ""))
    error = None
    if request.method == "POST":
        email = (request.form.get("email", "") or "").strip().lower()
        full_name = (request.form.get("full_name", "") or "").strip()[:100]
        password = request.form.get("password", "")
        password_confirm = request.form.get("password_confirm", "")
        referral_source = (request.form.get("referral_source") or "").strip()
        allowed_sources = {"TikTok", "YouTube", "Google", "Friend referral", "Social media", "Other"}
        if referral_source not in allowed_sources:
            referral_source = None
        ua = (request.headers.get("User-Agent") or "").lower()
        signup_device_type = "mobile" if any(token in ua for token in ("mobile", "android", "iphone", "ipad")) else "desktop"
        track = _login_track(request.form.get("track", ""))
        ref_code = (request.form.get("ref", "") or "").strip().upper()[:32]
        next_url = safe_exam_next(request.form.get("next", ""))
        _, normalized_email = parseaddr(email)
        if not track:
            error = "Choose an exam track."
        elif not normalized_email or normalized_email != email or len(email) > 254 or not re.fullmatch(
            r"[^@\s]+@[^@\s]+\.[^@\s]+", email
        ):
            error = "Enter a valid email address."
        elif error := _password_error(password, "student"):
            pass
        elif password != password_confirm:
            error = "The passwords do not match."
        elif get_db().execute("SELECT id FROM users WHERE email=?", (email,)).fetchone():
            error = "An account with that email already exists. Try logging in instead."
        else:
            db = get_db()
            referrer = None
            if ref_code:
                referrer = db.execute(
                    "SELECT id FROM users WHERE referral_code=? AND is_active=1",
                    (ref_code,),
                ).fetchone()
                if referrer and session.get("user_id") == referrer["id"]:
                    referrer = None
            password_hash = _hash_password(password)
            session_token = _fresh_session_token()
            now = utcnow()
            created = False
            for _ in range(3):
                referral_code = _new_referral_code()
                try:
                    cursor = db.execute(
                        """INSERT INTO users
                           (email, password_hash, full_name, role, primary_track,
                            referral_code, referred_by_user_id, active_session_token,
                            last_login_at, last_active_at, referral_source,
                            signup_device_type, created_at)
                           VALUES (?, ?, ?, 'student', ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            email,
                            password_hash,
                            full_name or None,
                            track or None,
                            referral_code,
                            referrer["id"] if referrer else None,
                            session_token,
                            now,
                            now,
                            referral_source,
                            signup_device_type,
                            now,
                        ),
                    )
                    user_id = cursor.lastrowid
                    if referrer:
                        db.execute(
                            """INSERT INTO referrals
                               (referrer_user_id, referred_user_id, status, created_at)
                               VALUES (?, ?, 'pending', ?)""",
                            (referrer["id"], user_id, now),
                        )
                    from public_free_practice import record_diagnostic_signup_conversion

                    record_diagnostic_signup_conversion(
                        db,
                        session.get("public_free_test_tokens", []),
                        track,
                        now,
                    )
                    db.commit()
                    session.clear()
                    session.update(
                        user_id=user_id, role="student", session_token=session_token
                    )
                    created = True
                    break
                except sqlite3.IntegrityError:
                    db.rollback()
                    if db.execute(
                        "SELECT id FROM users WHERE email=?", (email,)
                    ).fetchone():
                        error = "An account with that email already exists. Try logging in instead."
                        break
            if not created and error is None:
                current_app.logger.error("Could not allocate a unique referral code.")
                error = "We could not create your account right now. Please try again."
            if created:
                return redirect(safe_exam_next(next_url, track) or "/student")
    return _auth_page(
        "auth/register.html",
        "Create your account | PrepForNursingExams",
        "Create a secure account to save practice scores and study progress.",
        "/register",
        track=track,
        ref_code=ref_code,
        next_url=next_url,
        error=error,
    )


@auth.route("/login", methods=["GET", "POST"])
@limiter.limit("5 per minute", methods=["POST"])
def login():
    track = _login_track(request.values.get("track", ""))
    next_url = request.values.get("next", "")
    error = None
    if request.method == "POST":
        email = (request.form.get("email", "") or "").strip().lower()
        password = request.form.get("password", "")
        next_url = request.form.get("next", "")
        user = get_db().execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        if not user:
            error = GENERIC_LOGIN_ERROR
        if user:
            try:
                locked_until = datetime.fromisoformat(user["locked_until"]) if user["locked_until"] else None
            except (TypeError, ValueError):
                locked_until = None
            if locked_until and locked_until.tzinfo is None:
                locked_until = locked_until.replace(tzinfo=timezone.utc)
            if locked_until and locked_until > datetime.now(timezone.utc):
                error = GENERIC_LOGIN_ERROR
                user = None
        if user and (
            not user["is_active"]
            or not _password_matches(password, user["password_hash"])
        ):
            count = int(user["failed_login_count"] or 0) + 1
            updates = {"failed_login_count": count}
            if count >= 10:
                locked = datetime.now(timezone.utc) + timedelta(minutes=15)
                get_db().execute(
                    "UPDATE users SET failed_login_count=?, locked_until=? WHERE id=?",
                    (count, locked.isoformat(), user["id"]),
                )
            else:
                get_db().execute(
                    "UPDATE users SET failed_login_count=? WHERE id=?",
                    (count, user["id"]),
                )
            get_db().commit()
            error = GENERIC_LOGIN_ERROR
        elif user and user["is_active"] == 1:
            if user["totp_enabled"]:
                safe_next = _safe_login_next(next_url)
                session.clear()
                session.update(
                    pending_2fa_user_id=user["id"],
                    pending_2fa_at=datetime.now(timezone.utc).isoformat(),
                    pending_2fa_next=safe_next,
                )
                return redirect(url_for("auth.login_2fa"))
            _sign_in(user)
            return redirect(_role_destination(user["role"], next_url, user))
    return _auth_page(
        "auth/login.html",
        "Log in | PrepForNursingExams",
        "Log in securely to continue your nursing exam preparation.",
        "/login",
        track=track,
        next_url=_safe_login_next(next_url),
        register_next=safe_exam_next(next_url),
        error=error,
    )


@auth.route("/login/2fa", methods=["GET", "POST"])
@limiter.limit("5 per minute", methods=["POST"])
def login_2fa():
    user = _valid_pending_2fa()
    if not user:
        _clear_pending_2fa()
        return redirect(url_for("auth.login"))
    error = None
    if request.method == "POST":
        valid, remaining_hashes = _verify_totp_or_backup(
            user, request.form.get("code", "")
        )
        if not valid:
            error = "That verification code is not valid. Try again."
        else:
            db = get_db()
            if remaining_hashes is not None:
                consumed = db.execute(
                    """UPDATE users SET backup_codes_json=?
                       WHERE id=? AND backup_codes_json=?""",
                    (
                        json.dumps(remaining_hashes),
                        user["id"],
                        user["backup_codes_json"] or "[]",
                    ),
                )
                if consumed.rowcount != 1:
                    db.rollback()
                    error = "That verification code is not valid. Try again."
                else:
                    safe_next = session.pop("pending_2fa_next", "")
                    _clear_pending_2fa()
                    _sign_in(user, _fresh_session_token())
                    return redirect(_role_destination(user["role"], safe_next, user))
            else:
                safe_next = session.pop("pending_2fa_next", "")
                _clear_pending_2fa()
                _sign_in(user, _fresh_session_token())
                return redirect(_role_destination(user["role"], safe_next, user))
    response = make_response(
        _auth_page(
            "auth/login_2fa.html",
            "Verify your sign-in | PrepForNursingExams",
            "Complete two-step verification to securely access your account.",
            "/login/2fa",
            error=error,
        )
    )
    return _no_store(response)


@auth.post("/logout")
def logout():
    user_id = session.get("user_id")
    if user_id:
        db = get_db()
        db.execute(
            "UPDATE users SET active_session_token=NULL WHERE id=?", (user_id,)
        )
        db.commit()
    session.clear()
    return redirect(url_for("public.home"))


@auth.route("/account/password", methods=["GET", "POST"])
@login_required
def password():
    user = get_db().execute(
        "SELECT * FROM users WHERE id=?", (session["user_id"],)
    ).fetchone()
    error = None
    if request.method == "POST":
        current_password = request.form.get("current_password", "")
        new_password = request.form.get("new_password", "")
        password_confirm = request.form.get("password_confirm", "")
        if not _password_matches(current_password, user["password_hash"]):
            error = "The current password is incorrect."
        elif error := _password_error(new_password, user["role"]):
            pass
        elif new_password != password_confirm:
            error = "The new passwords do not match."
        else:
            token = _fresh_session_token()
            db = get_db()
            db.execute(
                "UPDATE users SET password_hash=?, active_session_token=? WHERE id=?",
                (_hash_password(new_password), token, user["id"]),
            )
            db.commit()
            session["session_token"] = token
            flash("Your password has been updated.", "success")
            return redirect(url_for("auth.password"))
    page_title = "Change password"
    response = make_response(
        render_template(
            "auth/password.html",
            **_portal_meta(page_title, "/account/password"),
            current_user=user,
            page_heading=page_title,
            error=error,
        )
    )
    return response


@auth.route("/account/security", methods=["GET", "POST"])
@login_required
def security_settings():
    db = get_db()
    user = db.execute(
        "SELECT * FROM users WHERE id=?", (session["user_id"],)
    ).fetchone()
    error = None
    recovery_codes = None
    if request.method == "POST":
        action = request.form.get("action")
        if action == "enable":
            secret = session.get("totp_enroll_secret")
            code = (request.form.get("code", "") or "").strip()
            if not secret:
                error = "Start a new authenticator setup before verifying a code."
            elif not re.fullmatch(r"\d{6}", code) or not pyotp.TOTP(secret).verify(
                code, valid_window=1
            ):
                error = "Enter a valid six-digit authenticator code."
            else:
                recovery_codes = [
                    secrets.token_hex(6).upper() for _ in range(8)
                ]
                hashed_codes = [
                    bcrypt.hashpw(code.encode("ascii"), bcrypt.gensalt()).decode("ascii")
                    for code in recovery_codes
                ]
                db.execute(
                    """UPDATE users SET totp_secret=?, totp_enabled=1,
                       backup_codes_json=? WHERE id=?""",
                    (secret, json.dumps(hashed_codes), user["id"]),
                )
                db.commit()
                session.pop("totp_enroll_secret", None)
                user = db.execute(
                    "SELECT * FROM users WHERE id=?", (user["id"],)
                ).fetchone()
        elif action == "disable":
            current_password = request.form.get("current_password", "")
            code = request.form.get("code", "")
            password_valid = _password_matches(current_password, user["password_hash"])
            code_valid, remaining_hashes = _verify_totp_or_backup(user, code)
            if not password_valid or not code_valid:
                error = "Enter your current password and a valid authenticator or recovery code."
            else:
                db.execute(
                    """UPDATE users SET totp_secret=NULL, totp_enabled=0,
                       backup_codes_json='[]' WHERE id=?""",
                    (user["id"],),
                )
                db.commit()
                session.pop("totp_enroll_secret", None)
                user = db.execute(
                    "SELECT * FROM users WHERE id=?", (user["id"],)
                ).fetchone()
                flash("Two-step verification has been disabled.", "success")
        else:
            abort(400)

    enrollment_secret = None
    qr_svg = None
    if not user["totp_enabled"]:
        enrollment_secret = session.get("totp_enroll_secret")
        if not enrollment_secret:
            enrollment_secret = pyotp.random_base32()
            session["totp_enroll_secret"] = enrollment_secret
        uri = pyotp.TOTP(enrollment_secret).provisioning_uri(
            name=user["email"], issuer_name=config.SITE_CONFIG["brand_name"]
        )
        qr_svg = _otp_qr_svg(uri)
    response = make_response(
        render_template(
            "auth/security.html",
            **_portal_meta("Security & 2FA", "/account/security"),
            current_user=user,
            page_heading="Security & 2FA",
            error=error,
            enrollment_secret=enrollment_secret,
            qr_svg=qr_svg,
            recovery_codes=recovery_codes,
        )
    )
    return _no_store(response)


@auth.post("/account/preferences")
@login_required
def preferences():
    dark_mode = request.form.get("dark_mode")
    font_scale = request.form.get("font_scale")
    email_nudges = request.form.get("email_nudges_opt_in")
    if dark_mode not in {"0", "1"} or font_scale not in FONT_SCALES:
        abort(400)
    if email_nudges is not None and email_nudges not in {"0", "1"}:
        abort(400)
    db = get_db()
    if email_nudges is None:
        db.execute(
            "UPDATE users SET dark_mode=?, font_scale=? WHERE id=?",
            (int(dark_mode), font_scale, session["user_id"]),
        )
    else:
        db.execute(
            """UPDATE users SET dark_mode=?, font_scale=?,
               email_nudges_opt_in=? WHERE id=?""",
            (int(dark_mode), font_scale, int(email_nudges), session["user_id"]),
        )
    db.commit()
    preferences_data = {
        "dark_mode": int(dark_mode),
        "font_scale": font_scale,
        "email_nudges_opt_in": int(email_nudges) if email_nudges is not None else None,
    }
    if request.accept_mimetypes.best == "application/json":
        return jsonify(preferences_data)
    return_to = request.form.get("return_to", "")
    return redirect(return_to if is_safe_url(return_to) else _role_destination(session["role"]))


@auth.route("/forgot-password", methods=["GET", "POST"])
@limiter.limit("3 per 15 minutes", methods=["POST"])
def forgot_password():
    if request.method == "POST":
        email = (request.form.get("email", "") or "").strip().lower()
        if email and len(email) <= 254:
            db = get_db()
            user = db.execute(
                "SELECT id, email FROM users WHERE email=? AND is_active=1",
                (email,),
            ).fetchone()
            if user:
                raw_token = secrets.token_urlsafe(32)
                token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
                created = datetime.now(timezone.utc)
                expires = (created + timedelta(minutes=30)).isoformat()
                db.execute(
                    """UPDATE password_reset_tokens SET used_at=?
                       WHERE user_id=? AND used_at IS NULL""",
                    (created.isoformat(), user["id"]),
                )
                db.execute(
                    """INSERT INTO password_reset_tokens
                       (user_id, token_hash, expires_at, created_at)
                       VALUES (?, ?, ?, ?)""",
                    (user["id"], token_hash, expires, created.isoformat()),
                )
                db.commit()
                reset_url = (
                    config.SITE_CONFIG["canonical_base_url"].rstrip("/")
                    + url_for("auth.reset_password", token=raw_token)
                )
                try:
                    send_password_reset(user["email"], reset_url)
                except (OSError, smtplib.SMTPException) as exc:
                    current_app.logger.error(
                        "Password reset email delivery failed: %s", exc
                    )
        return _auth_page(
            "auth/forgot_password.html",
            "Password reset requested | PrepForNursingExams",
            "Request a secure password reset link for your account.",
            "/forgot-password",
            confirmation=RESET_CONFIRMATION,
        )
    return _auth_page(
        "auth/forgot_password.html",
        "Forgot password | PrepForNursingExams",
        "Request a secure password reset link for your account.",
        "/forgot-password",
        confirmation=None,
    )


def _valid_reset_record(raw_token):
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    row = get_db().execute(
        """SELECT t.id AS reset_id, t.user_id, t.expires_at, t.used_at,
                  u.role, u.is_active
           FROM password_reset_tokens t
           JOIN users u ON u.id=t.user_id
           WHERE t.token_hash=?""",
        (token_hash,),
    ).fetchone()
    if not row or row["used_at"] or not row["is_active"]:
        return None
    try:
        expires_at = datetime.fromisoformat(row["expires_at"])
    except (TypeError, ValueError):
        return None
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return row if expires_at > datetime.now(timezone.utc) else None


@auth.route("/reset-password/<token>", methods=["GET", "POST"])
def reset_password(token):
    reset_record = _valid_reset_record(token)
    if not reset_record:
        response = make_response(
            _auth_page(
                "auth/reset_password.html",
                "Reset link unavailable | PrepForNursingExams",
                "This password reset link is unavailable or has expired.",
                "/reset-password",
                error="This password reset link is invalid, expired, or already used.",
                valid_token=False,
            ),
            400,
        )
        return _no_store(response)
    error = None
    if request.method == "POST":
        new_password = request.form.get("new_password", "")
        password_confirm = request.form.get("password_confirm", "")
        if error := _password_error(new_password, reset_record["role"]):
            pass
        elif new_password != password_confirm:
            error = "The passwords do not match."
        else:
            db = get_db()
            now = datetime.now(timezone.utc).isoformat()
            cursor = db.execute(
                """UPDATE password_reset_tokens SET used_at=?
                   WHERE id=? AND used_at IS NULL AND expires_at>?""",
                (now, reset_record["reset_id"], now),
            )
            if cursor.rowcount != 1:
                db.rollback()
                response = make_response(
                    _auth_page(
                        "auth/reset_password.html",
                        "Reset link unavailable | PrepForNursingExams",
                        "This password reset link is unavailable or has expired.",
                        "/reset-password",
                        error="This password reset link is invalid, expired, or already used.",
                        valid_token=False,
                    ),
                    400,
                )
                return _no_store(response)
            db.execute(
                "UPDATE users SET password_hash=?, active_session_token=NULL WHERE id=?",
                (_hash_password(new_password), reset_record["user_id"]),
            )
            db.commit()
            session.clear()
            flash("Your password has been reset. Please log in.", "success")
            return redirect(url_for("auth.login"))
    response = make_response(
        _auth_page(
            "auth/reset_password.html",
            "Choose a new password | PrepForNursingExams",
            "Choose a new password for your PrepForNursingExams account.",
            "/reset-password",
            error=error,
            valid_token=True,
        )
    )
    return _no_store(response)


