import os
import sqlite3
from datetime import datetime, timezone

import bcrypt
from flask import current_app, g

SCHEMA_SQL = """
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS users (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 email TEXT,
 password_hash TEXT,
 full_name TEXT,
 role TEXT NOT NULL DEFAULT 'student' CHECK(role IN ('student','examiner','admin')),
 primary_track TEXT CHECK(primary_track IN ('teas7','hesi_a2')),
 active_track_access_json TEXT DEFAULT '[]',
 plan_tier TEXT NOT NULL DEFAULT 'free' CHECK(plan_tier IN ('free','paid')),
 access_expires_at TEXT,
 target_exam_date TEXT,
 target_score_pct REAL,
 hesi_selected_subjects_json TEXT DEFAULT '[]',
 dark_mode INTEGER NOT NULL DEFAULT 0,
 font_scale TEXT NOT NULL DEFAULT 'md' CHECK(font_scale IN ('sm','md','lg')),
 email_nudges_opt_in INTEGER NOT NULL DEFAULT 0,
 referral_code TEXT,
 referred_by_user_id INTEGER,
 totp_secret TEXT,
 totp_enabled INTEGER NOT NULL DEFAULT 0,
 backup_codes_json TEXT DEFAULT '[]',
 active_session_token TEXT,
 is_active INTEGER NOT NULL DEFAULT 1,
 created_at TEXT NOT NULL,
 last_login_at TEXT,
 last_active_at TEXT,
 referral_source TEXT,
 signup_device_type TEXT,
 failed_login_count INTEGER NOT NULL DEFAULT 0,
 locked_until TEXT,
 recent_login_locations_json TEXT DEFAULT '[]',
 single_session_kick_count INTEGER NOT NULL DEFAULT 0,
 FOREIGN KEY(referred_by_user_id) REFERENCES users(id),
 UNIQUE(email),
 UNIQUE(referral_code)
);
CREATE TABLE IF NOT EXISTS passages (
 id INTEGER PRIMARY KEY AUTOINCREMENT, track TEXT NOT NULL, subject TEXT NOT NULL,
 passage_key TEXT, title TEXT, body_html TEXT, source_note TEXT,
 created_by INTEGER, created_at TEXT NOT NULL,
 FOREIGN KEY(created_by) REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS questions (
 id INTEGER PRIMARY KEY AUTOINCREMENT, track TEXT NOT NULL, subject TEXT NOT NULL, subtopic TEXT,
 question_type TEXT NOT NULL CHECK(question_type IN ('mcq','sata','fill_blank','ordered','hotspot')),
 stem_html TEXT NOT NULL, passage_id INTEGER, image_path TEXT,
 correct_answer_json TEXT, accepted_text_answers_json TEXT, hotspot_meta_json TEXT,
 rationale_concept TEXT, rationale_steps TEXT, distractor_notes_json TEXT, mnemonic TEXT,
 difficulty TEXT NOT NULL DEFAULT 'medium' CHECK(difficulty IN ('easy','medium','hard')),
 is_unscored_pretest INTEGER NOT NULL DEFAULT 0,
 qa_status TEXT NOT NULL DEFAULT 'draft' CHECK(qa_status IN ('draft','published','flagged','archived')),
 times_shown INTEGER NOT NULL DEFAULT 0, times_correct INTEGER NOT NULL DEFAULT 0,
 created_by INTEGER, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
 FOREIGN KEY(passage_id) REFERENCES passages(id), FOREIGN KEY(created_by) REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS options (
 id INTEGER PRIMARY KEY AUTOINCREMENT, question_id INTEGER NOT NULL,
 option_key TEXT, text_html TEXT, is_correct INTEGER NOT NULL DEFAULT 0,
 correct_order INTEGER, distractor_rationale TEXT, sort_order INTEGER NOT NULL DEFAULT 0,
 FOREIGN KEY(question_id) REFERENCES questions(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS exams (
 id INTEGER PRIMARY KEY AUTOINCREMENT, track TEXT NOT NULL, subject TEXT,
 title TEXT NOT NULL, slug TEXT NOT NULL, description TEXT,
 exam_kind TEXT NOT NULL CHECK(exam_kind IN ('practice_ladder','subject_quiz','full_simulation','diagnostic','free_sample')),
 ladder_order INTEGER, duration_minutes INTEGER, pass_score_pct REAL NOT NULL DEFAULT 75.0,
 negative_marking_ratio REAL NOT NULL DEFAULT 0.0,
 allow_section_backtrack INTEGER NOT NULL DEFAULT 1,
 fullscreen_proctoring INTEGER NOT NULL DEFAULT 0,
 is_free INTEGER NOT NULL DEFAULT 0, is_published INTEGER NOT NULL DEFAULT 0,
 created_by INTEGER, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
 FOREIGN KEY(created_by) REFERENCES users(id), UNIQUE(slug)
);
CREATE TABLE IF NOT EXISTS exam_sections (
 id INTEGER PRIMARY KEY AUTOINCREMENT, exam_id INTEGER NOT NULL, title TEXT, subject TEXT,
 section_order INTEGER NOT NULL, duration_minutes INTEGER, unscored_count INTEGER NOT NULL DEFAULT 0,
 instructions TEXT,
 FOREIGN KEY(exam_id) REFERENCES exams(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS exam_questions (
 id INTEGER PRIMARY KEY AUTOINCREMENT, exam_id INTEGER NOT NULL, section_id INTEGER,
 question_id INTEGER NOT NULL, question_order INTEGER NOT NULL, points REAL NOT NULL DEFAULT 1.0,
 FOREIGN KEY(exam_id) REFERENCES exams(id) ON DELETE CASCADE,
 FOREIGN KEY(section_id) REFERENCES exam_sections(id),
 FOREIGN KEY(question_id) REFERENCES questions(id) ON DELETE CASCADE,
 UNIQUE(exam_id, question_id)
);
CREATE TABLE IF NOT EXISTS exam_attempts (
 id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, exam_id INTEGER NOT NULL,
 track TEXT NOT NULL, mode TEXT NOT NULL CHECK(mode IN ('tutor','timed','simulation')),
 status TEXT NOT NULL DEFAULT 'in_progress' CHECK(status IN ('in_progress','submitted','expired')),
 current_section_order INTEGER NOT NULL DEFAULT 1, started_at TEXT NOT NULL,
 server_deadline_at TEXT, submitted_at TEXT, section_deadlines_json TEXT,
 total_questions INTEGER NOT NULL DEFAULT 0, scored_questions INTEGER NOT NULL DEFAULT 0,
 correct_count INTEGER NOT NULL DEFAULT 0, wrong_count INTEGER NOT NULL DEFAULT 0,
 unanswered_count INTEGER NOT NULL DEFAULT 0, raw_score REAL NOT NULL DEFAULT 0,
 max_score REAL NOT NULL DEFAULT 0, score_pct REAL, tab_switch_count INTEGER NOT NULL DEFAULT 0,
 fullscreen_exit_count INTEGER NOT NULL DEFAULT 0,
 FOREIGN KEY(user_id) REFERENCES users(id), FOREIGN KEY(exam_id) REFERENCES exams(id)
);
CREATE TABLE IF NOT EXISTS student_answers (
 id INTEGER PRIMARY KEY AUTOINCREMENT, attempt_id INTEGER NOT NULL, question_id INTEGER NOT NULL,
 selected_answer_json TEXT, first_selected_json TEXT, answer_change_count INTEGER NOT NULL DEFAULT 0,
 is_correct INTEGER, points_earned REAL DEFAULT 0, time_spent_sec INTEGER NOT NULL DEFAULT 0,
 is_flagged INTEGER NOT NULL DEFAULT 0, is_eliminated_json TEXT,
 confidence_level TEXT, answered_at TEXT,
 FOREIGN KEY(attempt_id) REFERENCES exam_attempts(id) ON DELETE CASCADE,
 FOREIGN KEY(question_id) REFERENCES questions(id),
 UNIQUE(attempt_id, question_id)
);
CREATE TABLE IF NOT EXISTS missed_queue (
 id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, question_id INTEGER NOT NULL,
 track TEXT NOT NULL, subject TEXT NOT NULL, leitner_box INTEGER NOT NULL DEFAULT 1,
 consecutive_correct INTEGER NOT NULL DEFAULT 0, last_missed_at TEXT,
 next_review_at TEXT, is_mastered INTEGER NOT NULL DEFAULT 0,
 FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE,
 FOREIGN KEY(question_id) REFERENCES questions(id) ON DELETE CASCADE,
 UNIQUE(user_id, question_id)
);
CREATE TABLE IF NOT EXISTS question_flags (
 id INTEGER PRIMARY KEY AUTOINCREMENT, question_id INTEGER NOT NULL, attempt_id INTEGER,
 reported_by INTEGER NOT NULL, reason TEXT, student_note TEXT,
 status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','reviewing','resolved','dismissed')),
 admin_resolution_note TEXT, resolved_by INTEGER, created_at TEXT NOT NULL, resolved_at TEXT,
 FOREIGN KEY(question_id) REFERENCES questions(id), FOREIGN KEY(attempt_id) REFERENCES exam_attempts(id),
 FOREIGN KEY(reported_by) REFERENCES users(id), FOREIGN KEY(resolved_by) REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS support_messages (
 id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, email TEXT, track TEXT, subject TEXT,
 message TEXT, honeypot_triggered INTEGER NOT NULL DEFAULT 0,
 status TEXT NOT NULL DEFAULT 'new' CHECK(status IN ('new','replied','closed')),
 admin_note TEXT, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS payments (
 id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, reference TEXT NOT NULL,
 provider TEXT NOT NULL DEFAULT 'paystack',
 track TEXT NOT NULL CHECK(track IN ('teas7','hesi_a2','bundle')),
 plan_name TEXT, amount_minor INTEGER NOT NULL, currency TEXT NOT NULL CHECK(currency IN ('USD','KES')),
 access_days INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'pending'
 CHECK(status IN ('pending','success','failed','refunded')),
 raw_webhook_json TEXT, verified_at TEXT, created_at TEXT NOT NULL,
 channel TEXT,
 refund_status TEXT NOT NULL DEFAULT 'none' CHECK(refund_status IN ('none','refund_requested','refunded','disputed')),
 refund_note TEXT,
 refunded_at TEXT,
 refunded_by INTEGER,
 FOREIGN KEY(user_id) REFERENCES users(id), UNIQUE(reference)
);
CREATE TABLE IF NOT EXISTS announcements (
 id INTEGER PRIMARY KEY AUTOINCREMENT, track TEXT NOT NULL CHECK(track IN ('all','teas7','hesi_a2')),
 title TEXT NOT NULL, body_html TEXT, is_active INTEGER NOT NULL DEFAULT 1,
 starts_at TEXT, ends_at TEXT, created_by INTEGER, created_at TEXT NOT NULL,
 FOREIGN KEY(created_by) REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS flashcards (
 id INTEGER PRIMARY KEY AUTOINCREMENT, track TEXT NOT NULL, subject TEXT, subtopic TEXT,
 front_html TEXT NOT NULL, back_html TEXT NOT NULL, mnemonic TEXT,
 is_published INTEGER NOT NULL DEFAULT 0, created_by INTEGER, created_at TEXT NOT NULL,
 FOREIGN KEY(created_by) REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS study_resources (
 id INTEGER PRIMARY KEY AUTOINCREMENT, track TEXT NOT NULL, subject TEXT, title TEXT,
 resource_type TEXT, file_path TEXT, is_free INTEGER NOT NULL DEFAULT 0,
 is_published INTEGER NOT NULL DEFAULT 0, created_by INTEGER, created_at TEXT NOT NULL,
 FOREIGN KEY(created_by) REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS password_reset_tokens (
 id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
 token_hash TEXT NOT NULL, expires_at TEXT NOT NULL, used_at TEXT, created_at TEXT NOT NULL,
 FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE, UNIQUE(token_hash)
);
CREATE TABLE IF NOT EXISTS referrals (
 id INTEGER PRIMARY KEY AUTOINCREMENT, referrer_user_id INTEGER NOT NULL,
 referred_user_id INTEGER NOT NULL, bonus_days_awarded INTEGER NOT NULL DEFAULT 0,
 status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','rewarded')),
 created_at TEXT NOT NULL, rewarded_at TEXT,
 FOREIGN KEY(referrer_user_id) REFERENCES users(id),
 FOREIGN KEY(referred_user_id) REFERENCES users(id), UNIQUE(referred_user_id)
);
CREATE TABLE IF NOT EXISTS admin_audit_log (
 id INTEGER PRIMARY KEY AUTOINCREMENT, actor_user_id INTEGER,
 action TEXT NOT NULL, target_type TEXT NOT NULL, target_id TEXT,
 details TEXT, created_at TEXT NOT NULL,
 FOREIGN KEY(actor_user_id) REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS admin_notes (
 id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
 admin_user_id INTEGER NOT NULL, note TEXT NOT NULL, created_at TEXT NOT NULL,
 FOREIGN KEY(user_id) REFERENCES users(id),
 FOREIGN KEY(admin_user_id) REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS student_outcomes (
 id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, track TEXT NOT NULL,
 official_score REAL, pass_fail TEXT CHECK(pass_fail IN ('pass','fail','pending')),
 test_date TEXT, public_review_consent INTEGER NOT NULL DEFAULT 0,
 created_at TEXT NOT NULL,
 FOREIGN KEY(user_id) REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS login_security_events (
 id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
 event_type TEXT NOT NULL, details TEXT, created_at TEXT NOT NULL,
 FOREIGN KEY(user_id) REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS student_reviews (
 id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, track TEXT NOT NULL,
 display_name TEXT, rating INTEGER NOT NULL CHECK(rating BETWEEN 1 AND 5),
 score_achieved REAL, quote TEXT,
 source_context TEXT NOT NULL CHECK(source_context IN ('post_high_score','post_exam_date','manual')),
 status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','approved','rejected')),
 created_at TEXT NOT NULL, approved_at TEXT,
 FOREIGN KEY(user_id) REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS public_free_test_attempts (
 token_hash TEXT PRIMARY KEY,
 track TEXT NOT NULL CHECK(track IN ('teas7','hesi_a2')),
 test_kind TEXT NOT NULL CHECK(test_kind IN ('subject','mixed','diagnostic')),
 subject TEXT,
 subjects_json TEXT NOT NULL DEFAULT '[]',
 question_ids_json TEXT NOT NULL,
 exam_ids_json TEXT NOT NULL DEFAULT '[]',
 answers_json TEXT NOT NULL DEFAULT '{}',
 duration_minutes INTEGER,
 started_at TEXT NOT NULL,
 deadline_at TEXT,
 status TEXT NOT NULL DEFAULT 'in_progress' CHECK(status IN ('in_progress','submitted')),
 submitted_at TEXT,
 created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_public_free_test_attempts_created
 ON public_free_test_attempts(created_at);
CREATE TABLE IF NOT EXISTS public_diagnostic_leads (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 email TEXT NOT NULL,
 track TEXT NOT NULL CHECK(track IN ('teas7','hesi_a2')),
 consented_at TEXT NOT NULL,
 created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_public_diagnostic_leads_created
 ON public_diagnostic_leads(created_at);
CREATE TABLE IF NOT EXISTS public_free_practice_settings (
 setting_key TEXT PRIMARY KEY,
 setting_value TEXT NOT NULL,
 updated_at TEXT NOT NULL,
 updated_by INTEGER
);
CREATE TABLE IF NOT EXISTS public_free_practice_exclusions (
 question_id INTEGER PRIMARY KEY,
 created_at TEXT NOT NULL,
 created_by INTEGER,
 FOREIGN KEY(question_id) REFERENCES questions(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS public_free_test_statistics (
 attempt_token_hash TEXT PRIMARY KEY,
 track TEXT NOT NULL CHECK(track IN ('teas7','hesi_a2')),
 test_kind TEXT NOT NULL CHECK(test_kind IN ('subject','mixed','diagnostic')),
 subjects_json TEXT NOT NULL DEFAULT '[]',
 started_at TEXT NOT NULL,
 submitted_at TEXT,
 score_pct REAL,
 converted_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_public_free_test_statistics_started
 ON public_free_test_statistics(started_at);
CREATE INDEX IF NOT EXISTS idx_public_free_test_statistics_track_kind
 ON public_free_test_statistics(track,test_kind,started_at);
CREATE TABLE IF NOT EXISTS public_free_practice_maintenance (
 maintenance_key TEXT PRIMARY KEY,
 last_run_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS image_library (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 original_name TEXT NOT NULL COLLATE NOCASE, stored_name TEXT NOT NULL,
 size_bytes INTEGER NOT NULL DEFAULT 0, created_by INTEGER, created_at TEXT NOT NULL,
 FOREIGN KEY(created_by) REFERENCES users(id),
 UNIQUE(original_name), UNIQUE(stored_name)
);
"""

