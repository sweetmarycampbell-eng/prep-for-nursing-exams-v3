import hashlib
import json
import re
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone

import bcrypt
from werkzeug.datastructures import MultiDict

from db import get_db, utcnow
from public_free_practice import get_public_settings
from public_free_tests import load_public_questions
from db import apply_migrations


def _insert_user(app, role="admin"):
    token = secrets.token_urlsafe(24)
    with app.app_context():
        db = get_db()
        user_id = db.execute(
            """INSERT INTO users
               (email,password_hash,role,primary_track,active_session_token,created_at)
               VALUES (?,?,?,?,?,?)""",
            (
                "{}-{}@example.test".format(role, secrets.token_hex(5)),
                bcrypt.hashpw(b"secure-test-password", bcrypt.gensalt()).decode(),
                role, "teas7", token, utcnow(),
            ),
        ).lastrowid
        db.commit()
    return user_id, token


def _login(client, user_id, token, role="admin"):
    with client.session_transaction() as browser_session:
        browser_session["user_id"] = user_id
        browser_session["session_token"] = token
        browser_session["role"] = role


def _content(app, *, free=True, published=True, question_status="published"):
    with app.app_context():
        db = get_db()
        now = utcnow()
        suffix = secrets.token_hex(5)
        exam_id = db.execute(
            """INSERT INTO exams
               (track,subject,title,slug,exam_kind,is_free,is_published,
                duration_minutes,created_at,updated_at)
               VALUES ('teas7','Reading',?,?, 'free_sample',?,?,?, ?,?)""",
            (
                "Admin practice {}".format(suffix),
                "admin-practice-{}".format(suffix),
                int(free), int(published), 15, now, now,
            ),
        ).lastrowid
        question_id = db.execute(
            """INSERT INTO questions
               (track,subject,question_type,stem_html,correct_answer_json,
                qa_status,created_at,updated_at)
               VALUES ('teas7','Reading','mcq','ADMIN_PREVIEW_STEM','"A"',?,?,?)""",
            (question_status, now, now),
        ).lastrowid
        db.execute(
            """INSERT INTO options(question_id,option_key,text_html,is_correct,sort_order)
               VALUES (?, 'A','Answer alpha',1,0)""",
            (question_id,),
        )
        db.execute(
            "INSERT INTO exam_questions(exam_id,question_id,question_order) VALUES (?,?,1)",
            (exam_id, question_id),
        )
        db.commit()
        return exam_id, question_id


def _settings_payload(app, *, updates=None, csrf_token=None):
    updates = updates or {}
    with app.app_context():
        current = get_public_settings(get_db())
    payload = MultiDict([("action", "save")])
    if csrf_token:
        payload.add("csrf_token", csrf_token)
    for key, value in current.items():
        value = updates.get(key, value)
        if isinstance(value, bool):
            payload.add(key, "0")
            if value:
                payload.add(key, "1")
        else:
            payload.add(key, str(value))
    return payload


def test_admin_only_routes_and_dashboard_pages_render(app, client):
    admin_id, admin_token = _insert_user(app)
    _login(client, admin_id, admin_token)
    for path in (
        "/admin/free-practice/settings",
        "/admin/free-practice/content",
        "/admin/free-practice/statistics",
        "/admin/free-practice/email-leads",
    ):
        response = client.get(path)
        assert response.status_code == 200, path
    assert client.get("/admin/free-practice").status_code == 302

    examiner_id, examiner_token = _insert_user(app, "examiner")
    _login(client, examiner_id, examiner_token, "examiner")
    assert client.get("/admin/free-practice/settings").status_code == 403
    student_id, student_token = _insert_user(app, "student")
    _login(client, student_id, student_token, "student")
    assert client.get("/admin/free-practice/content").status_code == 403


