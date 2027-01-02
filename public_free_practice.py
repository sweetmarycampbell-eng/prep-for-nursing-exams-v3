"""Database-backed settings, anonymous statistics, and retention for free practice."""
import json
from datetime import datetime, timedelta, timezone

from flask import current_app

import config
from db import utcnow
from public_free_tests import load_public_questions

SETTING_DEFINITIONS = (
    {
        "key": "diagnostic_questions_teas7",
        "label": "TEAS 7 diagnostic questions",
        "type": "int",
        "config_key": "PUBLIC_DIAGNOSTIC_QUESTION_COUNT",
        "range_key": "diagnostic_questions_teas7",
    },
    {
        "key": "diagnostic_questions_hesi_a2",
        "label": "HESI A2 diagnostic questions",
        "type": "int",
        "config_key": "PUBLIC_DIAGNOSTIC_QUESTION_COUNT",
        "range_key": "diagnostic_questions_hesi_a2",
    },
    {
        "key": "diagnostic_duration_minutes",
        "label": "Diagnostic timer (minutes; 0 is untimed)",
        "type": "int",
        "config_key": "PUBLIC_DIAGNOSTIC_DURATION_MINUTES",
        "range_key": "diagnostic_duration_minutes",
    },
    {
        "key": "timed_by_default",
        "label": "Use timers by default",
        "type": "bool",
        "config_key": "PUBLIC_FREE_TEST_TIMED_BY_DEFAULT",
    },
    {
        "key": "subject_page_sample_limit",
        "label": "Subject-page sample question limit",
        "type": "int",
        "config_key": "PUBLIC_SUBJECT_PAGE_QUESTION_LIMIT",
        "range_key": "subject_page_sample_limit",
    },
    {
        "key": "min_questions_per_subject",
        "label": "Minimum eligible questions before warning",
        "type": "int",
        "config_key": "PUBLIC_MIN_QUESTIONS_PER_SUBJECT",
        "range_key": "min_questions_per_subject",
    },
    {
        "key": "email_capture_enabled",
        "label": "Collect diagnostic email leads",
        "type": "bool",
        "config_key": "PUBLIC_DIAGNOSTIC_EMAIL_CAPTURE_ENABLED",
    },
    {
        "key": "consent_text",
        "label": "Email consent text",
        "type": "text",
        "config_key": "PUBLIC_DIAGNOSTIC_CONSENT_TEXT",
    },
    {
        "key": "attempt_retention_days",
        "label": "Detailed attempt retention (days)",
        "type": "int",
        "config_key": "PUBLIC_FREE_TEST_ATTEMPT_RETENTION_DAYS",
        "range_key": "attempt_retention_days",
    },
    {
        "key": "lead_retention_days",
        "label": "Email lead retention (days)",
        "type": "int",
        "config_key": "PUBLIC_DIAGNOSTIC_LEAD_RETENTION_DAYS",
        "range_key": "lead_retention_days",
    },
    {
        "key": "stats_retention_days",
        "label": "Anonymous statistics retention (days)",
        "type": "int",
        "config_key": "PUBLIC_FREE_TEST_STATS_RETENTION_DAYS",
        "range_key": "stats_retention_days",
    },
)
SETTINGS_BY_KEY = {item["key"]: item for item in SETTING_DEFINITIONS}
PUBLIC_SETTING_KEYS = frozenset(SETTINGS_BY_KEY)
_INTERNAL_CLEANUP_KEY = "public_free_practice_cleanup"


def _parse_value(definition, value):
    if definition["type"] == "int":
        return int(value)
    if definition["type"] == "bool":
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in {"1", "true", "yes", "on"}
    return str(value)


def _serialize_value(definition, value):
    if definition["type"] == "bool":
        return "1" if value else "0"
    return str(value)


def setting_default(key):
    definition = SETTINGS_BY_KEY.get(key)
    if definition is None:
        raise KeyError("Unknown free-practice setting.")
    return _parse_value(definition, current_app.config[definition["config_key"]])


def get_public_setting(db, key):
    """Read one saved setting, falling back to the app's current config value."""
    definition = SETTINGS_BY_KEY.get(key)
    if definition is None:
        raise KeyError("Unknown free-practice setting.")
    row = db.execute(
        "SELECT setting_value FROM public_free_practice_settings WHERE setting_key=?",
        (key,),
    ).fetchone()
    if row is None:
        return setting_default(key)
    try:
        return _parse_value(definition, row["setting_value"])
    except (TypeError, ValueError):
        current_app.logger.error("Invalid saved value for public free-practice setting %s.", key)
        return setting_default(key)


def get_public_settings(db):
    return {key: get_public_setting(db, key) for key in PUBLIC_SETTING_KEYS}


