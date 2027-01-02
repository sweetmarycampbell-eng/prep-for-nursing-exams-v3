"""Admin controls for anonymous free-practice content, settings, and records."""
import csv
import io
import json
import math
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from flask import abort, current_app, flash, make_response, redirect, request, session, url_for

import config
from db import get_db, utcnow
from exam_display import plain_text
from public_free_practice import (
    SETTING_DEFINITIONS,
    SETTINGS_BY_KEY,
    expired_record_counts,
    get_public_setting,
    get_public_settings,
    has_public_question_eligibility,
    run_free_practice_cleanup,
    setting_default,
    setting_is_saved,
    _serialize_value,
)
from public_free_tests import (
    PUBLIC_TRACKS,
    SUPPORTED_QUESTION_TYPES,
    diagnostic_question_set,
    load_public_questions,
    subject_slug,
)
from security import csv_safe_cell, is_safe_url, role_required


_PAGE_SIZE = 25
_QUESTION_PAGE_SIZE = 30
_RETENTION_KEYS = ("attempt_retention_days", "lead_retention_days", "stats_retention_days")


def _page_number(_as_int, name="page"):
    try:
        return _as_int(request.args.get(name, "1"), "Page", 1)
    except ValueError:
        abort(400)


def _range_for(definition):
    range_key = definition.get("range_key")
    if not range_key:
        return None, None
    return current_app.config["PUBLIC_FREE_PRACTICE_SETTING_RANGES"][range_key]


def _setting_page_rows(db, values=None, errors=None):
    values = values or get_public_settings(db)
    errors = errors or {}
    rows = []
    for definition in SETTING_DEFINITIONS:
        key = definition["key"]
        minimum, maximum = _range_for(definition)
        default = setting_default(key)
        warning = None
        if definition["type"] == "int" and (
            (minimum is not None and default < minimum)
            or (maximum is not None and default > maximum)
        ):
            warning = "The configured default is outside the editable range; it remains active until changed."
        if key == "email_capture_enabled" and values[key] and not values["consent_text"].strip():
            warning = "Email capture is enabled with empty consent text; public capture is suppressed."
        rows.append({
            **definition,
            "value": values[key],
            "default": default,
            "saved": setting_is_saved(db, key),
            "minimum": minimum,
            "maximum": maximum,
            "error": errors.get(key),
            "warning": warning,
        })
    return rows


def _render_settings(render_portal, values=None, errors=None, message=None):
    db = get_db()
    return render_portal(
        "admin/free_practice_settings.html",
        "Free practice settings",
        request.path,
        active_tab="settings",
        settings=_setting_page_rows(db, values, errors),
        page_message=message,
        consent_max_length=current_app.config["PUBLIC_DIAGNOSTIC_CONSENT_TEXT_MAX_LENGTH"],
        retention_defaults={
            "attempt_retention_days": setting_default("attempt_retention_days"),
            "lead_retention_days": setting_default("lead_retention_days"),
            "stats_retention_days": setting_default("stats_retention_days"),
        },
    )


def _form_boolean(form, key):
    values = form.getlist(key)
    if not values or values[-1] not in {"0", "1"}:
        raise ValueError("Choose on or off for {}.".format(SETTINGS_BY_KEY[key]["label"]))
    return values[-1] == "1"


def _validate_settings(form, current_settings, as_int):
    values = {}
    errors = {}
    ranges = current_app.config["PUBLIC_FREE_PRACTICE_SETTING_RANGES"]
    for definition in SETTING_DEFINITIONS:
        key = definition["key"]
        try:
            if definition["type"] == "int":
                minimum, maximum = ranges[definition["range_key"]]
                values[key] = as_int(
                    form.get(key), definition["label"], minimum, maximum
                )
            elif definition["type"] == "bool":
                values[key] = _form_boolean(form, key)
            else:
                text = (form.get(key, "") or "").strip()
                if len(text) > current_app.config["PUBLIC_DIAGNOSTIC_CONSENT_TEXT_MAX_LENGTH"]:
                    raise ValueError("Consent text must be no more than 500 characters.")
                if any(ord(char) < 32 and char not in "\t\n\r" for char in text):
                    raise ValueError("Consent text must be plain text.")
                values[key] = text
        except ValueError as exc:
            errors[key] = str(exc)
            values[key] = form.get(key, current_settings[key])
    if values.get("email_capture_enabled") and not str(values.get("consent_text", "")).strip():
        errors["consent_text"] = "Consent text is required when email capture is on."
    return values, errors