# Additive, nullable columns applied to existing databases. Never rename or drop here.
# questions.image_path already exists and is shared by every question type.
ADDED_COLUMNS = {
    "questions": (("image_caption", "TEXT"), ("image_alt", "TEXT")),
    "passages": (("image_path", "TEXT"), ("image_caption", "TEXT"), ("image_alt", "TEXT")),
    "users": (
        ("last_active_at", "TEXT"), ("referral_source", "TEXT"),
        ("signup_device_type", "TEXT"), ("failed_login_count", "INTEGER NOT NULL DEFAULT 0"),
        ("locked_until", "TEXT"), ("recent_login_locations_json", "TEXT DEFAULT '[]'"),
        ("single_session_kick_count", "INTEGER NOT NULL DEFAULT 0"),
    ),
    "referrals": (("rewarded_at", "TEXT"),),
    "public_free_test_attempts": (("score_pct", "REAL"),),
    "public_diagnostic_leads": (("consent_text", "TEXT"),),
    "payments": (
        ("channel", "TEXT"), ("refund_status", "TEXT NOT NULL DEFAULT 'none'"),
        ("refund_note", "TEXT"), ("refunded_at", "TEXT"), ("refunded_by", "INTEGER"),
    ),
}


def apply_migrations(conn):
    """Add any missing columns. Safe to run repeatedly and from several workers."""
    def missing():
        todo = []
        for table, columns in ADDED_COLUMNS.items():
            present = {row[1] for row in conn.execute("PRAGMA table_info({})".format(table)).fetchall()}
            todo.extend((table, name, kind) for name, kind in columns if name not in present)
        return todo

    if not missing():
        return []
    conn.execute("BEGIN IMMEDIATE")
    try:
        todo = missing()
        for table, name, kind in todo:
            conn.execute("ALTER TABLE {} ADD COLUMN {} {}".format(table, name, kind))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return ["{}.{}".format(table, name) for table, name, _ in todo]