def setting_is_saved(db, key):
    return db.execute(
        "SELECT 1 FROM public_free_practice_settings WHERE setting_key=?",
        (key,),
    ).fetchone() is not None


def has_public_question_eligibility(db, question_id, *, ignore_exclusion=False):
    exclusion_clause = "" if ignore_exclusion else """
        AND NOT EXISTS (
          SELECT 1 FROM public_free_practice_exclusions x WHERE x.question_id=q.id
        )
    """
    placeholders = ",".join("?" for _ in ("mcq", "sata", "fill_blank", "ordered"))
    return bool(db.execute(
        f"""SELECT 1 FROM questions q
            JOIN exam_questions eq ON eq.question_id=q.id
            JOIN exams e ON e.id=eq.exam_id
            WHERE q.id=? AND q.qa_status='published'
              AND q.question_type IN ({placeholders})
              AND q.track=e.track AND e.is_free=1 AND e.is_published=1
              {exclusion_clause}
            LIMIT 1""",
        (question_id, "mcq", "sata", "fill_blank", "ordered"),
    ).fetchone())


def _attempt_subjects(attempt):
    try:
        subjects = json.loads(attempt["subjects_json"] or "[]")
    except (TypeError, json.JSONDecodeError):
        subjects = []
    if not isinstance(subjects, list):
        subjects = []
    if not subjects and attempt["subject"]:
        subjects = [attempt["subject"]]
    return [str(subject) for subject in subjects if subject]


def _attempt_question_ids(attempt):
    try:
        question_ids = json.loads(attempt["question_ids_json"] or "[]")
    except (TypeError, json.JSONDecodeError):
        question_ids = []
    if not isinstance(question_ids, list):
        return []
    return [question_id for question_id in question_ids if isinstance(question_id, int)]


def _stats_values(db, attempt):
    subjects = _attempt_subjects(attempt)
    question_ids = _attempt_question_ids(attempt)
    actual_subjects = subjects
    eligible_questions = []
    if question_ids:
        placeholders = ",".join("?" for _ in question_ids)
        rows = db.execute(
            f"""SELECT id,subject FROM questions
                WHERE track=? AND id IN ({placeholders})""",
            (attempt["track"], *question_ids),
        ).fetchall()
        subjects_by_id = {row["id"]: row["subject"] for row in rows}
        if not actual_subjects:
            actual_subjects = list(dict.fromkeys(
                subjects_by_id[question_id]
                for question_id in question_ids
                if question_id in subjects_by_id and subjects_by_id[question_id]
            ))
        questions = load_public_questions(
            db, attempt["track"], subjects if subjects else None
        )
        questions_by_id = {question["id"]: question for question in questions}
        eligible_questions = [
            questions_by_id[question_id]
            for question_id in question_ids
            if question_id in questions_by_id
        ]

    score_pct = attempt["score_pct"]
    if score_pct is None and attempt["status"] == "submitted" and eligible_questions:
        try:
            from routes.public import _build_public_result

            result = _build_public_result(attempt, eligible_questions)
            if result["total"]:
                score_pct = result["percent"]
        except (TypeError, ValueError, KeyError, IndexError, json.JSONDecodeError):
            current_app.logger.exception(
                "Could not backfill an anonymous free-practice score."
            )
    return {
        "subjects_json": json.dumps(actual_subjects, ensure_ascii=False),
        "started_at": attempt["started_at"],
        "submitted_at": attempt["submitted_at"],
        "score_pct": score_pct,
    }


def _insert_attempt_stat(db, attempt):
    values = _stats_values(db, attempt)
    db.execute(
        """INSERT OR IGNORE INTO public_free_test_statistics
           (attempt_token_hash,track,test_kind,subjects_json,started_at,submitted_at,score_pct)
           VALUES (?,?,?,?,?,?,?)""",
        (
            attempt["token_hash"], attempt["track"], attempt["test_kind"],
            values["subjects_json"], values["started_at"], values["submitted_at"],
            values["score_pct"],
        ),
    )


def backfill_public_statistics(db):
    """Copy attempts still present at deployment into the deduplicated stats table."""
    rows = db.execute(
        """SELECT a.* FROM public_free_test_attempts a
           LEFT JOIN public_free_test_statistics s
             ON s.attempt_token_hash=a.token_hash
           WHERE s.attempt_token_hash IS NULL
           ORDER BY a.started_at,a.token_hash"""
    ).fetchall()
    for attempt in rows:
        _insert_attempt_stat(db, attempt)


def record_started_stat(db, token_hash, track, test_kind, questions, started_at):
    subjects = list(dict.fromkeys(
        question["subject"] for question in questions if question.get("subject")
    ))
    db.execute(
        """INSERT INTO public_free_test_statistics
           (attempt_token_hash,track,test_kind,subjects_json,started_at)
           VALUES (?,?,?,?,?)""",
        (
            token_hash, track, test_kind,
            json.dumps(subjects, ensure_ascii=False), started_at,
        ),
    )


