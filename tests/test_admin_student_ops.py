import json
import secrets
from datetime import datetime, timedelta, timezone

import bcrypt

from db import get_db, utcnow


def _insert_user(app, email, role="student", password="student-password", **extra):
    token = secrets.token_urlsafe(24)
    columns = ["email", "password_hash", "role", "primary_track", "active_session_token", "created_at"]
    values = [
        email,
        bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode(),
        role,
        extra.pop("track", "teas7"),
        token,
        extra.pop("created_at", utcnow()),
    ]
    for key, value in extra.items():
        columns.append(key)
        values.append(value)
    placeholders = ",".join("?" for _ in columns)
    column_sql = ",".join(columns)
    with app.app_context():
        db = get_db()
        cursor = db.execute(
            f"INSERT INTO users({column_sql}) VALUES ({placeholders})",
            values,
        )
        db.commit()
        return cursor.lastrowid, token


def _as_user(client, user_id, token, role):
    with client.session_transaction() as browser_session:
        browser_session["user_id"] = user_id
        browser_session["session_token"] = token
        browser_session["role"] = role


def _admin_client(app, client, role="admin"):
    user_id, token = _insert_user(app, f"{role}-{secrets.token_hex(4)}@example.test", role)
    _as_user(client, user_id, token, role)
    return user_id


def test_student_detail_rbac_and_abandoned_attempt(app):
    admin = app.test_client()
    admin_id = _admin_client(app, admin)
    student_id, _ = _insert_user(app, "ops-student@example.test")
    with app.app_context():
        db = get_db()
        exam = db.execute("INSERT INTO exams(track,title,slug,exam_kind,created_by,created_at,updated_at,is_published) VALUES (?,?,?,?,?,?,?,1)",
                          ("teas7", "Abandoned Exam", "abandoned-exam", "practice_ladder", admin_id, utcnow(), utcnow())).lastrowid
        db.execute(
            "INSERT INTO exam_attempts(user_id,exam_id,track,mode,status,current_section_order,started_at,total_questions) VALUES (?,?,?,?,?,?,?,?)",
            (student_id, exam, "teas7", "timed", "in_progress", 1, utcnow(), 20),
        )
        db.commit()
    page = admin.get(f"/admin/users/{student_id}")
    assert page.status_code == 200
    assert b"Abandoned / in-progress attempts" in page.data
    assert b"Abandoned Exam" in page.data

    examiner = app.test_client()
    _admin_client(app, examiner, "examiner")
    assert examiner.get(f"/admin/users/{student_id}").status_code == 403
    assert examiner.get("/admin/audit").status_code == 403
    student = app.test_client()
    _admin_client(app, student, "student")
    assert student.get(f"/admin/users/{student_id}").status_code == 403


def test_access_extensions_force_logout_and_audit(app):
    admin = app.test_client()
    _admin_client(app, admin)
    student_id, token = _insert_user(app, "extension@example.test")
    with app.app_context():
        db = get_db()
        db.execute("UPDATE users SET active_session_token=?,active_track_access_json=? WHERE id=?",
                   (token, json.dumps([{"track": "teas7", "expires_at": utcnow()}]), student_id))
        db.commit()
    assert admin.post(
        f"/admin/users/{student_id}/access",
        data={"track": "teas7", "action": "extend", "days": "7", "reason": "Support requested 7-day extension"},
    ).status_code == 302
    assert admin.post(
        f"/admin/users/{student_id}/access",
        data={"track": "teas7", "action": "extend", "days": "30", "reason": "Support requested 30-day extension"},
    ).status_code == 302
    assert admin.post(
        f"/admin/users/{student_id}/force-logout",
        data={"reason": "Suspicious session"},
    ).status_code == 302
    with app.app_context():
        db = get_db()
        actions = [row[0] for row in db.execute(
            "SELECT action FROM admin_audit_log WHERE target_type='user' AND target_id=? ORDER BY id",
            (str(student_id),),
        ).fetchall()]
        assert "extend_7_days" in actions
        assert "extend_30_days" in actions
        assert "force_logout" in actions
        assert db.execute("SELECT active_session_token FROM users WHERE id=?", (student_id,)).fetchone()[0] is None


def test_churn_filters_and_paid_free_sample_marker(app):
    admin = app.test_client()
    _admin_client(app, admin)
    now = datetime.now(timezone.utc)
    paid_id, _ = _insert_user(app, "paid-filter@example.test", plan_tier="paid",
                              access_expires_at=(now + timedelta(days=3)).isoformat(),
                              last_active_at=(now - timedelta(days=20)).isoformat())
    with app.app_context():
        db = get_db()
        db.execute(
            "INSERT INTO payments(user_id,reference,track,plan_name,amount_minor,currency,access_days,status,created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (paid_id, "PFNE-FREE-SAMPLE", "teas7", "days_30", 5900, "USD", 30, "success", utcnow()),
        )
        db.commit()
    assert admin.get("/admin/users?filter=paid").status_code == 200
    assert admin.get("/admin/users?filter=expiring").status_code == 200
    assert admin.get("/admin/users?filter=inactive").status_code == 200
    detail = admin.get(f"/admin/users/{paid_id}")
    assert detail.status_code == 200


def test_single_session_kick_counter(app):
    from routes.auth import _sign_in
    student_id, token = _insert_user(app, "kick@example.test", password="student-password")
    client = app.test_client()
    with app.app_context():
        db = get_db()
        user = db.execute("SELECT * FROM users WHERE id=?", (student_id,)).fetchone()
    with client.session_transaction():
        pass
    with app.test_request_context("/login"):
        _sign_in(user)
    with app.app_context():
        db = get_db()
        assert db.execute("SELECT single_session_kick_count FROM users WHERE id=?", (student_id,)).fetchone()[0] >= 1


def test_registration_attribution_and_device(app):
    client = app.test_client()
    response = client.post("/register", data={
        "email": "attribution@example.test",
        "password": "secure-student-password",
        "password_confirm": "secure-student-password",
        "track": "hesi_a2",
        "referral_source": "TikTok",
    }, headers={"User-Agent": "Mozilla/5.0 (iPhone; Mobile)"})
    assert response.status_code in {302, 200}
    with app.app_context():
        db = get_db()
        row = db.execute(
            "SELECT referral_source,signup_device_type FROM users WHERE email=?",
            ("attribution@example.test",),
        ).fetchone()
        assert row is not None
        assert row["referral_source"] == "TikTok"
        assert row["signup_device_type"] == "mobile"


def test_post_exam_outcome_requires_consent_for_public_but_never_auto_publishes(app):
    student_id, token = _insert_user(app, "outcome@example.test")
    client = app.test_client()
    _as_user(client, student_id, token, "student")
    response = client.post("/student/outcomes", data={
        "track": "teas7",
        "official_score": "82",
        "pass_fail": "pass",
        "test_date": "2026-12-30",
        "public_review_consent": "1",
    })
    assert response.status_code == 302
    with app.app_context():
        db = get_db()
        outcome = db.execute(
            "SELECT public_review_consent FROM student_outcomes WHERE user_id=?",
            (student_id,),
        ).fetchone()
        approved = db.execute(
            "SELECT COUNT(*) FROM student_reviews WHERE user_id=? AND status='approved'",
            (student_id,),
        ).fetchone()[0]
        assert outcome["public_review_consent"] == 1
        assert approved == 0
