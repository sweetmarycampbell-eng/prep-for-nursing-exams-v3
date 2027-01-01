import json
from datetime import datetime, time, timezone
from urllib.parse import urlparse

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    request,
    session,
    url_for,
)

import config
from db import get_db, utcnow
from extensions import csrf
from payments_service import (
    PaymentServiceError,
    fulfill_payment,
    initialize_transaction,
    new_payment_reference,
    verify_paystack_signature,
    verify_transaction,
)
from security import login_required

payments = Blueprint("payments", __name__)
PURCHASABLE_TRACKS = {"teas7", "hesi_a2"}


def _payment_user():
    user = get_db().execute(
        "SELECT * FROM users WHERE id=? AND is_active=1", (session["user_id"],)
    ).fetchone()
    if not user:
        abort(401)
    if user["role"] != "student":
        abort(403)
    return user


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
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _billing_tracks(user):
    try:
        grants = json.loads(user["active_track_access_json"] or "[]")
    except (TypeError, json.JSONDecodeError):
        grants = []
    if not isinstance(grants, list):
        grants = []
    now = datetime.now(timezone.utc)
    result = []
    for track in ("teas7", "hesi_a2"):
        expiry = None
        access = False
        for grant in grants:
            if grant == track:
                access = True
                expiry = None
                break
            if isinstance(grant, dict) and grant.get("track") == track:
                grant_expiry = _parse_expiry(grant.get("expires_at"))
                if not grant.get("expires_at") or grant_expiry and grant_expiry >= now:
                    access = True
                    if grant_expiry and (expiry is None or grant_expiry > expiry):
                        expiry = grant_expiry
        if (
            user["primary_track"] == track
            and user["plan_tier"] == "paid"
        ):
            legacy_expiry = _parse_expiry(user["access_expires_at"])
            if not user["access_expires_at"] or legacy_expiry and legacy_expiry >= now:
                access = True
                if legacy_expiry and (expiry is None or legacy_expiry > expiry):
                    expiry = legacy_expiry
        result.append({
            "track": track,
            "label": "ATI TEAS 7" if track == "teas7" else "HESI A2",
            "unlocked": access,
            "expires_at": expiry.isoformat() if expiry else None,
            "permanent": access and expiry is None,
        })
    return result


@payments.post("/billing/checkout")
@login_required
def checkout():
    user = _payment_user()
    plan_id = request.form.get("plan_id", "")
    track = request.form.get("track", "")
    if plan_id not in config.PLAN_CATALOG or track not in PURCHASABLE_TRACKS:
        abort(400)
    if not current_app.config.get("PAYSTACK_SECRET_KEY"):
        flash("Online checkout is not configured yet.", "warning")
        return redirect(url_for("public.pricing", track=track if track in {"teas7", "hesi_a2"} else "teas7"))
    plan = config.PLAN_CATALOG[plan_id]
    reference = new_payment_reference()
    db = get_db()
    db.execute(
        """INSERT INTO payments
           (user_id,reference,track,plan_name,amount_minor,currency,access_days,status,created_at)
           VALUES (?,?,?,?,?,'USD',?,'pending',?)""",
        (
            user["id"], reference, track, plan["name"], plan["amount_minor"],
            plan["access_days"], utcnow(),
        ),
    )
    db.commit()
    try:
        initialized = initialize_transaction(
            user["email"],
            plan["amount_minor"],
            "USD",
            reference,
            config.SITE_CONFIG["canonical_base_url"].rstrip("/")
            + url_for("payments.billing_callback"),
            metadata={"track": track, "plan_id": plan_id, "user_id": user["id"]},
            secret_key=current_app.config.get("PAYSTACK_SECRET_KEY", ""),
            base_url=current_app.config.get("PAYSTACK_BASE_URL", config.PAYSTACK_BASE_URL),
        )
        authorization_url = initialized.get("authorization_url", "")
        parsed = urlparse(authorization_url)
        if not authorization_url.startswith("https://") or parsed.scheme != "https" or not parsed.netloc:
            raise PaymentServiceError("The payment provider returned an invalid checkout link.")
    except PaymentServiceError as exc:
        db.execute(
            "UPDATE payments SET status='failed' WHERE reference=? AND status='pending'",
            (reference,),
        )
        db.commit()
        flash(str(exc), "warning")
        return redirect(url_for("public.pricing", track=track if track in {"teas7", "hesi_a2"} else "teas7"))
    return redirect(authorization_url)