def utcnow():
    return datetime.now(timezone.utc).isoformat()


def get_db_path(app=None):
    if app is not None:
        return app.config["DATABASE"]
    if "db" in g:
        return g.db
    from flask import current_app
    return current_app.config["DATABASE"]


def get_db(app=None):
    if app is not None:
        db_path = app.config["DATABASE"]
    else:
        db_path = get_db_path()
    if "db_connection" not in g:
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        g.db_connection = conn
    return g.db_connection


def close_db(exception=None):
    conn = g.pop("db_connection", None)
    if conn is not None:
        conn.close()


def init_db(app=None):
    if app is None:
        app = current_app
    path = app.config["DATABASE"]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA_SQL)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.executescript("""
CREATE INDEX IF NOT EXISTS idx_questions_track_subject ON questions(track, subject);
CREATE INDEX IF NOT EXISTS idx_exams_track_published ON exams(track, is_published);
CREATE INDEX IF NOT EXISTS idx_attempts_user_status ON exam_attempts(user_id, status);
CREATE INDEX IF NOT EXISTS idx_answers_attempt ON student_answers(attempt_id);
CREATE INDEX IF NOT EXISTS idx_missed_queue_review ON missed_queue(user_id, next_review_at);
CREATE INDEX IF NOT EXISTS idx_question_flags_status ON question_flags(status);
CREATE INDEX IF NOT EXISTS idx_support_status ON support_messages(status);
CREATE INDEX IF NOT EXISTS idx_payments_status ON payments(status);
CREATE INDEX IF NOT EXISTS idx_reset_token_hash ON password_reset_tokens(token_hash);
""")
    conn.commit()
    apply_migrations(conn)
    try:
        bootstrap_admin(app, conn)
    finally:
        conn.close()