def _retention_shortened(old, new):
    return any(new[key] < old[key] for key in _RETENTION_KEYS)


def _setting_confirmation(render_portal, values, reset_key=None, counts=None):
    db = get_db()
    counts = counts or expired_record_counts(db, values)
    return render_portal(
        "admin/free_practice_confirm_retention.html",
        "Confirm shorter retention",
        request.path,
        active_tab="settings",
        setting_definitions=SETTING_DEFINITIONS,
        confirm_values=values,
        reset_key=reset_key,
        counts=counts,
    )


def _delete_expired_now(db, audit):
    deleted = run_free_practice_cleanup(db, force=True)
    db.execute("BEGIN IMMEDIATE")
    audit(
        db, "cleanup_free_practice", "public_free_practice", "expired",
        {key: deleted[key] for key in ("attempts", "leads", "statistics")},
    )
    db.commit()
    return deleted


def _subject_order(track, subjects):
    preset = list(config.TRACK_SUBJECT_PRESETS.get(track, {}))
    return sorted(
        {subject for subject in subjects if subject},
        key=lambda subject: (
            preset.index(subject) if subject in preset else len(preset),
            str(subject).casefold(),
        ),
    )


def _content_overview(db):
    minimum = int(get_public_setting(db, "min_questions_per_subject"))
    result = {}
    for track in PUBLIC_TRACKS.values():
        eligible = load_public_questions(db, track)
        counts = Counter(item["subject"] for item in eligible)
        actual_subjects = {
            row["subject"] for row in db.execute(
                """SELECT subject FROM exams WHERE track=? AND subject IS NOT NULL
                   UNION SELECT subject FROM questions WHERE track=? AND subject IS NOT NULL""",
                (track, track),
            ).fetchall()
        }
        subjects = _subject_order(
            track, set(config.TRACK_SUBJECT_PRESETS.get(track, {})) | actual_subjects
        )
        available_subjects = [subject for subject in subjects if counts[subject]]
        setting_key = (
            "diagnostic_questions_teas7"
            if track == "teas7"
            else "diagnostic_questions_hesi_a2"
        )
        diagnostic_limit = int(get_public_setting(db, setting_key))
        diagnostic = diagnostic_question_set(
            eligible, available_subjects, diagnostic_limit
        )
        diagnostic_counts = Counter(item["subject"] for item in diagnostic)
        result[track] = {
            "subjects": [
                {
                    "subject": subject,
                    "eligible_count": counts[subject],
                    "diagnostic_count": diagnostic_counts[subject],
                    "below_minimum": counts[subject] < minimum,
                }
                for subject in subjects
            ],
            "eligible_total": len(eligible),
            "diagnostic_limit": diagnostic_limit,
            "diagnostic_shortfall": len(eligible) < diagnostic_limit,
            "minimum": minimum,
        }

    public_ids = [item["id"] for track in PUBLIC_TRACKS.values()
                  for item in load_public_questions(db, track)]
    public_paid_shared = []
    if public_ids:
        placeholders = ",".join("?" for _ in public_ids)
        rows = db.execute(
            f"""SELECT q.id,q.track,q.subject,q.question_type,q.stem_html,q.passage_id,
                       (SELECT COUNT(DISTINCT paid.id) FROM exam_questions peq
                        JOIN exams paid ON paid.id=peq.exam_id
                        WHERE peq.question_id=q.id AND paid.is_free=0) AS paid_exam_count,
                       (SELECT COUNT(DISTINCT paid.id) FROM questions pq
                        JOIN exam_questions peq ON peq.question_id=pq.id
                        JOIN exams paid ON paid.id=peq.exam_id
                        WHERE pq.passage_id=q.passage_id AND paid.is_free=0) AS paid_passage_exam_count
                FROM questions q WHERE q.id IN ({placeholders})
                ORDER BY q.track,q.subject,q.id""",
            public_ids,
        ).fetchall()
        public_paid_shared = [
            {**dict(row), "preview": plain_text(row["stem_html"])}
            for row in rows if row["paid_exam_count"] or row["paid_passage_exam_count"]
        ]

    mismatch_rows = db.execute(
        """SELECT DISTINCT q.id,q.track,q.subject,q.question_type,q.stem_html,
                  e.id AS exam_id,e.title AS exam_title,e.subject AS exam_subject
           FROM exam_questions eq JOIN exams e ON e.id=eq.exam_id
           JOIN questions q ON q.id=eq.question_id
           WHERE e.subject IS NOT NULL AND e.subject<>q.subject
           ORDER BY e.track,e.title,q.id LIMIT 200"""
    ).fetchall()
    mismatches = [
        {**dict(row), "preview": plain_text(row["stem_html"])}
        for row in mismatch_rows
    ]
    return {
        "tracks": result,
        "public_paid_shared": public_paid_shared,
        "subject_mismatches": mismatches,
    }