@payments.get("/billing/callback")
@login_required
def billing_callback():
    user = _payment_user()
    reference = request.args.get("reference") or request.args.get("trxref")
    if not reference or len(reference) > 160:
        flash("The payment reference is missing or invalid.", "error")
        return redirect(url_for("payments.student_billing"))
    payment = get_db().execute(
        "SELECT * FROM payments WHERE reference=? AND user_id=?",
        (reference, user["id"]),
    ).fetchone()
    if not payment:
        abort(404)
    try:
        verified = verify_transaction(
            reference,
            secret_key=current_app.config.get("PAYSTACK_SECRET_KEY", ""),
            base_url=current_app.config.get("PAYSTACK_BASE_URL", config.PAYSTACK_BASE_URL),
        )
    except PaymentServiceError:
        flash("We could not verify this payment yet. Please check again shortly.", "warning")
        return redirect(url_for("payments.student_billing"))
    status, _ = fulfill_payment(get_db(), reference, verified)
    if status == "processed":
        flash("Payment verified. Your study access is now active.", "success")
    elif status == "already_processed":
        flash("This payment was already verified and your access is active.", "success")
    else:
        flash("The payment could not be verified against the order. No access was changed.", "error")
    return redirect(url_for("payments.student_billing"))


@payments.post("/webhooks/paystack")
@csrf.exempt
def paystack_webhook():
    raw_body = request.get_data(cache=True)
    signature = request.headers.get("x-paystack-signature", "")
    if not signature:
        return jsonify({"error": "Invalid webhook signature."}), 401
    secret_key = current_app.config.get("PAYSTACK_SECRET_KEY", "")
    if not secret_key:
        return jsonify({"error": "Webhook verification is unavailable."}), 503
    if not verify_paystack_signature(raw_body, signature, secret_key):
        return jsonify({"error": "Invalid webhook signature."}), 401
    try:
        payload = json.loads(raw_body)
    except (TypeError, json.JSONDecodeError):
        return jsonify({"error": "Invalid webhook payload."}), 400
    if not isinstance(payload, dict):
        return jsonify({"error": "Invalid webhook payload."}), 400
    if payload.get("event") != "charge.success":
        return jsonify({"status": "ignored"}), 200
    data = payload.get("data")
    if not isinstance(data, dict) or not data.get("reference"):
        return jsonify({"error": "Payment reference is missing."}), 400
    try:
        status, _ = fulfill_payment(
            get_db(),
            data["reference"],
            data,
            raw_webhook_json=raw_body.decode("utf-8"),
        )
    except PaymentServiceError:
        return jsonify({"error": "Payment could not be safely fulfilled."}), 400
    if status in {"processed", "already_processed"}:
        return jsonify({"status": status}), 200
    return jsonify({"error": "Payment does not match a pending order."}), 400


@payments.get("/student/billing")
@login_required
def student_billing():
    return _billing_page()


def _billing_page():
    user = _payment_user()
    payment_rows = get_db().execute(
        """SELECT reference,track,plan_name,amount_minor,currency,status,
                  created_at,verified_at
           FROM payments WHERE user_id=? ORDER BY created_at DESC,id DESC""",
        (user["id"],),
    ).fetchall()
    from flask import render_template
    return render_template(
        "student/billing.html",
        page_title="Billing & access | PrepForNursingExams",
        meta_description="Review active exam-track access and payment history.",
        canonical_url=config.SITE_CONFIG["canonical_base_url"].rstrip("/") + "/student/billing",
        og_image_url=config.SITE_CONFIG["canonical_base_url"].rstrip("/") + "/static/img/og-share.png",
        current_user=user,
        page_heading="Billing & access",
        active_track=user["primary_track"] or "teas7",
        dual_track_access=False,
        active_tracks=_billing_tracks(user),
        payment_history=payment_rows,
        checkout_configured=bool(current_app.config.get("PAYSTACK_SECRET_KEY")),
    )