def test_admin_can_update_database_settings_and_runtime_uses_them(app, client):
    admin_id, token = _insert_user(app)
    _login(client, admin_id, token)
    _content(app)
    response = client.post(
        "/admin/free-practice/settings",
        data=_settings_payload(
            app,
            updates={
                "diagnostic_duration_minutes": 0,
                "subject_page_sample_limit": 0,
                "timed_by_default": False,
                "diagnostic_questions_teas7": 1,
            },
        ),
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "Free-practice settings saved." in response.get_data(as_text=True)
    with app.app_context():
        saved = get_public_settings(get_db())
        assert saved["diagnostic_duration_minutes"] == 0
        assert saved["subject_page_sample_limit"] == 0
        assert saved["timed_by_default"] is False
        assert get_db().execute(
            "SELECT COUNT(*) FROM public_free_practice_settings"
        ).fetchone()[0] == len(saved)
    diagnostic = client.get("/free-practice/diagnostic/teas-7").get_data(as_text=True)
    assert "1 supported question available" in diagnostic
    assert "no configured time limit" in diagnostic.lower()
    assert 'name="timed" value="1"' not in diagnostic
    started = client.post(
        "/free-practice/start",
        data={"track_slug": "teas-7", "test_kind": "diagnostic"},
    )
    assert started.status_code == 302
    with app.app_context():
        assert get_db().execute(
            "SELECT duration_minutes FROM public_free_test_attempts"
        ).fetchone()[0] is None
    subject_page = client.get("/teas-7-practice-questions/math").get_data(as_text=True)
    assert "No free sample questions are currently published" in subject_page
    assert 'class="card sample-question"' not in subject_page


def test_invalid_capture_configuration_is_rejected_without_saving(app, client):
    admin_id, token = _insert_user(app)
    _login(client, admin_id, token)
    response = client.post(
        "/admin/free-practice/settings",
        data=_settings_payload(
            app,
            updates={"email_capture_enabled": True, "consent_text": ""},
        ),
    )
    assert response.status_code == 200
    assert "Consent text is required when email capture is on." in response.get_data(as_text=True)
    with app.app_context():
        assert get_public_settings(get_db())["email_capture_enabled"] is False


def test_setting_posts_enforce_csrf(app, client):
    admin_id, token = _insert_user(app)
    _login(client, admin_id, token)
    app.config["WTF_CSRF_ENABLED"] = True
    assert client.post(
        "/admin/free-practice/settings",
        data=_settings_payload(app),
    ).status_code == 400

    page = client.get("/admin/free-practice/settings")
    csrf_token = re.search(
        r'name="csrf_token" value="([^"]+)"', page.get_data(as_text=True)
    ).group(1)
    response = client.post(
        "/admin/free-practice/settings",
        data=_settings_payload(app, csrf_token=csrf_token),
    )
    assert response.status_code == 302


def test_additive_migration_preserves_existing_attempts_and_leads(tmp_path):
    database = sqlite3.connect(tmp_path / "legacy.db")
    database.executescript("""
        CREATE TABLE questions(id INTEGER PRIMARY KEY, image_caption TEXT);
        CREATE TABLE passages(id INTEGER PRIMARY KEY);
        CREATE TABLE users(id INTEGER PRIMARY KEY);
        CREATE TABLE referrals(id INTEGER PRIMARY KEY);
        CREATE TABLE public_free_test_attempts(
            token_hash TEXT PRIMARY KEY, created_at TEXT NOT NULL
        );
        CREATE TABLE public_diagnostic_leads(
            id INTEGER PRIMARY KEY, created_at TEXT NOT NULL
        );
        CREATE TABLE payments(id INTEGER PRIMARY KEY);
        INSERT INTO public_free_test_attempts(token_hash,created_at) VALUES ('old-token','2025-01-01');
        INSERT INTO public_diagnostic_leads(id,created_at) VALUES (7,'2025-01-02');
    """)
    migrated = apply_migrations(database)
    assert "public_free_test_attempts.score_pct" in migrated
    assert "public_diagnostic_leads.consent_text" in migrated
    assert database.execute(
        "SELECT token_hash,created_at,score_pct FROM public_free_test_attempts"
    ).fetchone() == ("old-token", "2025-01-01", None)
    assert database.execute(
        "SELECT id,created_at,consent_text FROM public_diagnostic_leads"
    ).fetchone() == (7, "2025-01-02", None)
    database.close()


def test_admin_question_exclusions_affect_public_pool_and_can_be_reversed(app, client):
    admin_id, token = _insert_user(app)
    _login(client, admin_id, token)
    exam_id, question_id = _content(app)
    with app.app_context():
        assert len(load_public_questions(get_db(), "teas7")) == 1

    target = "/admin/free-practice/exams/{}?page=1".format(exam_id)
    excluded = client.post(
        "/admin/free-practice/questions/{}".format(question_id),
        data={"action": "exclude", "return_to": target},
    )
    assert excluded.status_code == 302
    assert excluded.headers["Location"].endswith(target)
    with app.app_context():
        assert load_public_questions(get_db(), "teas7") == []

    included = client.post(
        "/admin/free-practice/questions/{}".format(question_id),
        data={"action": "include", "return_to": target},
    )
    assert included.status_code == 302
    with app.app_context():
        assert len(load_public_questions(get_db(), "teas7")) == 1
        actions = {
            row["action"] for row in get_db().execute(
                "SELECT action FROM admin_audit_log"
            ).fetchall()
        }
        assert {"exclude_public_question", "include_public_question"} <= actions


def test_exposing_exam_requires_confirmation_and_warns_about_paid_sharing(app, client):
    admin_id, token = _insert_user(app)
    _login(client, admin_id, token)
    exam_id, question_id = _content(app, free=False, published=False)
    paid_exam_id, _ = _content(app, free=False, published=True)
    with app.app_context():
        db = get_db()
        db.execute(
            "INSERT INTO exam_questions(exam_id,question_id,question_order) VALUES (?,?,2)",
            (paid_exam_id, question_id),
        )
        db.commit()

    # First publish the free flag; publishing the exam is the exposure boundary.
    assert client.post(
        "/admin/free-practice/exams/{}/flags".format(exam_id),
        data={"field": "is_free", "value": "1"},
    ).status_code == 302
    prompt = client.post(
        "/admin/free-practice/exams/{}/flags".format(exam_id),
        data={"field": "is_published", "value": "1"},
    )
    assert prompt.status_code == 200
    confirmation_html = prompt.get_data(as_text=True).lower()
    assert "attached to paid exams" in confirmation_html
    assert "1 question(s)" in confirmation_html
    with app.app_context():
        assert get_db().execute(
            "SELECT is_published FROM exams WHERE id=?", (exam_id,)
        ).fetchone()[0] == 0

    confirmed = client.post(
        "/admin/free-practice/exams/{}/flags".format(exam_id),
        data={
            "field": "is_published",
            "value": "1",
            "confirm_exposure": "1",
        },
    )
    assert confirmed.status_code == 302
    with app.app_context():
        exam = get_db().execute(
            "SELECT is_free,is_published FROM exams WHERE id=?", (exam_id,)
        ).fetchone()
        assert tuple(exam) == (1, 1)


def test_statistics_and_lead_tools_filter_export_and_delete(app, client):
    admin_id, token = _insert_user(app)
    _login(client, admin_id, token)
    now = utcnow()
    attempt_hash = hashlib.sha256(b"stat-token").hexdigest()
    with app.app_context():
        db = get_db()
        db.execute(
            """INSERT INTO public_free_test_statistics
               (attempt_token_hash,track,test_kind,subjects_json,started_at,submitted_at,score_pct)
               VALUES (?,?,?,?,?,?,?)""",
            (attempt_hash, "teas7", "diagnostic", '["Reading"]', now, now, 80.0),
        )
        lead_id = db.execute(
            """INSERT INTO public_diagnostic_leads
               (email,track,consented_at,created_at,consent_text)
               VALUES (?,?,?,?,?)""",
            ("student@example.test", "teas7", now, now, "<script>consent text</script>"),
        ).lastrowid
        db.commit()

    statistics = client.get("/admin/free-practice/statistics")
    assert statistics.status_code == 200
    stats_html = statistics.get_data(as_text=True)
    assert "80.0%" in stats_html
    assert "Reading" in stats_html

    leads = client.get("/admin/free-practice/email-leads")
    assert leads.status_code == 200
    leads_html = leads.get_data(as_text=True)
    assert "student@example.test" in leads_html
    assert "&lt;script&gt;consent text&lt;/script&gt;" in leads_html
    export = client.get("/admin/free-practice/email-leads/export.csv")
    assert export.status_code == 200
    assert "no-store" in export.headers["Cache-Control"]
    assert "consent_text" in export.get_data(as_text=True)

    deleted = client.post(
        "/admin/free-practice/email-leads/{}/delete".format(lead_id),
        data={},
    )
    assert deleted.status_code == 302
    with app.app_context():
        assert get_db().execute(
            "SELECT COUNT(*) FROM public_diagnostic_leads"
        ).fetchone()[0] == 0
        assert get_db().execute(
            "SELECT action FROM admin_audit_log WHERE action='delete_free_practice_email_lead'"
        ).fetchone()


def test_same_browser_diagnostic_signup_is_recorded_once(app, client):
    _content(app)
    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
    now = utcnow()
    with app.app_context():
        db = get_db()
        question_id = db.execute(
            "SELECT id FROM questions WHERE stem_html='ADMIN_PREVIEW_STEM'"
        ).fetchone()[0]
        exam_id = db.execute(
            "SELECT id FROM exams WHERE slug LIKE 'admin-practice-%' ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
        db.execute(
            """INSERT INTO public_free_test_attempts
               (token_hash,track,test_kind,subject,subjects_json,question_ids_json,
                exam_ids_json,answers_json,duration_minutes,started_at,status,
                submitted_at,created_at,score_pct)
               VALUES (?,?,?,NULL,?,?,?,'{}',0,?,'submitted',?,?,75.0)""",
            (
                token_hash, "teas7", "diagnostic", '["Reading"]',
                json.dumps([question_id]), json.dumps([exam_id]), now, now, now,
            ),
        )
        db.commit()
    with client.session_transaction() as browser_session:
        browser_session["public_free_test_tokens"] = [raw_token]

    registration = client.post(
        "/register",
        data={
            "email": "diagnostic-signup@example.test",
            "full_name": "Diagnostic Student",
            "track": "teas7",
            "password": "secure-pass-123",
            "password_confirm": "secure-pass-123",
        },
    )
    assert registration.status_code == 302
    with app.app_context():
        rows = get_db().execute(
            "SELECT converted_at FROM public_free_test_statistics WHERE attempt_token_hash=?",
            (token_hash,),
        ).fetchall()
        assert len(rows) == 1
        assert rows[0]["converted_at"]


def test_shorter_retention_requires_confirmation_then_cleans_expired_rows(app, client):
    admin_id, token = _insert_user(app)
    _login(client, admin_id, token)
    # Keep the existing rows under the current policy, then shorten it.
    with app.app_context():
        db = get_db()
        db.execute(
            """INSERT INTO public_free_practice_settings
               (setting_key,setting_value,updated_at,updated_by)
               VALUES ('lead_retention_days','30',?,?)""",
            (utcnow(), admin_id),
        )
        old = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()
        db.execute(
            """INSERT INTO public_diagnostic_leads
               (email,track,consented_at,created_at,consent_text)
               VALUES ('old@example.test','teas7',?,?,?)""",
            (old, old, "Consent"),
        )
        db.commit()

    payload = _settings_payload(app, updates={"lead_retention_days": 5})
    confirmation = client.post("/admin/free-practice/settings", data=payload)
    assert confirmation.status_code == 200
    assert "Shorter retention" in confirmation.get_data(as_text=True)
    with app.app_context():
        assert get_db().execute(
            "SELECT COUNT(*) FROM public_diagnostic_leads"
        ).fetchone()[0] == 1

    payload.add("confirm_retention", "1")
    saved = client.post(
        "/admin/free-practice/settings",
        data=payload,
        follow_redirects=True,
    )
    assert saved.status_code == 200
    with app.app_context():
        assert get_db().execute(
            "SELECT COUNT(*) FROM public_diagnostic_leads"
        ).fetchone()[0] == 0
    assert "email leads" in saved.get_data(as_text=True)