def _exam_filters(args):
    filters = {
        "track": args.get("track", ""),
        "subject": args.get("subject", ""),
        "exam_kind": args.get("exam_kind", ""),
        "is_free": args.get("is_free", ""),
        "is_published": args.get("is_published", ""),
    }
    clauses = []
    params = []
    if filters["track"] in PUBLIC_TRACKS.values():
        clauses.append("e.track=?")
        params.append(filters["track"])
    else:
        filters["track"] = ""
    valid_subjects = {
        subject for presets in config.TRACK_SUBJECT_PRESETS.values()
        for subject in presets
    }
    if filters["subject"]:
        if filters["subject"] not in valid_subjects:
            abort(400)
        clauses.append("e.subject=?")
        params.append(filters["subject"])
    valid_kinds = {"practice_ladder", "subject_quiz", "full_simulation", "diagnostic", "free_sample"}
    if filters["exam_kind"]:
        if filters["exam_kind"] not in valid_kinds:
            abort(400)
        clauses.append("e.exam_kind=?")
        params.append(filters["exam_kind"])
    if filters["is_free"] in {"0", "1"}:
        clauses.append("e.is_free=?")
        params.append(int(filters["is_free"]))
    else:
        filters["is_free"] = ""
    if filters["is_published"] in {"0", "1"}:
        clauses.append("e.is_published=?")
        params.append(int(filters["is_published"]))
    else:
        filters["is_published"] = ""
    return filters, (" WHERE " + " AND ".join(clauses) if clauses else ""), params


def _public_question_reason(db, question, exam):
    reasons = []
    if question["qa_status"] != "published":
        reasons.append("Question not published ({})".format(question["qa_status"]))
    if question["question_type"] == "hotspot":
        reasons.append("Hotspot")
    if question["track"] != exam["track"]:
        reasons.append("Track mismatch")
    excluded = db.execute(
        "SELECT 1 FROM public_free_practice_exclusions WHERE question_id=?",
        (question["id"],),
    ).fetchone()
    if excluded:
        reasons.append("Excluded by me")
    if not has_public_question_eligibility(db, question["id"]):
        if not reasons:
            reasons.append("Exam is paid or unpublished")
        elif not any("Exam is paid or unpublished" in item for item in reasons):
            has_active_exam = db.execute(
                """SELECT 1 FROM exam_questions eq JOIN exams e ON e.id=eq.exam_id
                   JOIN questions q ON q.id=eq.question_id
                   WHERE q.id=? AND e.track=q.track AND e.is_free=1 AND e.is_published=1
                   LIMIT 1""",
                (question["id"],),
            ).fetchone()
            if not has_active_exam:
                reasons.append("Exam is paid or unpublished")
    return " · ".join(reasons) if reasons else "Eligible"


def _exposure_summary(db, exam, field, value):
    target_free = int(value) if field == "is_free" else int(exam["is_free"])
    target_published = int(value) if field == "is_published" else int(exam["is_published"])
    if not (target_free and target_published):
        return {"new_question_count": 0, "shared_paid_count": 0, "shared_passage_count": 0}
    placeholders = ",".join("?" for _ in SUPPORTED_QUESTION_TYPES)
    questions = db.execute(
        f"""SELECT DISTINCT q.id,q.passage_id FROM exam_questions eq
            JOIN questions q ON q.id=eq.question_id
            WHERE eq.exam_id=? AND q.track=? AND q.qa_status='published'
              AND q.question_type IN ({placeholders})
              AND NOT EXISTS (
                SELECT 1 FROM public_free_practice_exclusions x WHERE x.question_id=q.id
              )""",
        (exam["id"], exam["track"], *SUPPORTED_QUESTION_TYPES),
    ).fetchall()
    new_ids = []
    shared_paid_ids = set()
    shared_passage_ids = set()
    for question in questions:
        already_public = db.execute(
            """SELECT 1 FROM exam_questions eq JOIN exams e ON e.id=eq.exam_id
               JOIN questions q ON q.id=eq.question_id
               WHERE eq.question_id=? AND e.id<>? AND e.track=q.track
                 AND e.is_free=1 AND e.is_published=1 LIMIT 1""",
            (question["id"], exam["id"]),
        ).fetchone()
        if not already_public:
            new_ids.append(question["id"])
        paid = db.execute(
            """SELECT 1 FROM exam_questions eq JOIN exams e ON e.id=eq.exam_id
               WHERE eq.question_id=? AND e.id<>? AND e.is_free=0 LIMIT 1""",
            (question["id"], exam["id"]),
        ).fetchone()
        if paid:
            shared_paid_ids.add(question["id"])
        passage_id = question["passage_id"]
        if passage_id:
            paid_passage = db.execute(
                """SELECT 1 FROM questions pq
                   JOIN exam_questions peq ON peq.question_id=pq.id
                   JOIN exams pe ON pe.id=peq.exam_id
                   WHERE pq.passage_id=? AND pe.id<>? AND pe.is_free=0 LIMIT 1""",
                (passage_id, exam["id"]),
            ).fetchone()
            if paid_passage:
                shared_passage_ids.add(passage_id)
    return {
        "new_question_count": len(new_ids),
        "shared_paid_count": len(shared_paid_ids),
        "shared_passage_count": len(shared_passage_ids),
    }