def record_submitted_stat(db, token_hash, submitted_at, score_pct):
    db.execute(
        """UPDATE public_free_test_statistics
           SET submitted_at=?,score_pct=?
           WHERE attempt_token_hash=? AND submitted_at IS NULL""",
        (submitted_at, score_pct, token_hash),
    )


def record_diagnostic_signup_conversion(db, tokens, track, converted_at=None):
    if not isinstance(tokens, list) or not tokens:
        return False
    import hashlib

    token_hashes = list(dict.fromkeys(
        hashlib.sha256(token.encode("utf-8")).hexdigest()
        for token in tokens
        if isinstance(token, str) and token
    ))
    if not token_hashes:
        return False
    placeholders = ",".join("?" for _ in token_hashes)
    attempt = db.execute(
        f"""SELECT * FROM public_free_test_attempts
            WHERE token_hash IN ({placeholders}) AND track=?
              AND test_kind='diagnostic' AND status='submitted'
            ORDER BY submitted_at DESC,started_at DESC LIMIT 1""",
        (*token_hashes, track),
    ).fetchone()
    if not attempt:
        return False
    _insert_attempt_stat(db, attempt)
    cursor = db.execute(
        """UPDATE public_free_test_statistics SET converted_at=?
           WHERE attempt_token_hash=? AND submitted_at IS NOT NULL
             AND converted_at IS NULL""",
        (converted_at or utcnow(), attempt["token_hash"]),
    )
    return cursor.rowcount == 1


def _utc_now(value=None):
    now = value or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _cutoff(days, now):
    return (now - timedelta(days=days)).isoformat()


def expired_record_counts(db, settings, now=None):
    now = _utc_now(now)
    cutoffs = {
        "attempts": _cutoff(settings["attempt_retention_days"], now),
        "leads": _cutoff(settings["lead_retention_days"], now),
        "statistics": _cutoff(settings["stats_retention_days"], now),
    }
    return {
        "attempts": db.execute(
            "SELECT COUNT(*) FROM public_free_test_attempts WHERE created_at<?",
            (cutoffs["attempts"],),
        ).fetchone()[0],
        "leads": db.execute(
            "SELECT COUNT(*) FROM public_diagnostic_leads WHERE created_at<?",
            (cutoffs["leads"],),
        ).fetchone()[0],
        "statistics": db.execute(
            "SELECT COUNT(*) FROM public_free_test_statistics WHERE started_at<?",
            (cutoffs["statistics"],),
        ).fetchone()[0],
    }


def run_free_practice_cleanup(db, force=False, now=None):
    """Backfill before deleting, and throttle routine cleanup across app workers."""
    now = _utc_now(now)
    now_iso = now.isoformat()
    db.execute("BEGIN IMMEDIATE")
    try:
        last_run = db.execute(
            """SELECT last_run_at FROM public_free_practice_maintenance
               WHERE maintenance_key=?""",
            (_INTERNAL_CLEANUP_KEY,),
        ).fetchone()
        if not force and last_run:
            try:
                last_at = datetime.fromisoformat(last_run["last_run_at"])
                if last_at.tzinfo is None:
                    last_at = last_at.replace(tzinfo=timezone.utc)
            except (TypeError, ValueError):
                last_at = None
            if last_at and now - last_at.astimezone(timezone.utc) < timedelta(hours=1):
                db.commit()
                return {"attempts": 0, "leads": 0, "statistics": 0, "skipped": True}

        backfill_public_statistics(db)
        settings = get_public_settings(db)
        cutoffs = {
            "attempts": _cutoff(settings["attempt_retention_days"], now),
            "leads": _cutoff(settings["lead_retention_days"], now),
            "statistics": _cutoff(settings["stats_retention_days"], now),
        }
        deleted = {
            "attempts": db.execute(
                "DELETE FROM public_free_test_attempts WHERE created_at<?",
                (cutoffs["attempts"],),
            ).rowcount,
            "leads": db.execute(
                "DELETE FROM public_diagnostic_leads WHERE created_at<?",
                (cutoffs["leads"],),
            ).rowcount,
            "statistics": db.execute(
                "DELETE FROM public_free_test_statistics WHERE started_at<?",
                (cutoffs["statistics"],),
            ).rowcount,
        }
        db.execute(
            """INSERT INTO public_free_practice_maintenance(maintenance_key,last_run_at)
               VALUES (?,?) ON CONFLICT(maintenance_key) DO UPDATE SET last_run_at=excluded.last_run_at""",
            (_INTERNAL_CLEANUP_KEY, now_iso),
        )
        db.commit()
        return {**deleted, "skipped": False}
    except Exception:
        db.rollback()
        raise