WEAK_ADMIN_PASSWORDS = {
    "password", "password123", "admin", "admin123", "changeme",
    "qwerty", "letmein", "welcome", "123456789", "password1",
}


def bootstrap_admin(app, conn=None):
    env_email = os.environ.get("ADMIN_EMAIL")
    env_password = os.environ.get("ADMIN_PASSWORD")
    env_name = os.environ.get("ADMIN_NAME")
    if env_password and app.config.get("FLASK_ENV") == "production":
        if env_password.lower() in WEAK_ADMIN_PASSWORDS:
            raise RuntimeError("ADMIN_PASSWORD is too weak")
        if len(env_password) < 12:
            raise RuntimeError("ADMIN_PASSWORD must contain at least 12 characters in production")
    if not (env_email and env_password and env_name):
        return None
    own_conn = conn is None
    if own_conn:
        conn = sqlite3.connect(app.config["DATABASE"])
        conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT id, role FROM users WHERE email = ?", (env_email.strip().lower(),)).fetchone()
    if row:
        return dict(row)
    password_hash = bcrypt.hashpw(env_password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
    now = utcnow()
    cur = conn.execute(
        "INSERT INTO users (email,password_hash,full_name,role,created_at) VALUES (?,?,?,?,?)",
        (env_email.strip().lower(), password_hash, env_name.strip(), "admin", now),
    )
    conn.commit()
    result = {"id": cur.lastrowid, "email": env_email.strip().lower(), "role": "admin"}
    if own_conn:
        conn.close()
    return result