def _question_page_rows(db, exam, page):
    count = db.execute(
        "SELECT COUNT(*) FROM exam_questions WHERE exam_id=?",
        (exam["id"],),
    ).fetchone()[0]
    pages = max(1, math.ceil(count / _QUESTION_PAGE_SIZE))
    page = min(page, pages)
    offset = (page - 1) * _QUESTION_PAGE_SIZE
    rows = db.execute(
        """SELECT q.id,q.track,q.subject,q.question_type,q.qa_status,q.stem_html,
                  q.passage_id,eq.question_order
           FROM exam_questions eq JOIN questions q ON q.id=eq.question_id
           WHERE eq.exam_id=? ORDER BY COALESCE(eq.section_id,0),eq.question_order,eq.id
           LIMIT ? OFFSET ?""",
        (exam["id"], _QUESTION_PAGE_SIZE, offset),
    ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["preview"] = plain_text(row["stem_html"])
        item["is_public"] = has_public_question_eligibility(db, row["id"])
        item["reason"] = "" if item["is_public"] else _public_question_reason(db, row, exam)
        item["excluded"] = db.execute(
            "SELECT 1 FROM public_free_practice_exclusions WHERE question_id=?",
            (row["id"],),
        ).fetchone() is not None
        item["can_include"] = (
            item["excluded"]
            and has_public_question_eligibility(db, row["id"], ignore_exclusion=True)
        )
        result.append(item)
    return result, count, pages, page


def _question_return_target():
    target = request.form.get("return_to", "")
    if (
        target.startswith("/admin/free-practice/")
        and is_safe_url(target)
    ):
        return target
    return url_for("admin.free_practice_content")


def register_routes(blueprint, render_portal, audit, as_int):
    @role_required("admin")
    def index():
        return redirect(url_for("admin.free_practice_settings"))

    @role_required("admin")
    def settings():
        db = get_db()
        if request.method == "GET":
            run_free_practice_cleanup(db)
            return _render_settings(render_portal)

        action = request.form.get("action", "save")
        if action == "reset":
            key = request.form.get("setting_key", "")
            if key not in SETTINGS_BY_KEY:
                abort(400)
            old_values = get_public_settings(db)
            new_default = setting_default(key)
            proposed = dict(old_values)
            proposed[key] = new_default
            is_shorter = key in _RETENTION_KEYS and new_default < old_values[key]
            if is_shorter and request.form.get("confirm_retention") != "1":
                return _setting_confirmation(
                    render_portal, proposed, reset_key=key
                )
            db.execute("BEGIN IMMEDIATE")
            old_values = get_public_settings(db)
            new_default = setting_default(key)
            is_shorter = key in _RETENTION_KEYS and new_default < old_values[key]
            if is_shorter and request.form.get("confirm_retention") != "1":
                db.rollback()
                proposed = dict(old_values)
                proposed[key] = new_default
                return _setting_confirmation(render_portal, proposed, reset_key=key)
            old = old_values[key]
            db.execute(
                "DELETE FROM public_free_practice_settings WHERE setting_key=?",
                (key,),
            )
            audit(
                db, "reset_free_practice_setting", "public_free_practice_setting", key,
                {"old": old, "new": new_default},
            )
            db.commit()
            if is_shorter:
                _delete_expired_now(db, audit)
            flash("{} reset to its config default.".format(SETTINGS_BY_KEY[key]["label"]), "success")
            return redirect(url_for("admin.free_practice_settings"))
        if action != "save":
            abort(400)

        values, errors = _validate_settings(
            request.form, get_public_settings(db), as_int
        )
        if errors:
            return _render_settings(render_portal, values, errors)

        confirmed = request.form.get("confirm_retention") == "1"
        db.execute("BEGIN IMMEDIATE")
        old_values = get_public_settings(db)
        shorter = _retention_shortened(old_values, values)
        if shorter and not confirmed:
            db.rollback()
            return _setting_confirmation(
                render_portal, values,
                counts=expired_record_counts(db, values),
            )
        if shorter:
            counts = expired_record_counts(db, values)
        else:
            counts = None
        changes = {
            key: {"old": old_values[key], "new": values[key]}
            for key in values if old_values[key] != values[key]
        }
        now = utcnow()
        for definition in SETTING_DEFINITIONS:
            key = definition["key"]
            db.execute(
                """INSERT INTO public_free_practice_settings
                   (setting_key,setting_value,updated_at,updated_by)
                   VALUES (?,?,?,?)
                   ON CONFLICT(setting_key) DO UPDATE SET
                     setting_value=excluded.setting_value,
                     updated_at=excluded.updated_at,
                     updated_by=excluded.updated_by""",
                (key, _serialize_value(definition, values[key]), now, session["user_id"]),
            )
        if changes:
            audit(db, "update_free_practice_settings", "public_free_practice_settings", "all", changes)
        db.commit()
        if shorter:
            deleted = _delete_expired_now(db, audit)
            flash(
                "Settings saved. Cleanup removed {} attempts, {} email leads, and {} statistics rows.".format(
                    deleted["attempts"], deleted["leads"], deleted["statistics"]
                ),
                "success",
            )
        else:
            flash("Free-practice settings saved.", "success")
        return redirect(url_for("admin.free_practice_settings"))

    @role_required("admin")
    def content():
        db = get_db()
        run_free_practice_cleanup(db)
        overview = _content_overview(db)
        filters, where, params = _exam_filters(request.args)
        page = _page_number(as_int)
        total = db.execute("SELECT COUNT(*) FROM exams e" + where, params).fetchone()[0]
        pages = max(1, math.ceil(total / _PAGE_SIZE))
        if page > pages:
            page = pages
        offset = (page - 1) * _PAGE_SIZE
        placeholders = ",".join("?" for _ in SUPPORTED_QUESTION_TYPES)
        exams = db.execute(
            f"""SELECT e.*,
                       (SELECT COUNT(*) FROM exam_questions eq WHERE eq.exam_id=e.id) AS total_questions,
                       (SELECT COUNT(DISTINCT q.id) FROM exam_questions eq
                        JOIN questions q ON q.id=eq.question_id
                        WHERE eq.exam_id=e.id AND e.is_free=1 AND e.is_published=1
                          AND q.track=e.track AND q.qa_status='published'
                          AND q.question_type IN ({placeholders})
                          AND NOT EXISTS (
                            SELECT 1 FROM public_free_practice_exclusions x WHERE x.question_id=q.id
                          )) AS eligible_questions
                FROM exams e{where}
                ORDER BY e.track,e.subject COLLATE NOCASE,e.exam_kind,e.ladder_order,e.title,e.id
                LIMIT ? OFFSET ?""",
            (*SUPPORTED_QUESTION_TYPES, *params, _PAGE_SIZE, offset),
        ).fetchall()
        previous_args = dict(filters)
        next_args = dict(filters)
        if page > 1:
            previous_args["page"] = page - 1
        if page < pages:
            next_args["page"] = page + 1
        return render_portal(
            "admin/free_practice_content.html",
            "Free practice content",
            request.path,
            active_tab="content",
            overview=overview,
            exams=exams,
            filters=filters,
            subjects_by_track=config.TRACK_SUBJECT_PRESETS,
            exam_kinds=("practice_ladder", "subject_quiz", "full_simulation", "diagnostic", "free_sample"),
            page=page,
            pages=pages,
            total=total,
            previous_url=(
                url_for("admin.free_practice_content", **previous_args)
                if page > 1 else None
            ),
            next_url=(
                url_for("admin.free_practice_content", **next_args)
                if page < pages else None
            ),
            public_paid_shared=overview["public_paid_shared"],
            subject_mismatches=overview["subject_mismatches"],
        )

    @role_required("admin")
    def exam_questions(exam_id):
        db = get_db()
        run_free_practice_cleanup(db)
        exam = db.execute("SELECT * FROM exams WHERE id=?", (exam_id,)).fetchone()
        if not exam:
            abort(404)
        page = _page_number(as_int)
        questions, total, pages, page = _question_page_rows(db, exam, page)
        return render_portal(
            "admin/free_practice_exam.html",
            "Free practice · {}".format(exam["title"]),
            request.path,
            active_tab="content",
            exam=exam,
            questions=questions,
            page=page,
            pages=pages,
            total=total,
        )

    @role_required("admin")
    def change_exam_flags(exam_id):
        db = get_db()
        exam = db.execute("SELECT * FROM exams WHERE id=?", (exam_id,)).fetchone()
        if not exam:
            abort(404)
        field = request.form.get("field", "")
        if field not in {"is_free", "is_published"}:
            abort(400)
        value_text = request.form.get("value", "")
        if value_text not in {"0", "1"}:
            abort(400)
        value = int(value_text)
        old = int(exam[field])
        if value == old:
            flash("No exam status change was needed.", "info")
            return redirect(url_for("admin.free_practice_content"))

        exposure = _exposure_summary(db, exam, field, value)
        target_free = value if field == "is_free" else int(exam["is_free"])
        target_published = value if field == "is_published" else int(exam["is_published"])
        exposes = bool(
            target_free and target_published
            and not (int(exam["is_free"]) and int(exam["is_published"]))
        )
        if exposes and request.form.get("confirm_exposure") != "1":
            return render_portal(
                "admin/free_practice_confirm_exam.html",
                "Confirm public exam change",
                request.path,
                active_tab="content",
                exam=exam,
                field=field,
                value=value,
                exposure=exposure,
            )
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "UPDATE exams SET {}=?,updated_at=? WHERE id=?".format(field),
            (value, utcnow(), exam_id),
        )
        audit(
            db, "change_free_practice_exam_visibility", "exam", exam_id,
            {
                "field": field,
                "old": old,
                "new": value,
                "questions_becoming_public": exposure["new_question_count"],
                "shared_paid_questions": exposure["shared_paid_count"],
                "shared_paid_passages": exposure["shared_passage_count"],
            },
        )
        db.commit()
        flash("Exam status updated. Signed-in student access uses these exam flags too.", "success")
        return redirect(url_for("admin.free_practice_content"))

    @role_required("admin")
    def change_question_exclusion(question_id):
        db = get_db()
        action = request.form.get("action", "")
        if action not in {"exclude", "include"}:
            abort(400)
        question = db.execute("SELECT * FROM questions WHERE id=?", (question_id,)).fetchone()
        if not question:
            abort(404)
        if not has_public_question_eligibility(
            db, question_id, ignore_exclusion=True
        ):
            flash("This question is not otherwise eligible for anonymous public practice.", "error")
            return redirect(_question_return_target())
        current = db.execute(
            "SELECT 1 FROM public_free_practice_exclusions WHERE question_id=?",
            (question_id,),
        ).fetchone() is not None
        new_excluded = action == "exclude"
        if current == new_excluded:
            flash("No question exclusion change was needed.", "info")
            return redirect(_question_return_target())
        db.execute("BEGIN IMMEDIATE")
        if new_excluded:
            db.execute(
                """INSERT INTO public_free_practice_exclusions
                   (question_id,created_at,created_by) VALUES (?,?,?)""",
                (question_id, utcnow(), session["user_id"]),
            )
        else:
            db.execute(
                "DELETE FROM public_free_practice_exclusions WHERE question_id=?",
                (question_id,),
            )
        audit(
            db, "exclude_public_question" if new_excluded else "include_public_question",
            "question", question_id,
            {"excluded": new_excluded, "track": question["track"], "subject": question["subject"]},
        )
        db.commit()
        flash(
            "Question {} anonymous public practice.".format(
                "excluded from" if new_excluded else "included in"
            ),
            "success",
        )
        return redirect(_question_return_target())

    @role_required("admin")
    def statistics():
        db = get_db()
        run_free_practice_cleanup(db)
        from_zone = request.args.get("from", "")
        to_zone = request.args.get("to", "")
        try:
            from_day = date.fromisoformat(from_zone) if from_zone else None
            to_day = date.fromisoformat(to_zone) if to_zone else None
        except ValueError:
            abort(400)
        if from_day and to_day and from_day > to_day:
            abort(400)
        display_zone_name = current_app.config.get("DISPLAY_TIME_ZONE", "Africa/Nairobi")
        try:
            display_zone = ZoneInfo(display_zone_name)
        except ZoneInfoNotFoundError:
            current_app.logger.error("Invalid statistics display time zone %s.", display_zone_name)
            display_zone = ZoneInfo("UTC")
        rows = db.execute(
            """SELECT track,test_kind,subjects_json,started_at,submitted_at,
                      score_pct,converted_at
               FROM public_free_test_statistics ORDER BY started_at"""
        ).fetchall()
        groups = {
            "track": {},
            "test_kind": {},
            "subject": {},
            "day": {},
        }
        conversions = {
            track: {"submitted": 0, "converted": 0}
            for track in PUBLIC_TRACKS.values()
        }
        oldest = None
        for row in rows:
            try:
                started = datetime.fromisoformat(row["started_at"])
                if started.tzinfo is None:
                    started = started.replace(tzinfo=timezone.utc)
                local = started.astimezone(display_zone)
            except (TypeError, ValueError):
                current_app.logger.warning("Skipping an invalid anonymous statistics timestamp.")
                continue
            local_day = local.date()
            oldest = min(oldest, local) if oldest else local
            if (from_day and local_day < from_day) or (to_day and local_day > to_day):
                continue
            if row["test_kind"] == "diagnostic" and row["submitted_at"]:
                conversions[row["track"]]["submitted"] += 1
                if row["converted_at"]:
                    conversions[row["track"]]["converted"] += 1
            subjects = []
            try:
                subjects = json.loads(row["subjects_json"] or "[]")
            except (TypeError, json.JSONDecodeError):
                current_app.logger.warning("Skipping invalid subject labels in anonymous statistics.")
            if not isinstance(subjects, list):
                subjects = []
            dimensions = (
                ("track", row["track"]),
                ("test_kind", row["test_kind"]),
                ("day", local_day.isoformat()),
            )
            for dimension, key in dimensions:
                bucket = groups[dimension].setdefault(
                    key, {"started": 0, "submitted": 0, "scores": [], "missing": 0}
                )
                bucket["started"] += 1
                if row["submitted_at"]:
                    bucket["submitted"] += 1
                    if row["score_pct"] is None:
                        bucket["missing"] += 1
                    else:
                        bucket["scores"].append(float(row["score_pct"]))
            for subject in dict.fromkeys(str(value) for value in subjects if value):
                bucket = groups["subject"].setdefault(
                    (row["track"], subject),
                    {"started": 0, "submitted": 0, "scores": [], "missing": 0},
                )
                bucket["started"] += 1
                if row["submitted_at"]:
                    bucket["submitted"] += 1
                    if row["score_pct"] is None:
                        bucket["missing"] += 1
                    else:
                        bucket["scores"].append(float(row["score_pct"]))

        def finalize(values):
            result = []
            for key, bucket in values.items():
                result.append({
                    "key": key,
                    "started": bucket["started"],
                    "submitted": bucket["submitted"],
                    "completion_pct": (
                        round(100 * bucket["submitted"] / bucket["started"], 1)
                        if bucket["started"] else None
                    ),
                    "average_score": (
                        round(sum(bucket["scores"]) / len(bucket["scores"]), 1)
                        if bucket["scores"] else None
                    ),
                    "missing_scores": bucket["missing"],
                })
            return result

        def sort_key(item):
            return tuple(str(value).casefold() for value in item["key"]) if isinstance(item["key"], tuple) else str(item["key"]).casefold()

        track_rows = sorted(finalize(groups["track"]), key=sort_key)
        kind_rows = sorted(finalize(groups["test_kind"]), key=sort_key)
        subject_rows = sorted(finalize(groups["subject"]), key=sort_key)
        day_rows = sorted(finalize(groups["day"]), key=sort_key)
        for track, counts in conversions.items():
            counts["percent"] = (
                round(100 * counts["converted"] / counts["submitted"], 1)
                if counts["submitted"] else None
            )
        return render_portal(
            "admin/free_practice_statistics.html",
            "Free practice statistics",
            request.path,
            active_tab="statistics",
            filters={"from": from_zone, "to": to_zone},
            track_rows=track_rows,
            kind_rows=kind_rows,
            subject_rows=subject_rows,
            day_rows=day_rows,
            conversions=conversions,
            oldest_started=oldest.isoformat() if oldest else None,
            time_zone=display_zone_name,
            no_data=not any(groups.values()),
        )

    @role_required("admin")
    def email_leads():
        db = get_db()
        run_free_practice_cleanup(db)
        page = _page_number(as_int)
        retention_days = int(get_public_setting(db, "lead_retention_days"))
        cutoff = (
            datetime.now(timezone.utc) - timedelta(days=retention_days)
        ).isoformat()
        total = db.execute(
            "SELECT COUNT(*) FROM public_diagnostic_leads WHERE created_at>=?",
            (cutoff,),
        ).fetchone()[0]
        pages = max(1, math.ceil(total / _PAGE_SIZE))
        page = min(page, pages)
        rows = db.execute(
            """SELECT id,email,track,consented_at,consent_text,created_at
               FROM public_diagnostic_leads WHERE created_at>=?
               ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?""",
            (cutoff, _PAGE_SIZE, (page - 1) * _PAGE_SIZE),
        ).fetchall()
        response = make_response(render_portal(
            "admin/free_practice_leads.html",
            "Free practice email leads",
            request.path,
            active_tab="leads",
            leads=rows,
            page=page,
            pages=pages,
            total=total,
            retention_days=retention_days,
            capture_enabled=get_public_setting(db, "email_capture_enabled"),
        ))
        response.headers["Cache-Control"] = "no-store"
        return response

    @role_required("admin")
    def email_leads_export():
        db = get_db()
        run_free_practice_cleanup(db)
        retention_days = int(get_public_setting(db, "lead_retention_days"))
        cutoff = (
            datetime.now(timezone.utc) - timedelta(days=retention_days)
        ).isoformat()
        rows = db.execute(
            """SELECT id,email,track,consented_at,consent_text
               FROM public_diagnostic_leads WHERE created_at>=?
               ORDER BY created_at DESC,id DESC""",
            (cutoff,),
        ).fetchall()
        output = io.StringIO(newline="")
        columns = ("id", "email", "track", "consented_at", "consent_text")
        output.write(",".join(csv_safe_cell(value) for value in columns) + "\r\n")
        for row in rows:
            output.write(
                ",".join(csv_safe_cell(row[column]) for column in columns) + "\r\n"
            )
        response = make_response(output.getvalue())
        response.headers["Content-Type"] = "text/csv; charset=utf-8"
        response.headers["Content-Disposition"] = (
            "attachment; filename=free-practice-email-leads.csv"
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @role_required("admin")
    def email_lead_delete(lead_id):
        db = get_db()
        cursor = db.execute(
            "DELETE FROM public_diagnostic_leads WHERE id=?",
            (lead_id,),
        )
        if not cursor.rowcount:
            abort(404)
        audit(
            db, "delete_free_practice_email_lead", "public_diagnostic_lead",
            lead_id, {"lead_id": lead_id},
        )
        db.commit()
        flash("Email lead deleted.", "success")
        return redirect(url_for("admin.free_practice_leads"))

    @role_required("admin")
    def cleanup_now():
        deleted = _delete_expired_now(get_db(), audit)
        flash(
            "Cleanup removed {} attempts, {} email leads, and {} statistics rows.".format(
                deleted["attempts"], deleted["leads"], deleted["statistics"]
            ),
            "success",
        )
        return redirect(url_for("admin.free_practice_settings"))

    endpoints = (
        ("/admin/free-practice", "free_practice", index, ["GET"]),
        ("/admin/free-practice/settings", "free_practice_settings", settings, ["GET", "POST"]),
        ("/admin/free-practice/content", "free_practice_content", content, ["GET"]),
        ("/admin/free-practice/exams/<int:exam_id>", "free_practice_exam_questions", exam_questions, ["GET"]),
        ("/admin/free-practice/exams/<int:exam_id>/flags", "free_practice_exam_flags", change_exam_flags, ["POST"]),
        ("/admin/free-practice/questions/<int:question_id>", "free_practice_question_exclusion", change_question_exclusion, ["POST"]),
        ("/admin/free-practice/statistics", "free_practice_statistics", statistics, ["GET"]),
        ("/admin/free-practice/email-leads", "free_practice_leads", email_leads, ["GET"]),
        ("/admin/free-practice/email-leads/export.csv", "free_practice_leads_export", email_leads_export, ["GET"]),
        ("/admin/free-practice/email-leads/<int:lead_id>/delete", "free_practice_lead_delete", email_lead_delete, ["POST"]),
        ("/admin/free-practice/cleanup", "free_practice_cleanup", cleanup_now, ["POST"]),
    )
    for rule, endpoint, view, methods in endpoints:
        blueprint.add_url_rule(rule, endpoint=endpoint, view_func=view, methods=methods)
