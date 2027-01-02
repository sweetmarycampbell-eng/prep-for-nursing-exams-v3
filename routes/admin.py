import csv
import io
import json
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urljoin

import bcrypt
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
    send_from_directory,
    session,
    url_for,
)
from werkzeug.utils import secure_filename

import config
from analytics import (
    get_question_distractors,
    get_question_psychometrics,
    get_revenue_and_funnel,
    get_student_analytics,
)
from db import get_db, utcnow
import question_images
from security import (
    csv_safe_cell,
    is_safe_url,
    role_required,
    sanitize_html,
    validate_and_save_image,
)

admin = Blueprint("admin", __name__)

EXAM_KINDS = {"practice_ladder", "subject_quiz", "full_simulation", "diagnostic", "free_sample"}
QUESTION_TYPES = {"mcq", "sata", "fill_blank", "ordered", "hotspot"}
DIFFICULTIES = {"easy", "medium", "hard"}
QUESTION_STATUSES = {"draft", "published", "flagged", "archived"}
FLAG_STATUSES = {"open", "reviewing", "resolved", "dismissed"}
TRACKS = set(config.TRACK_SUBJECT_PRESETS)
IMPORT_COLUMNS = [
    "track", "subject", "question_type", "stem", "options", "correct_answer",
    "rationale", "subtopic", "difficulty", "accepted_text_answers", "numeric_value",
    "numeric_tolerance", "hotspot_image", "hotspot_meta_json", "passage_key",
    "passage_title", "passage_body", "is_unscored_pretest", "rationale_concept",
    "rationale_steps", "distractor_notes_json", "mnemonic", "qa_status",
]
LEGACY_IMPORT_COLUMNS = [
    "track", "subject", "question_type", "stem", "options", "correct_answer",
    "rationale", "subtopic", "difficulty", "accepted_text_answers", "numeric_value",
    "numeric_tolerance", "hotspot_image", "hotspot_meta_json",
]
# Optional columns that may follow either header above, in any order.
IMAGE_IMPORT_COLUMNS = [
    "image", "image_caption", "image_alt",
    "passage_image", "passage_image_caption", "passage_image_alt",
]


@admin.before_app_request
def enforce_admin_prefix_rbac():
    path = request.path
    if not (path == "/examiner" or path.startswith("/examiner/") or path == "/admin" or path.startswith("/admin/")):
        return None
    user_id = session.get("user_id")
    if not user_id:
        abort(401)
    role = session.get("role")
    content_prefixes = (
        "/admin/exams", "/admin/questions", "/admin/passages",
        "/admin/flags", "/admin/resources", "/admin/analytics",
    )
    content_route = any(path == prefix or path.startswith(prefix + "/") for prefix in content_prefixes)
    allowed = role in {"admin", "examiner"} if content_route or path.startswith("/examiner") else role == "admin"
    if not allowed:
        abort(403)
    return None


def _meta(title, path):
    base = config.SITE_CONFIG["canonical_base_url"].rstrip("/") + "/"
    return {
        "page_title": f"{title} | PrepForNursingExams",
        "meta_description": "Secure content and account management workspace for PrepForNursingExams.",
        "canonical_url": urljoin(base, path.lstrip("/")),
        "og_image_url": urljoin(base, "static/img/og-share.png"),
    }


def _current_user():
    user = get_db().execute("SELECT * FROM users WHERE id=?", (session["user_id"],)).fetchone()
    if not user:
        abort(401)
    return user


def _render_portal(template, title, path, **context):
    return render_template(
        template,
        **_meta(title, path),
        current_user=_current_user(),
        page_heading=title,
        **context,
    )


def _audit(db, action, target_type, target_id, details):
    db.execute(
        """INSERT INTO admin_audit_log
           (actor_user_id,action,target_type,target_id,details,created_at)
           VALUES (?,?,?,?,?,?)""",
        (session.get("user_id"), action, target_type, str(target_id), json.dumps(details, ensure_ascii=False), utcnow()),
    )


def _slugify(value):
    value = unicodedata.normalize("NFKD", value or "").encode("ascii", "ignore").decode("ascii")
    return re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", value.lower())).strip("-")


def _as_int(value, label, minimum=None, maximum=None, optional=False):
    if optional and (value is None or value == ""):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label} must be a whole number.")
    if minimum is not None and number < minimum:
        raise ValueError(f"{label} must be at least {minimum}.")
    if maximum is not None and number > maximum:
        raise ValueError(f"{label} must be no more than {maximum}.")
    return number


def _track_subject_valid(track, subject, allow_all=False):
    if track not in TRACKS:
        return False
    return subject in config.TRACK_SUBJECT_PRESETS[track] or (allow_all and subject in (None, "", "__all__"))


def _dashboard_stats(is_admin):
    db = get_db()
    students = {
        track: db.execute(
            "SELECT COUNT(*) AS count FROM users WHERE role='student' AND primary_track=?",
            (track,),
        ).fetchone()["count"]
        for track in ("teas7", "hesi_a2")
    }
    exam_rows = db.execute(
        "SELECT track, is_published, COUNT(*) AS count FROM exams GROUP BY track, is_published"
    ).fetchall()
    exams = {"published": 0, "draft": 0, "by_track": {"teas7": {}, "hesi_a2": {}}}
    for row in exam_rows:
        status = "published" if row["is_published"] else "draft"
        exams[status] += row["count"]
        exams["by_track"].setdefault(row["track"], {})[status] = row["count"]
    question_rows = db.execute(
        "SELECT track, qa_status, COUNT(*) AS count FROM questions GROUP BY track, qa_status"
    ).fetchall()
    questions = {"teas7": {}, "hesi_a2": {}}
    for row in question_rows:
        questions.setdefault(row["track"], {})[row["qa_status"]] = row["count"]
    flags_open = db.execute(
        "SELECT COUNT(*) AS count FROM question_flags WHERE status IN ('open','reviewing')"
    ).fetchone()["count"]
    stats = {
        "students": students,
        "exams": exams,
        "questions": questions,
        "flags_open": flags_open,
        "pending_reviews": None,
        "new_support": None,
        "payments": [],
    }
    if is_admin:
        stats["pending_reviews"] = db.execute(
            "SELECT COUNT(*) AS count FROM student_reviews WHERE status='pending'"
        ).fetchone()["count"]
        stats["new_support"] = db.execute(
            """SELECT COUNT(*) AS count FROM support_messages
               WHERE status='new' AND honeypot_triggered=0"""
        ).fetchone()["count"]
        stats["payments"] = [
            dict(row)
            for row in db.execute(
                """SELECT currency, COALESCE(SUM(amount_minor),0) AS amount_minor, COUNT(*) AS count
                   FROM payments WHERE status='success' GROUP BY currency ORDER BY currency"""
            ).fetchall()
        ]
    return stats


@admin.get("/admin")
@role_required("admin")
def admin_dashboard():
    return _render_portal(
        "admin/dashboard.html", "Admin overview", "/admin",
        stats=_dashboard_stats(is_admin=True), dashboard_role="admin",
    )


@admin.get("/examiner")
@role_required("admin", "examiner")
def examiner_dashboard():
    return _render_portal(
        "admin/dashboard.html", "Examiner overview", "/examiner",
        stats=_dashboard_stats(is_admin=False), dashboard_role="examiner",
    )


@admin.get("/admin/analytics")
@role_required("admin", "examiner")
def analytics_dashboard():
    filters = {
        "track": request.args.get("track", ""),
        "subject": request.args.get("subject", ""),
        "question_type": request.args.get("question_type", ""),
        "alert": request.args.get("alert", "all"),
    }
    if filters["track"] not in TRACKS:
        filters["track"] = ""
    if filters["subject"] and filters["subject"] not in {
        subject for subjects in config.TRACK_SUBJECT_PRESETS.values() for subject in subjects
    }:
        filters["subject"] = ""
    if filters["question_type"] not in {"mcq", "sata", "fill_blank", "ordered", "hotspot"}:
        filters["question_type"] = ""
    if filters["alert"] not in {"all", "possible_bad_key", "too_easy", "flagged"}:
        filters["alert"] = "all"
    questions = get_question_psychometrics(get_db(), filters)
    subjects = (
        config.TRACK_SUBJECT_PRESETS[filters["track"]]
        if filters["track"] else
        sorted({subject for mapping in config.TRACK_SUBJECT_PRESETS.values() for subject in mapping})
    )
    return _render_portal(
        "admin/analytics.html", "Question analytics", "/admin/analytics",
        filters=filters, subjects=subjects, question_metrics=questions,
    )


@admin.get("/admin/analytics/questions/<int:question_id>/distractors")
@role_required("admin", "examiner")
def question_distractors(question_id):
    question = get_db().execute(
        "SELECT id FROM questions WHERE id=?", (question_id,)
    ).fetchone()
    if not question:
        abort(404)
    return jsonify(get_question_distractors(get_db(), question_id))


@admin.get("/admin/revenue")
@role_required("admin")
def revenue_dashboard():
    report = get_revenue_and_funnel(get_db())
    return _render_portal(
        "admin/revenue.html", "Revenue & conversion funnel", "/admin/revenue",
        report=report,
    )


@admin.get("/admin/revenue/export.csv")
@role_required("admin")
def revenue_export():
    transactions = get_revenue_and_funnel(get_db())["transactions"]
    columns = (
        "id", "reference", "email", "track", "plan_name", "amount_minor",
        "currency", "status", "created_at",
    )
    output = io.StringIO(newline="")
    output.write(",".join(csv_safe_cell(column) for column in columns) + "\r\n")
    for row in transactions:
        output.write(
            ",".join(csv_safe_cell(row.get(column, "")) for column in columns) + "\r\n"
        )
    response = make_response(output.getvalue())
    response.headers["Content-Type"] = "text/csv; charset=utf-8"
    response.headers["Content-Disposition"] = "attachment; filename=revenue-transactions.csv"
    return response


@admin.get("/admin/exams")
@role_required("admin", "examiner")
def exams_list():
    db = get_db()
    filters = {
        "track": request.args.get("track", ""),
        "subject": request.args.get("subject", ""),
        "exam_kind": request.args.get("exam_kind", ""),
        "is_published": request.args.get("is_published", ""),
    }
    clauses, params = [], []
    if filters["track"] in TRACKS:
        clauses.append("e.track=?")
        params.append(filters["track"])
    else:
        filters["track"] = ""
    if filters["subject"]:
        clauses.append("e.subject=?")
        params.append(filters["subject"])
    if filters["exam_kind"] in EXAM_KINDS:
        clauses.append("e.exam_kind=?")
        params.append(filters["exam_kind"])
    else:
        filters["exam_kind"] = ""
    if filters["is_published"] in {"0", "1"}:
        clauses.append("e.is_published=?")
        params.append(int(filters["is_published"]))
    else:
        filters["is_published"] = ""
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    rows = db.execute(
        f"""SELECT e.*,
                   (SELECT COUNT(*) FROM exam_questions eq WHERE eq.exam_id=e.id) AS question_count,
                   (SELECT COUNT(*) FROM exam_attempts ea WHERE ea.exam_id=e.id) AS attempt_count
            FROM exams e{where} ORDER BY e.track,e.subject,e.exam_kind,e.ladder_order,e.title""",
        params,
    ).fetchall()
    return _render_portal(
        "admin/exams.html", "Exams & blueprints", "/admin/exams",
        exams=rows, filters=filters, tracks=TRACKS,
        subjects_by_track=config.TRACK_SUBJECT_PRESETS, exam_kinds=sorted(EXAM_KINDS),
    )


@admin.get("/admin/exams/next-ladder")
@role_required("admin", "examiner")
def next_ladder():
    track = request.args.get("track", "")
    subject = request.args.get("subject", "")
    exam_kind = request.args.get("exam_kind", "practice_ladder")
    if track not in TRACKS or exam_kind not in EXAM_KINDS:
        abort(400)
    if subject not in config.TRACK_SUBJECT_PRESETS[track] and subject not in {"", "__all__"}:
        abort(400)
    if subject in {"", "__all__"} and exam_kind not in {"full_simulation", "diagnostic"}:
        abort(400)
    ladder_order = 1
    if subject not in {"", "__all__"}:
        row = get_db().execute(
            """SELECT COALESCE(MAX(ladder_order),0)+1 AS next_order FROM exams
               WHERE track=? AND subject=? AND exam_kind=?""",
            (track, subject, exam_kind),
        ).fetchone()
        ladder_order = row["next_order"]
    else:
        ladder_order = get_db().execute(
            "SELECT COALESCE(MAX(ladder_order),0)+1 AS next_order FROM exams WHERE track=? AND subject IS NULL AND exam_kind=?",
            (track, exam_kind),
        ).fetchone()["next_order"]
    track_label = "ATI TEAS 7" if track == "teas7" else "HESI A2"
    subject_label = subject if subject not in {"", "__all__"} else "Full"
    if exam_kind == "practice_ladder":
        title = f"{subject_label} Practice Test {ladder_order}"
    elif subject_label == "Full":
        title = f"{track_label} {exam_kind.replace('_', ' ').title()}"
    else:
        title = f"{subject_label} {exam_kind.replace('_', ' ').title()}"
    if subject in config.TRACK_SUBJECT_PRESETS[track]:
        duration = config.TRACK_SUBJECT_PRESETS[track][subject][1]
    else:
        duration = sum(minutes for _, minutes in config.TRACK_SUBJECT_PRESETS[track].values())
    return jsonify(
        next_ladder_order=ladder_order,
        suggested_title=title,
        suggested_slug=_slugify(f"{track}-{title}"),
        suggested_duration=duration,
    )


def _exam_form_values(row=None):
    if row:
        return dict(row)
    return {
        "track": request.values.get("track", "teas7"),
        "subject": request.values.get("subject", ""),
        "title": "",
        "slug": "",
        "description": "",
        "exam_kind": "practice_ladder",
        "ladder_order": "",
        "duration_minutes": "",
        "pass_score_pct": 75.0,
        "negative_marking_ratio": 0.0,
        "allow_section_backtrack": 1,
        "fullscreen_proctoring": 0,
        "is_free": 0,
        "is_published": 0,
    }


def _render_exam_form(values, error=None, exam_id=None):
    return _render_portal(
        "admin/exam_form.html",
        "Edit exam" if exam_id else "Create exam",
        f"/admin/exams/{exam_id}/edit" if exam_id else "/admin/exams/new",
        values=values,
        exam_id=exam_id,
        error=error,
        subjects_by_track=config.TRACK_SUBJECT_PRESETS,
        exam_kinds=sorted(EXAM_KINDS),
    )


def _save_exam(exam_id=None):
    values = _exam_form_values()
    values.update(request.form)
    track = request.form.get("track", "")
    subject = request.form.get("subject", "")
    kind = request.form.get("exam_kind", "")
    if track not in TRACKS or kind not in EXAM_KINDS:
        raise ValueError("Choose a valid exam track and type.")
    if subject == "__all__":
        if kind not in {"full_simulation", "diagnostic"}:
            raise ValueError("All Subjects is only available for simulations and diagnostics.")
        subject = None
    elif subject not in config.TRACK_SUBJECT_PRESETS[track]:
        raise ValueError("Choose a subject from the selected track.")
    title = request.form.get("title", "").strip()
    if not title or len(title) > 180:
        raise ValueError("Enter an exam title of 1–180 characters.")
    slug = _slugify(request.form.get("slug", "") or title)
    if not slug:
        raise ValueError("The exam slug must contain letters or numbers.")
    if get_db().execute(
        "SELECT id FROM exams WHERE slug=? AND id != COALESCE(?, -1)",
        (slug, exam_id),
    ).fetchone():
        raise ValueError("That exam slug is already in use.")
    duration = _as_int(request.form.get("duration_minutes"), "Duration", 1, 600, optional=True)
    ladder_order = _as_int(request.form.get("ladder_order"), "Ladder order", 1, 999, optional=True)
    try:
        pass_score = float(request.form.get("pass_score_pct", "75"))
        negative_ratio = float(request.form.get("negative_marking_ratio", "0"))
    except ValueError:
        raise ValueError("Pass score and negative marking must be numeric.")
    if not 0 <= pass_score <= 100 or not 0 <= negative_ratio <= 1:
        raise ValueError("Pass score must be 0–100 and negative marking must be 0–1.")
    return {
        "track": track,
        "subject": subject,
        "title": title,
        "slug": slug,
        "description": sanitize_html(request.form.get("description", "")),
        "exam_kind": kind,
        "ladder_order": ladder_order,
        "duration_minutes": duration,
        "pass_score_pct": pass_score,
        "negative_marking_ratio": negative_ratio,
        "allow_section_backtrack": int(request.form.get("allow_section_backtrack") == "1"),
        "fullscreen_proctoring": int(request.form.get("fullscreen_proctoring") == "1"),
        "is_free": int(request.form.get("is_free") == "1"),
        "is_published": int(request.form.get("is_published") == "1"),
    }


@admin.route("/admin/exams/new", methods=["GET", "POST"])
@role_required("admin", "examiner")
def exam_new():
    values = _exam_form_values()
    error = None
    if request.method == "POST":
        try:
            saved = _save_exam()
            now = utcnow()
            db = get_db()
            cursor = db.execute(
                """INSERT INTO exams
                   (track,subject,title,slug,description,exam_kind,ladder_order,
                    duration_minutes,pass_score_pct,negative_marking_ratio,
                    allow_section_backtrack,fullscreen_proctoring,is_free,is_published,
                    created_by,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    saved["track"], saved["subject"], saved["title"], saved["slug"],
                    saved["description"], saved["exam_kind"], saved["ladder_order"],
                    saved["duration_minutes"], saved["pass_score_pct"],
                    saved["negative_marking_ratio"], saved["allow_section_backtrack"],
                    saved["fullscreen_proctoring"], saved["is_free"], saved["is_published"],
                    session["user_id"], now, now,
                ),
            )
            db.commit()
            flash("Exam created. Add sections and questions to complete its blueprint.", "success")
            return redirect(url_for("admin.exam_detail", exam_id=cursor.lastrowid))
        except ValueError as exc:
            error = str(exc)
        except sqlite3.IntegrityError:
            get_db().rollback()
            error = "An exam with that slug already exists."
        values.update(request.form)
    return _render_exam_form(values, error)


@admin.route("/admin/exams/<int:exam_id>/edit", methods=["GET", "POST"])
@role_required("admin", "examiner")
def exam_edit(exam_id):
    db = get_db()
    row = db.execute("SELECT * FROM exams WHERE id=?", (exam_id,)).fetchone()
    if not row:
        abort(404)
    values = _exam_form_values(row)
    error = None
    if request.method == "POST":
        try:
            saved = _save_exam(exam_id)
            db.execute(
                """UPDATE exams SET track=?,subject=?,title=?,slug=?,description=?,exam_kind=?,
                   ladder_order=?,duration_minutes=?,pass_score_pct=?,negative_marking_ratio=?,
                   allow_section_backtrack=?,fullscreen_proctoring=?,is_free=?,is_published=?,
                   updated_at=? WHERE id=?""",
                (
                    saved["track"], saved["subject"], saved["title"], saved["slug"],
                    saved["description"], saved["exam_kind"], saved["ladder_order"],
                    saved["duration_minutes"], saved["pass_score_pct"],
                    saved["negative_marking_ratio"], saved["allow_section_backtrack"],
                    saved["fullscreen_proctoring"], saved["is_free"], saved["is_published"],
                    utcnow(), exam_id,
                ),
            )
            db.commit()
            flash("Exam details saved.", "success")
            return redirect(url_for("admin.exam_detail", exam_id=exam_id))
        except ValueError as exc:
            error = str(exc)
        except sqlite3.IntegrityError:
            db.rollback()
            error = "An exam with that slug already exists."
        values.update(request.form)
    return _render_exam_form(values, error, exam_id)


def _exam_row(exam_id):
    row = get_db().execute("SELECT * FROM exams WHERE id=?", (exam_id,)).fetchone()
    if not row:
        abort(404)
    return row


def _section_for_exam(db, exam_id, section_id):
    if not section_id:
        return None
    try:
        section_id = int(section_id)
    except (TypeError, ValueError):
        return None
    return db.execute(
        "SELECT * FROM exam_sections WHERE id=? AND exam_id=?",
        (section_id, exam_id),
    ).fetchone()


def _section_blueprint(exam):
    if exam["track"] == "teas7":
        return [
            (subject, duration, 0)
            for subject, (_, duration) in config.TRACK_SUBJECT_PRESETS["teas7"].items()
        ]
    return [
        (subject, duration, 0)
        for subject, (_, duration) in config.TRACK_SUBJECT_PRESETS["hesi_a2"].items()
    ]


def _set_exam_blueprint(db, exam, preset, subject=None):
    if preset == "single":
        if subject not in config.TRACK_SUBJECT_PRESETS[exam["track"]]:
            raise ValueError("Choose a subject from this exam's track.")
        duration = config.TRACK_SUBJECT_PRESETS[exam["track"]][subject][1]
        rows = [(subject, duration, 0)]
    elif preset == "teas7":
        if exam["track"] != "teas7":
            raise ValueError("The TEAS 7 blueprint requires a TEAS 7 exam.")
        rows = _section_blueprint(exam)
    elif preset == "hesi_a2":
        if exam["track"] != "hesi_a2":
            raise ValueError("The HESI A2 blueprint requires a HESI A2 exam.")
        rows = _section_blueprint(exam)
    else:
        raise ValueError("Choose a supported blueprint preset.")
    db.execute("UPDATE exam_questions SET section_id=NULL WHERE exam_id=?", (exam["id"],))
    db.execute("DELETE FROM exam_sections WHERE exam_id=?", (exam["id"],))
    for order, (section_subject, duration, unscored) in enumerate(rows, start=1):
        db.execute(
            """INSERT INTO exam_sections
               (exam_id,title,subject,section_order,duration_minutes,unscored_count,instructions)
               VALUES (?,?,?,?,?,?,?)""",
            (
                exam["id"], section_subject, section_subject, order,
                duration, unscored, None,
            ),
        )


def _attach_question(db, exam, question_id, section_id=None):
    question = db.execute(
        "SELECT id,track,subject FROM questions WHERE id=?", (question_id,)
    ).fetchone()
    if not question or question["track"] != exam["track"]:
        raise ValueError("Choose a question from the exam's track.")
    if exam["subject"] and question["subject"] != exam["subject"]:
        raise ValueError("Choose a question from the exam's subject.")
    section = _section_for_exam(db, exam["id"], section_id)
    if section_id and not section:
        raise ValueError("Choose a section from this exam.")
    if section and section["subject"] and section["subject"] != question["subject"]:
        raise ValueError("The question subject does not match that section.")
    if not section and exam["subject"] is None:
        raise ValueError("Choose the matching subject section for this question.")
    order = db.execute(
        """SELECT COALESCE(MAX(question_order),0)+1 AS next_order
           FROM exam_questions WHERE exam_id=? AND section_id IS ?""",
        (exam["id"], section["id"] if section else None),
    ).fetchone()["next_order"]
    db.execute(
        """INSERT INTO exam_questions(exam_id,section_id,question_id,question_order)
           VALUES (?,?,?,?)""",
        (exam["id"], section["id"] if section else None, question_id, order),
    )


def _assign_unassigned(db, exam):
    sections = db.execute(
        "SELECT * FROM exam_sections WHERE exam_id=? ORDER BY section_order", (exam["id"],)
    ).fetchall()
    questions = db.execute(
        "SELECT id,subject FROM questions WHERE track=? ORDER BY id ASC",
        (exam["track"],),
    ).fetchall()
    next_order = {}
    for section in sections:
        next_order[section["id"]] = db.execute(
            "SELECT COALESCE(MAX(question_order),0)+1 FROM exam_questions WHERE exam_id=? AND section_id=?",
            (exam["id"], section["id"]),
        ).fetchone()[0]
    if not sections and exam["subject"]:
        next_order[None] = db.execute(
            "SELECT COALESCE(MAX(question_order),0)+1 FROM exam_questions WHERE exam_id=? AND section_id IS NULL",
            (exam["id"],),
        ).fetchone()[0]
    assigned = 0
    for question in questions:
        if exam["subject"] and question["subject"] != exam["subject"]:
            continue
        if db.execute(
            "SELECT 1 FROM exam_questions WHERE question_id=? LIMIT 1", (question["id"],)
        ).fetchone():
            continue
        matching = next(
            (section for section in sections if section["subject"] == question["subject"]),
            None,
        )
        section_id = matching["id"] if matching else None
        if sections and not matching:
            continue
        if not sections and not exam["subject"]:
            continue
        order = next_order[section_id]
        cursor = db.execute(
            """INSERT OR IGNORE INTO exam_questions
               (exam_id,section_id,question_id,question_order) VALUES (?,?,?,?)""",
            (exam["id"], section_id, question["id"], order),
        )
        if cursor.rowcount:
            assigned += 1
            next_order[section_id] += 1
    return assigned


def _clone_exam(db, exam):
    slug_base = _slugify(f"{exam['slug']}-copy")
    slug = slug_base
    suffix = 2
    while db.execute("SELECT 1 FROM exams WHERE slug=?", (slug,)).fetchone():
        slug = f"{slug_base}-{suffix}"
        suffix += 1
    now = utcnow()
    cursor = db.execute(
        """INSERT INTO exams
           (track,subject,title,slug,description,exam_kind,ladder_order,duration_minutes,
            pass_score_pct,negative_marking_ratio,allow_section_backtrack,
            fullscreen_proctoring,is_free,is_published,created_by,created_at,updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,0,?,?,?)""",
        (
            exam["track"], exam["subject"], f"{exam['title']} (Copy)", slug,
            exam["description"], exam["exam_kind"], exam["ladder_order"],
            exam["duration_minutes"], exam["pass_score_pct"], exam["negative_marking_ratio"],
            exam["allow_section_backtrack"], exam["fullscreen_proctoring"], exam["is_free"],
            session["user_id"], now, now,
        ),
    )
    new_exam_id = cursor.lastrowid
    section_map = {}
    for section in db.execute(
        "SELECT * FROM exam_sections WHERE exam_id=? ORDER BY section_order", (exam["id"],)
    ).fetchall():
        section_cursor = db.execute(
            """INSERT INTO exam_sections
               (exam_id,title,subject,section_order,duration_minutes,unscored_count,instructions)
               VALUES (?,?,?,?,?,?,?)""",
            (
                new_exam_id, section["title"], section["subject"], section["section_order"],
                section["duration_minutes"], section["unscored_count"], section["instructions"],
            ),
        )
        section_map[section["id"]] = section_cursor.lastrowid
    for attached in db.execute(
        "SELECT * FROM exam_questions WHERE exam_id=? ORDER BY section_id,question_order",
        (exam["id"],),
    ).fetchall():
        db.execute(
            """INSERT INTO exam_questions
               (exam_id,section_id,question_id,question_order,points)
               VALUES (?,?,?,?,?)""",
            (
                new_exam_id, section_map.get(attached["section_id"]),
                attached["question_id"], attached["question_order"], attached["points"],
            ),
        )
    return new_exam_id


@admin.route("/admin/exams/<int:exam_id>", methods=["GET", "POST"])
@role_required("admin", "examiner")
def exam_detail(exam_id):
    db = get_db()
    exam = _exam_row(exam_id)
    if request.method == "POST":
        action = request.form.get("action", "")
        try:
            if action == "add_section":
                subject = request.form.get("subject", "")
                if subject not in config.TRACK_SUBJECT_PRESETS[exam["track"]]:
                    raise ValueError("Choose a subject from this exam's track.")
                order = db.execute(
                    "SELECT COALESCE(MAX(section_order),0)+1 FROM exam_sections WHERE exam_id=?",
                    (exam_id,),
                ).fetchone()[0]
                duration = _as_int(request.form.get("duration_minutes"), "Duration", 1, 600, optional=True)
                unscored = _as_int(request.form.get("unscored_count", 0), "Unscored count", 0, 500)
                db.execute(
                    """INSERT INTO exam_sections
                       (exam_id,title,subject,section_order,duration_minutes,unscored_count,instructions)
                       VALUES (?,?,?,?,?,?,?)""",
                    (
                        exam_id, request.form.get("title", "").strip() or subject, subject,
                        order, duration, unscored, sanitize_html(request.form.get("instructions", "")),
                    ),
                )
                db.commit()
                flash("Section added.", "success")
            elif action == "save_section":
                section_id = _as_int(request.form.get("section_id"), "Section", 1)
                section = _section_for_exam(db, exam_id, section_id)
                if not section:
                    raise ValueError("That section does not belong to this exam.")
                subject = request.form.get("subject", "")
                if subject not in config.TRACK_SUBJECT_PRESETS[exam["track"]]:
                    raise ValueError("Choose a subject from this exam's track.")
                duration = _as_int(request.form.get("duration_minutes"), "Duration", 1, 600, optional=True)
                unscored = _as_int(request.form.get("unscored_count", 0), "Unscored count", 0, 500)
                db.execute(
                    """UPDATE exam_sections SET title=?,subject=?,duration_minutes=?,
                       unscored_count=?,instructions=? WHERE id=? AND exam_id=?""",
                    (
                        request.form.get("title", "").strip() or subject, subject, duration,
                        unscored, sanitize_html(request.form.get("instructions", "")),
                        section_id, exam_id,
                    ),
                )
                db.commit()
                flash("Section updated.", "success")
            elif action == "delete_section":
                section_id = _as_int(request.form.get("section_id"), "Section", 1)
                if not _section_for_exam(db, exam_id, section_id):
                    raise ValueError("That section does not belong to this exam.")
                db.execute(
                    "UPDATE exam_questions SET section_id=NULL WHERE exam_id=? AND section_id=?",
                    (exam_id, section_id),
                )
                db.execute("DELETE FROM exam_sections WHERE id=? AND exam_id=?", (section_id, exam_id))
                _renumber_sections(db, exam_id)
                db.commit()
                flash("Section deleted. Its attached questions remain in the exam.", "success")
            elif action == "move_section":
                _move_section(db, exam_id, _as_int(request.form.get("section_id"), "Section", 1), request.form.get("direction"))
                db.commit()
            elif action == "load_blueprint":
                _set_exam_blueprint(db, exam, request.form.get("preset"), request.form.get("subject"))
                db.commit()
                flash("Blueprint loaded. Existing section assignments were cleared.", "success")
            elif action == "attach_question":
                _attach_question(
                    db, exam, _as_int(request.form.get("question_id"), "Question", 1),
                    request.form.get("section_id"),
                )
                db.commit()
                flash("Question attached to this exam.", "success")
            elif action == "remove_question":
                db.execute(
                    "DELETE FROM exam_questions WHERE id=? AND exam_id=?",
                    (_as_int(request.form.get("exam_question_id"), "Exam question", 1), exam_id),
                )
                db.commit()
                flash("Question removed from this exam.", "success")
            elif action == "move_question":
                _move_exam_question(
                    db, exam_id, _as_int(request.form.get("exam_question_id"), "Exam question", 1),
                    request.form.get("direction"),
                )
                db.commit()
            elif action == "publish_all":
                db.execute(
                    """UPDATE questions SET qa_status='published',updated_at=?
                       WHERE id IN (SELECT question_id FROM exam_questions WHERE exam_id=?)""",
                    (utcnow(), exam_id),
                )
                db.execute("UPDATE exams SET is_published=1,updated_at=? WHERE id=?", (utcnow(), exam_id))
                db.commit()
                flash("The exam and all attached questions are published.", "success")
            elif action == "assign_unassigned":
                assigned = _assign_unassigned(db, exam)
                db.commit()
                flash(f"Assigned {assigned} unassigned question(s).", "success")
            elif action == "clone":
                cloned_id = _clone_exam(db, exam)
                db.commit()
                flash("Unpublished exam clone created.", "success")
                return redirect(url_for("admin.exam_detail", exam_id=cloned_id))
            elif action == "delete_exam":
                attempts = db.execute(
                    "SELECT COUNT(*) FROM exam_attempts WHERE exam_id=?", (exam_id,)
                ).fetchone()[0]
                if attempts:
                    flash(f"This exam has {attempts} recorded attempt(s) and cannot be deleted.", "error")
                else:
                    db.execute("DELETE FROM exams WHERE id=?", (exam_id,))
                    db.commit()
                    flash("Exam deleted.", "success")
                    return redirect(url_for("admin.exams_list"))
            else:
                abort(400)
        except ValueError as exc:
            db.rollback()
            flash(str(exc), "error")
        except sqlite3.IntegrityError:
            db.rollback()
            flash("That exam change conflicts with existing data.", "error")
        return redirect(url_for("admin.exam_detail", exam_id=exam_id))

    sections = db.execute(
        """SELECT s.*,
                  (SELECT COUNT(*) FROM exam_questions eq WHERE eq.section_id=s.id) AS question_count
           FROM exam_sections s WHERE s.exam_id=? ORDER BY s.section_order""",
        (exam_id,),
    ).fetchall()
    attached = db.execute(
        """SELECT eq.id AS exam_question_id,eq.question_order,eq.section_id,q.id,q.track,q.subject,
                  q.question_type,q.stem_html,q.difficulty,q.qa_status,s.title AS section_title
           FROM exam_questions eq JOIN questions q ON q.id=eq.question_id
           LEFT JOIN exam_sections s ON s.id=eq.section_id
           WHERE eq.exam_id=? ORDER BY COALESCE(s.section_order,0),eq.question_order""",
        (exam_id,),
    ).fetchall()
    term = request.args.get("q", "").strip()[:100]
    bank = db.execute(
        """SELECT id,subject,question_type,stem_html,difficulty,qa_status FROM questions
           WHERE track=? AND (?='' OR subject=?)
             AND (?='' OR stem_html LIKE '%'||?||'%' OR subtopic LIKE '%'||?||'%')
           ORDER BY id DESC LIMIT 50""",
        (exam["track"], exam["subject"] or "", exam["subject"] or "", term, term, term),
    ).fetchall()
    attempts = db.execute("SELECT COUNT(*) FROM exam_attempts WHERE exam_id=?", (exam_id,)).fetchone()[0]
    return _render_portal(
        "admin/exam_detail.html", exam["title"], f"/admin/exams/{exam_id}",
        exam=exam, sections=sections, attached=attached, bank=bank,
        search_term=term, attempt_count=attempts,
        subjects=config.TRACK_SUBJECT_PRESETS[exam["track"]],
        exam_question_ids={row["id"] for row in attached},
    )


def _renumber_sections(db, exam_id):
    rows = db.execute(
        "SELECT id FROM exam_sections WHERE exam_id=? ORDER BY section_order,id", (exam_id,)
    ).fetchall()
    for index, row in enumerate(rows, start=1):
        db.execute("UPDATE exam_sections SET section_order=? WHERE id=?", (index, row["id"]))


def _move_section(db, exam_id, section_id, direction):
    if direction not in {"up", "down"}:
        raise ValueError("Choose a valid section order direction.")
    rows = list(db.execute(
        "SELECT id FROM exam_sections WHERE exam_id=? ORDER BY section_order,id", (exam_id,)
    ).fetchall())
    ids = [row["id"] for row in rows]
    if section_id not in ids:
        raise ValueError("That section does not belong to this exam.")
    current = ids.index(section_id)
    target = current - 1 if direction == "up" else current + 1
    if 0 <= target < len(ids):
        ids[current], ids[target] = ids[target], ids[current]
        for index, item_id in enumerate(ids, start=1):
            db.execute("UPDATE exam_sections SET section_order=? WHERE id=?", (index, item_id))


def _move_exam_question(db, exam_id, mapping_id, direction):
    if direction not in {"up", "down"}:
        raise ValueError("Choose a valid question order direction.")
    row = db.execute(
        "SELECT * FROM exam_questions WHERE id=? AND exam_id=?", (mapping_id, exam_id)
    ).fetchone()
    if not row:
        raise ValueError("That question is not attached to this exam.")
    rows = list(db.execute(
        """SELECT id,question_order FROM exam_questions
           WHERE exam_id=? AND section_id IS ? ORDER BY question_order,id""",
        (exam_id, row["section_id"]),
    ).fetchall())
    ids = [item["id"] for item in rows]
    index = ids.index(mapping_id)
    target = index - 1 if direction == "up" else index + 1
    if 0 <= target < len(ids):
        ids[index], ids[target] = ids[target], ids[index]
        for order, item_id in enumerate(ids, start=1):
            db.execute("UPDATE exam_questions SET question_order=? WHERE id=?", (order, item_id))


def _question_query(filters, paginate=True):
    clauses, params = [], []
    field_map = {
        "track": ("track", TRACKS),
        "subject": ("subject", None),
        "subtopic": ("subtopic", None),
        "question_type": ("question_type", QUESTION_TYPES),
        "difficulty": ("difficulty", DIFFICULTIES),
        "qa_status": ("qa_status", QUESTION_STATUSES),
    }
    clean = dict(filters)
    for key, (column, accepted) in field_map.items():
        value = clean.get(key, "")
        if value and (accepted is None or value in accepted):
            clauses.append(f"q.{column}=?")
            params.append(value)
        elif accepted is not None:
            clean[key] = ""
    keyword = (clean.get("q", "") or "").strip()[:100]
    if keyword:
        clauses.append("(q.stem_html LIKE ? OR q.subtopic LIKE ? OR q.rationale_steps LIKE ?)")
        params.extend([f"%{keyword}%"] * 3)
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    db = get_db()
    total = db.execute(f"SELECT COUNT(*) FROM questions q{where}", params).fetchone()[0]
    page = 1
    limit = 25
    if paginate:
        try:
            page = max(1, int(clean.get("page", 1)))
        except (TypeError, ValueError):
            page = 1
    sql = f"""SELECT q.*,
                     (SELECT COUNT(*) FROM exam_questions eq WHERE eq.question_id=q.id) AS exam_link_count,
                     (SELECT COUNT(*) FROM student_answers sa WHERE sa.question_id=q.id) AS answer_count
              FROM questions q{where} ORDER BY q.updated_at DESC,q.id DESC"""
    if paginate:
        sql += " LIMIT ? OFFSET ?"
        rows = db.execute(sql, [*params, limit, (page - 1) * limit]).fetchall()
    else:
        rows = db.execute(sql, params).fetchall()
    clean["page"] = page
    return rows, total, page, limit, clean, where, params


@admin.get("/admin/questions")
@role_required("admin", "examiner")
def questions_list():
    filters = {key: request.args.get(key, "") for key in (
        "track", "subject", "subtopic", "question_type", "difficulty", "qa_status", "q", "page"
    )}
    rows, total, page, limit, filters, _, _ = _question_query(filters)
    if request.accept_mimetypes.best == "application/json":
        return jsonify(
            questions=[dict(row) for row in rows],
            total=total,
            page=page,
            pages=(total + limit - 1) // limit,
        )
    exams = get_db().execute("SELECT id,title,track,subject FROM exams ORDER BY title").fetchall()
    return _render_portal(
        "admin/questions.html", "Central question bank", "/admin/questions",
        questions=rows, total=total, page=page, page_size=limit,
        filters=filters, tracks=TRACKS, subjects_by_track=config.TRACK_SUBJECT_PRESETS,
        question_types=sorted(QUESTION_TYPES), difficulties=sorted(DIFFICULTIES),
        statuses=sorted(QUESTION_STATUSES), exams=exams,
    )


@admin.post("/admin/questions/<int:question_id>/status")
@role_required("admin", "examiner")
def question_status(question_id):
    status = request.form.get("qa_status", "")
    if status not in QUESTION_STATUSES:
        abort(400)
    db = get_db()
    if not db.execute("SELECT id FROM questions WHERE id=?", (question_id,)).fetchone():
        abort(404)
    db.execute(
        "UPDATE questions SET qa_status=?,updated_at=? WHERE id=?",
        (status, utcnow(), question_id),
    )
    _audit(db, "question_status_change", "question", question_id, {"qa_status": status})
    db.commit()
    flash(f"Question status set to {status}.", "success")
    return redirect(request.referrer if is_safe_url(request.referrer) else url_for("admin.questions_list"))


def _question_link_counts(db, question_id):
    return {
        "exams": db.execute(
            "SELECT COUNT(*) FROM exam_questions WHERE question_id=?", (question_id,)
        ).fetchone()[0],
        "answers": db.execute(
            "SELECT COUNT(*) FROM student_answers WHERE question_id=?", (question_id,)
        ).fetchone()[0],
        "flags": db.execute(
            "SELECT COUNT(*) FROM question_flags WHERE question_id=?", (question_id,)
        ).fetchone()[0],
    }


@admin.post("/admin/questions/bulk")
@role_required("admin", "examiner")
def questions_bulk():
    db = get_db()
    selected = []
    for value in request.form.getlist("question_ids"):
        try:
            selected.append(int(value))
        except ValueError:
            continue
    selected = list(dict.fromkeys(selected))
    if not selected:
        flash("Select at least one question.", "error")
        return redirect(url_for("admin.questions_list"))
    action = request.form.get("action", "")
    placeholders = ",".join("?" for _ in selected)
    try:
        if action in {"publish", "draft"}:
            status = "published" if action == "publish" else "draft"
            db.execute(
                f"UPDATE questions SET qa_status=?,updated_at=? WHERE id IN ({placeholders})",
                [status, utcnow(), *selected],
            )
            for question_id in selected:
                _audit(db, "question_status_change", "question", question_id, {"qa_status": status})
            flash(f"Updated {len(selected)} question status(es).", "success")
        elif action == "edit":
            difficulty = request.form.get("difficulty", "")
            subtopic = request.form.get("subtopic", "").strip()[:120]
            status = request.form.get("qa_status", "")
            if difficulty not in DIFFICULTIES or status not in QUESTION_STATUSES:
                raise ValueError("Choose a valid difficulty and QA status.")
            db.execute(
                f"""UPDATE questions SET difficulty=?,subtopic=?,qa_status=?,updated_at=?
                    WHERE id IN ({placeholders})""",
                [difficulty, subtopic or None, status, utcnow(), *selected],
            )
            flash(f"Updated {len(selected)} question(s).", "success")
        elif action == "attach":
            exam = db.execute("SELECT * FROM exams WHERE id=?", (request.form.get("exam_id"),)).fetchone()
            if not exam:
                raise ValueError("Choose a valid target exam.")
            for question_id in selected:
                _attach_question(db, exam, question_id, request.form.get("section_id"))
            flash(f"Attached {len(selected)} question(s).", "success")
        elif action == "delete":
            blocked = []
            deleted = 0
            for question_id in selected:
                counts = _question_link_counts(db, question_id)
                if any(counts.values()):
                    blocked.append(question_id)
                else:
                    db.execute("DELETE FROM questions WHERE id=?", (question_id,))
                    deleted += 1
            flash(
                f"Deleted {deleted}; kept {len(blocked)} linked question(s) for exam, attempt, or flag history."
                if blocked else f"Deleted {deleted} question(s).",
                "warning" if blocked else "success",
            )
        else:
            abort(400)
        db.commit()
    except ValueError as exc:
        db.rollback()
        flash(str(exc), "error")
    except sqlite3.IntegrityError:
        db.rollback()
        flash("Some selected questions could not be changed because of linked records.", "error")
    return redirect(url_for("admin.questions_list"))


def _valid_rect(x, y, width, height):
    try:
        rect = tuple(float(value) for value in (x, y, width, height))
    except (TypeError, ValueError):
        return None
    x, y, width, height = rect
    if any(value < 0 or value > 100 for value in rect):
        return None
    if width <= 0 or height <= 0 or x + width > 100.0001 or y + height > 100.0001:
        return None
    return {"x": round(x, 4), "y": round(y, 4), "width": round(width, 4), "height": round(height, 4)}


def _question_form_payload(existing=None):
    db = get_db()
    values = {
        "track": request.form.get("track", existing["track"] if existing else "teas7"),
        "subject": request.form.get("subject", existing["subject"] if existing else ""),
        "subtopic": request.form.get("subtopic", existing["subtopic"] or "" if existing else ""),
        "question_type": request.form.get("question_type", existing["question_type"] if existing else "mcq"),
        "stem": request.form.get("stem", existing["stem_html"] if existing else ""),
        "difficulty": request.form.get("difficulty", existing["difficulty"] if existing else "medium"),
        "rationale_concept": request.form.get("rationale_concept", existing["rationale_concept"] or "" if existing else ""),
        "rationale_steps": request.form.get("rationale_steps", existing["rationale_steps"] or "" if existing else ""),
        "mnemonic": request.form.get("mnemonic", existing["mnemonic"] or "" if existing else ""),
        "accepted_text_answers": request.form.get("accepted_text_answers", ""),
        "numeric_value": request.form.get("numeric_value", ""),
        "numeric_tolerance": request.form.get("numeric_tolerance", ""),
        "x": request.form.get("hotspot_x", ""),
        "y": request.form.get("hotspot_y", ""),
        "width": request.form.get("hotspot_width", ""),
        "height": request.form.get("hotspot_height", ""),
        "passage_id": request.form.get("passage_id", existing["passage_id"] if existing and existing["passage_id"] else ""),
        "qa_status": request.form.get("qa_status", existing["qa_status"] if existing else "draft"),
        "is_unscored_pretest": request.form.get("is_unscored_pretest", "1" if existing and existing["is_unscored_pretest"] else ""),
        "image_alt": request.form.get("image_alt", (existing["image_alt"] or "") if existing else ""),
        "image_caption": request.form.get("image_caption", (existing["image_caption"] or "") if existing else ""),
    }
    if not request.form and existing:
        try:
            metadata = json.loads(existing["hotspot_meta_json"] or "{}")
            values.update({key: str(metadata.get(key, "")) for key in ("x", "y", "width", "height")})
            accepted = json.loads(existing["accepted_text_answers_json"] or "[]")
            if isinstance(accepted, dict):
                values["accepted_text_answers"] = "\n".join(accepted.get("answers", []))
                values["numeric_value"] = accepted.get("numeric_value", "")
                values["numeric_tolerance"] = accepted.get("numeric_tolerance", "")
            else:
                values["accepted_text_answers"] = "\n".join(accepted)
        except (TypeError, ValueError, json.JSONDecodeError):
            pass
    options = []
    if existing:
        options = [
            dict(option) for option in db.execute(
                "SELECT * FROM options WHERE question_id=? ORDER BY sort_order,id",
                (existing["id"],),
            ).fetchall()
        ]
    if request.form:
        keys = request.form.getlist("option_key")
        texts = request.form.getlist("option_text")
        rationales = request.form.getlist("option_rationale")
        orders = request.form.getlist("correct_order")
        correct = set(request.form.getlist("correct_options"))
        options = [
            {
                "option_key": keys[index] if index < len(keys) else chr(65 + index),
                "text_html": texts[index] if index < len(texts) else "",
                "distractor_rationale": rationales[index] if index < len(rationales) else "",
                "correct_order": orders[index] if index < len(orders) else "",
                "is_correct": int((keys[index] if index < len(keys) else chr(65 + index)) in correct),
            }
            for index in range(max(len(keys), len(texts)))
        ]
    correct_answer = []
    if existing and not request.form:
        try:
            correct_answer = json.loads(existing["correct_answer_json"] or "[]")
        except json.JSONDecodeError:
            correct_answer = []
        if existing["question_type"] == "fill_blank":
            values["accepted_text_answers"] = values["accepted_text_answers"] or ""
    else:
        correct_answer = request.form.getlist("correct_options")
    return values, options, correct_answer


def _validate_question_form(existing):
    values, options, _ = _question_form_payload(existing)
    track, subject = values["track"], values["subject"]
    qtype, difficulty, status = values["question_type"], values["difficulty"], values["qa_status"]
    if not _track_subject_valid(track, subject):
        raise ValueError("Choose a subject from the selected track.")
    if qtype not in QUESTION_TYPES or difficulty not in DIFFICULTIES or status not in QUESTION_STATUSES:
        raise ValueError("Choose a valid question type, difficulty, and QA status.")
    if not values["stem"].strip() or len(values["stem"]) > 30000:
        raise ValueError("Enter a question stem (up to 30,000 characters).")
    passage_id = _as_int(values["passage_id"], "Passage", 1, optional=True)
    if passage_id:
        passage = get_db().execute(
            "SELECT track,subject FROM passages WHERE id=?", (passage_id,)
        ).fetchone()
        if not passage or (passage["track"], passage["subject"]) != (track, subject):
            raise ValueError("Choose a passage from the same track and subject.")
    clean_options = []
    keys_seen = set()
    for option in options:
        key = (option["option_key"] or "").strip().upper()
        text = (option["text_html"] or "").strip()
        if not text:
            continue
        if not re.fullmatch(r"[A-Z]", key) or key in keys_seen:
            raise ValueError("Each answer option must have a unique letter key.")
        keys_seen.add(key)
        clean_options.append({**option, "option_key": key, "text_html": text})
    correct = set(request.form.getlist("correct_options")) if request.form else {
        item["option_key"] for item in clean_options if item["is_correct"]
    }
    correct.intersection_update(keys_seen)
    correct_order = {}
    if qtype in {"mcq", "sata", "ordered"} and len(clean_options) < 2:
        raise ValueError("Add at least two answer options.")
    if qtype == "mcq" and len(correct) != 1:
        raise ValueError("Choose exactly one correct option.")
    if qtype == "sata" and not correct:
        raise ValueError("Choose at least one correct option.")
    if qtype == "ordered":
        order_values = request.form.getlist("correct_order") if request.form else [
            str(item.get("correct_order") or "") for item in clean_options
        ]
        for index, option in enumerate(clean_options):
            raw_order = order_values[index] if index < len(order_values) else ""
            correct_order[option["option_key"]] = _as_int(raw_order, "Option order", 1, len(clean_options))
        if sorted(correct_order.values()) != list(range(1, len(clean_options) + 1)):
            raise ValueError("Ordered items need a unique rank from 1 through the option count.")
        correct = {key for key, _ in sorted(correct_order.items(), key=lambda item: item[1])}
    notes_raw = request.form.get("distractor_notes_json", "").strip()
    try:
        notes = json.loads(notes_raw) if notes_raw else {}
    except json.JSONDecodeError:
        raise ValueError("Distractor notes must be valid JSON.")
    if not isinstance(notes, dict) or "general" in notes or any(key not in keys_seen for key in notes):
        raise ValueError("Distractor note keys must match actual option letters; 'general' is not allowed.")
    accepted = []
    numeric_value = None
    numeric_tolerance = None
    if qtype == "fill_blank":
        accepted = [item.strip() for item in values["accepted_text_answers"].splitlines() if item.strip()]
        numeric_raw = values["numeric_value"].strip()
        tolerance_raw = values["numeric_tolerance"].strip()
        try:
            numeric_value = float(numeric_raw) if numeric_raw else None
            numeric_tolerance = float(tolerance_raw) if tolerance_raw else None
        except ValueError:
            raise ValueError("Numeric value and tolerance must be numeric.")
        if numeric_tolerance is not None and numeric_tolerance < 0:
            raise ValueError("Numeric tolerance cannot be negative.")
        if not accepted and numeric_value is None:
            raise ValueError("Provide at least one accepted text answer or a numeric value.")
    rect = None
    if qtype == "hotspot":
        rect = _valid_rect(values["x"], values["y"], values["width"], values["height"])
        if not rect:
            raise ValueError("Draw a valid hotspot area on the image.")
    unscored = int(request.form.get("is_unscored_pretest") == "1") if request.form else int(values["is_unscored_pretest"] == "1")
    return {
        **values,
        "passage_id": passage_id,
        "options": clean_options,
        "correct": sorted(correct, key=lambda key: correct_order.get(key, ord(key))),
        "correct_order": correct_order,
        "accepted": accepted,
        "numeric_value": numeric_value,
        "numeric_tolerance": numeric_tolerance,
        "notes": notes,
        "rect": rect,
        "unscored": unscored,
    }


def _absolute_image(path):
    if not path:
        return None
    root = os.path.abspath(current_app.config["UPLOAD_DIR"])
    candidate = os.path.abspath(path)
    try:
        if os.path.commonpath((root, candidate)) != root:
            return None
    except ValueError:
        return None
    return candidate if os.path.isfile(candidate) else None


def _delete_image_if_unreferenced(path, excluded_question_id=None):
    candidate = _absolute_image(path)
    if not candidate or not os.path.isfile(candidate):
        return
    clauses, params = ["image_path=?"], [candidate]
    if excluded_question_id:
        clauses.append("id<>?")
        params.append(excluded_question_id)
    count = get_db().execute(
        f"SELECT COUNT(*) FROM questions WHERE {' AND '.join(clauses)}", params
    ).fetchone()[0]
    if count or question_images.is_library_image(os.path.basename(candidate)):
        return
    if get_db().execute("SELECT 1 FROM passages WHERE image_path=? LIMIT 1", (candidate,)).fetchone():
        return
    os.remove(candidate)


def _admin_image_url(path):
    path = _absolute_image(path)
    return url_for("admin.question_image", filename=os.path.basename(path)) if path else None


def _form_upload(*names):
    for name in names:
        upload = request.files.get(name)
        if upload and upload.filename:
            return name, upload
    return None, None


def _render_question_form(question_id=None, error=None):
    existing = None
    if question_id:
        existing = get_db().execute("SELECT * FROM questions WHERE id=?", (question_id,)).fetchone()
        if not existing:
            abort(404)
    values, options, correct = _question_form_payload(existing)
    image_path = existing["image_path"] if existing else None
    if request.method == "POST" and request.form.get("remove_image") == "1":
        image_path = None
    if image_path:
        image_path = _absolute_image(image_path)
    image_url = (
        url_for("admin.question_image", filename=os.path.basename(image_path))
        if image_path else None
    )
    passages = get_db().execute(
        """SELECT id,track,subject,title,passage_key FROM passages
           WHERE track=? AND subject=? ORDER BY title,id""",
        (values["track"], values["subject"]),
    ).fetchall() if values["track"] in TRACKS and values["subject"] else []
    preview = request.form.get("stem", existing["stem_html"] if existing else "")
    return _render_portal(
        "admin/question_form.html",
        "Edit question" if question_id else "Create question",
        f"/admin/questions/{question_id}/edit" if question_id else "/admin/questions/new",
        question_id=question_id, question=existing, values=values, options=options,
        correct_options=correct, passages=passages, image_url=image_url,
        image_path=image_path, preview_stem=preview, error=error,
        statuses=sorted(QUESTION_STATUSES), difficulties=sorted(DIFFICULTIES),
        question_types=sorted(QUESTION_TYPES), subjects_by_track=config.TRACK_SUBJECT_PRESETS,
    )


def _save_question(question_id=None):
    db = get_db()
    existing = db.execute("SELECT * FROM questions WHERE id=?", (question_id,)).fetchone() if question_id else None
    if question_id and not existing:
        abort(404)
    payload = _validate_question_form(existing)
    old_image = existing["image_path"] if existing else None
    remove_image = request.form.get("remove_image") == "1"
    image_path = None if remove_image else old_image
    is_hotspot = payload["question_type"] == "hotspot"
    field, upload = _form_upload(*(("hotspot_image", "question_image") if is_hotspot else ("question_image", "hotspot_image")))
    image_alt = image_caption = None
    if upload or image_path:
        image_alt, image_caption = question_images.clean_image_text(
            payload["image_alt"], payload["image_caption"], require_alt=not is_hotspot)
    new_image = None
    if upload and upload.filename:
        try:
            if is_hotspot and field == "hotspot_image":
                new_image = validate_and_save_image(upload, current_app.config["UPLOAD_DIR"])
            else:
                new_image = question_images.save_image(upload)
        except ValueError as exc:
            raise ValueError(str(exc))
        image_path = new_image
    if payload["question_type"] == "hotspot" and not image_path:
        if new_image:
            os.remove(new_image)
        raise ValueError("Upload a valid JPG, PNG, GIF, or WebP image for a hotspot.")
    if payload["question_type"] != "hotspot" and not image_path:
        image_path = None
    accepted_json = json.dumps(
        {
            "answers": payload["accepted"],
            "numeric_value": payload["numeric_value"],
            "numeric_tolerance": payload["numeric_tolerance"],
        },
        ensure_ascii=False,
    ) if payload["question_type"] == "fill_blank" else None
    answer_json = json.dumps(payload["correct"], ensure_ascii=False)
    hotspot_json = json.dumps(payload["rect"], ensure_ascii=False) if payload["rect"] else None
    now = utcnow()
    values = (
        payload["track"], payload["subject"], payload["subtopic"].strip() or None,
        payload["question_type"], sanitize_html(payload["stem"]), payload["passage_id"],
        image_path, answer_json, accepted_json, hotspot_json,
        sanitize_html(payload["rationale_concept"]), sanitize_html(payload["rationale_steps"]),
        json.dumps({key: sanitize_html(str(value)) for key, value in payload["notes"].items()}, ensure_ascii=False),
        sanitize_html(payload["mnemonic"]), payload["difficulty"], payload["unscored"],
        payload["qa_status"], now,
    )
    try:
        if existing:
            db.execute(
                """UPDATE questions SET track=?,subject=?,subtopic=?,question_type=?,stem_html=?,
                   passage_id=?,image_path=?,correct_answer_json=?,accepted_text_answers_json=?,
                   hotspot_meta_json=?,rationale_concept=?,rationale_steps=?,distractor_notes_json=?,
                   mnemonic=?,difficulty=?,is_unscored_pretest=?,qa_status=?,updated_at=? WHERE id=?""",
                (*values, question_id),
            )
        else:
            cursor = db.execute(
                """INSERT INTO questions
                   (track,subject,subtopic,question_type,stem_html,passage_id,image_path,
                    correct_answer_json,accepted_text_answers_json,hotspot_meta_json,
                    rationale_concept,rationale_steps,distractor_notes_json,mnemonic,
                    difficulty,is_unscored_pretest,qa_status,created_by,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (*values[:-1], session["user_id"], now, now),
            )
            question_id = cursor.lastrowid
        db.execute("UPDATE questions SET image_alt=?,image_caption=? WHERE id=?", (image_alt, image_caption, question_id))
        db.execute("DELETE FROM options WHERE question_id=?", (question_id,))
        for index, option in enumerate(payload["options"]):
            correct_order = payload["correct_order"].get(option["option_key"])
            db.execute(
                """INSERT INTO options
                   (question_id,option_key,text_html,is_correct,correct_order,
                    distractor_rationale,sort_order) VALUES (?,?,?,?,?,?,?)""",
                (
                    question_id, option["option_key"], sanitize_html(option["text_html"]),
                    int(option["option_key"] in payload["correct"]), correct_order,
                    sanitize_html(option["distractor_rationale"] or ""),
                    index,
                ),
            )
        if existing:
            _audit(db, "question_answer_key_or_status_change", "question", question_id,
                   {"qa_status": payload["qa_status"], "correct_answer": payload["correct"]})
        db.commit()
    except sqlite3.IntegrityError:
        db.rollback()
        if new_image:
            _delete_image_if_unreferenced(new_image)
        raise ValueError("This question conflicts with an existing record.")
    if old_image and old_image != image_path:
        _delete_image_if_unreferenced(old_image, question_id)
    return question_id


@admin.route("/admin/questions/new", methods=["GET", "POST"])
@role_required("admin", "examiner")
def question_new():
    if request.method == "POST":
        try:
            question_id = _save_question()
            flash("Question created.", "success")
            return redirect(url_for("admin.question_edit", question_id=question_id))
        except ValueError as exc:
            return _render_question_form(error=str(exc))
    return _render_question_form()


@admin.route("/admin/questions/<int:question_id>/edit", methods=["GET", "POST"])
@role_required("admin", "examiner")
def question_edit(question_id):
    if request.method == "POST":
        try:
            _save_question(question_id)
            flash("Question saved.", "success")
            return redirect(url_for("admin.question_edit", question_id=question_id))
        except ValueError as exc:
            return _render_question_form(question_id, error=str(exc))
    return _render_question_form(question_id)


@admin.post("/admin/questions/<int:question_id>/duplicate")
@role_required("admin", "examiner")
def question_duplicate(question_id):
    db = get_db()
    question = db.execute("SELECT * FROM questions WHERE id=?", (question_id,)).fetchone()
    if not question:
        abort(404)
    now = utcnow()
    values = dict(question)
    cursor = db.execute(
        """INSERT INTO questions
           (track,subject,subtopic,question_type,stem_html,passage_id,image_path,
            correct_answer_json,accepted_text_answers_json,hotspot_meta_json,
            rationale_concept,rationale_steps,distractor_notes_json,mnemonic,difficulty,
            is_unscored_pretest,qa_status,created_by,created_at,updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            values["track"], values["subject"], values["subtopic"], values["question_type"],
            values["stem_html"], values["passage_id"], values["image_path"],
            values["correct_answer_json"], values["accepted_text_answers_json"],
            values["hotspot_meta_json"], values["rationale_concept"], values["rationale_steps"],
            values["distractor_notes_json"], values["mnemonic"], values["difficulty"],
            values["is_unscored_pretest"], "draft", session["user_id"], now, now,
        ),
    )
    clone_id = cursor.lastrowid
    db.execute("UPDATE questions SET image_alt=?,image_caption=? WHERE id=?",
               (values["image_alt"], values["image_caption"], clone_id))
    for option in db.execute("SELECT * FROM options WHERE question_id=? ORDER BY sort_order,id", (question_id,)).fetchall():
        db.execute(
            """INSERT INTO options(question_id,option_key,text_html,is_correct,correct_order,
               distractor_rationale,sort_order) VALUES (?,?,?,?,?,?,?)""",
            (
                clone_id, option["option_key"], option["text_html"], option["is_correct"],
                option["correct_order"], option["distractor_rationale"], option["sort_order"],
            ),
        )
    db.commit()
    flash("Draft question clone created.", "success")
    return redirect(url_for("admin.question_edit", question_id=clone_id))


@admin.post("/admin/questions/<int:question_id>/delete")
@role_required("admin", "examiner")
def question_delete(question_id):
    db = get_db()
    if not db.execute("SELECT id FROM questions WHERE id=?", (question_id,)).fetchone():
        abort(404)
    links = _question_link_counts(db, question_id)
    if any(links.values()):
        flash(
            f"Question kept: it is linked to {links['exams']} exam(s), {links['answers']} answer record(s), "
            f"and {links['flags']} flag(s).",
            "warning",
        )
    else:
        db.execute("DELETE FROM questions WHERE id=?", (question_id,))
        db.commit()
        flash("Question deleted.", "success")
    return redirect(url_for("admin.questions_list"))


@admin.get("/admin/questions/images/<path:filename>")
@role_required("admin", "examiner")
def question_image(filename):
    if filename != os.path.basename(filename) or filename.startswith("."):
        abort(404)
    return question_images.serve_image(filename)


def _render_image_library(result=None, error=None):
    db = get_db()
    usage = question_images.image_usage(db)
    images = [dict(row) for row in db.execute("SELECT * FROM image_library ORDER BY id DESC").fetchall()]
    for image in images:
        image["usage"] = usage.get(image["stored_name"], 0)
        image["url"] = url_for("admin.question_image", filename=image["stored_name"])
    root = _import_upload_dir()
    used = sum(entry.stat().st_size for entry in os.scandir(root) if entry.is_file(follow_symlinks=False))
    return _render_portal(
        "admin/image_library.html", "Image library", "/admin/questions/image-library",
        images=images, result=result, error=error,
        used_mb=round(used / (1024 * 1024), 1),
        free_mb=shutil.disk_usage(root).free // (1024 * 1024),
        max_files=question_images.MAX_BULK_FILES,
        max_request_mb=(current_app.config.get("MAX_CONTENT_LENGTH") or 50 * 1024 * 1024) // (1024 * 1024),
    )


@admin.route("/admin/questions/image-library", methods=["GET", "POST"])
@role_required("admin", "examiner")
def image_library():
    if request.method == "GET":
        return _render_image_library()
    uploads = [item for item in request.files.getlist("images") if item and item.filename]
    if not uploads:
        return _render_image_library(error="Choose one or more images or a zip file.")
    batch = question_images.BulkUpload(session["user_id"])
    for item in uploads:
        batch.add(item)
    get_db().commit()
    return _render_image_library(result={"saved": batch.saved, "rejected": batch.rejected, "ignored": batch.ignored})


@admin.get("/admin/questions/image-library/list.csv")
@role_required("admin", "examiner")
def image_library_csv():
    output = io.StringIO(newline="")
    output.write("original_name,stored_name\r\n")
    for row in get_db().execute("SELECT original_name,stored_name FROM image_library ORDER BY original_name").fetchall():
        output.write(",".join(csv_safe_cell(value) for value in (row[0], row[1])) + "\r\n")
    response = make_response(output.getvalue())
    response.headers["Content-Type"] = "text/csv; charset=utf-8"
    response.headers["Content-Disposition"] = "attachment; filename=image-library.csv"
    return response


@admin.post("/admin/questions/image-library/<int:image_id>/delete")
@role_required("admin", "examiner")
def image_library_delete(image_id):
    db = get_db()
    row = db.execute("SELECT * FROM image_library WHERE id=?", (image_id,)).fetchone()
    if not row:
        abort(404)
    if question_images.image_usage(db).get(row["stored_name"]):
        flash("This image is still used by a question or passage.", "warning")
    else:
        db.execute("DELETE FROM image_library WHERE id=?", (image_id,))
        db.commit()
        path = question_images.stored_file(row["stored_name"])
        if path:
            os.remove(path)
        flash("Image deleted.", "success")
    return redirect(url_for("admin.image_library"))


@admin.get("/admin/questions/export.csv")
@role_required("admin", "examiner")
def questions_export():
    filters = {key: request.args.get(key, "") for key in (
        "track", "subject", "subtopic", "question_type", "difficulty", "qa_status", "q"
    )}
    rows, _, _, _, _, _, _ = _question_query(filters, paginate=False)
    columns = [
        "id", "track", "subject", "subtopic", "question_type", "stem_html",
        "difficulty", "qa_status", "rationale_steps", "times_shown", "times_correct",
    ]
    output = io.StringIO(newline="")
    output.write(",".join(csv_safe_cell(column) for column in columns) + "\r\n")
    for row in rows:
        output.write(",".join(csv_safe_cell(row[column]) for column in columns) + "\r\n")
    response = make_response(output.getvalue())
    response.headers["Content-Type"] = "text/csv; charset=utf-8"
    response.headers["Content-Disposition"] = "attachment; filename=question-bank.csv"
    return response


def _import_upload_dir():
    root = os.path.abspath(current_app.config["UPLOAD_DIR"])
    os.makedirs(root, exist_ok=True)
    return root


def _import_stage_path(token):
    if not re.fullmatch(r"[a-f0-9]{32}", token or ""):
        return None
    return os.path.join(_import_upload_dir(), ".import-staging", f"{token}.csv")


def _clear_import_stage():
    token = session.pop("admin_import_stage", None)
    if isinstance(token, str):
        path = _import_stage_path(token)
        if path and os.path.isfile(path):
            os.remove(path)


def _normalize_track(value):
    normalized = re.sub(r"[^a-z0-9]+", " ", (value or "").strip().lower()).strip()
    if normalized in {"teas7", "teas 7", "ati teas 7"}:
        return "teas7"
    if normalized in {"hesia2", "hesi a2"}:
        return "hesi_a2"
    return normalized.replace(" ", "_")


def _normalize_subject(track, value):
    subject = (value or "").strip()
    if subject.lower() == "english and language usage":
        subject = "English & Language Usage"
    for candidate in config.TRACK_SUBJECT_PRESETS.get(track, {}):
        if subject.casefold() == candidate.casefold():
            return candidate
    return subject


def _parse_import_options(raw):
    text = (raw or "").strip()
    if not text:
        return []
    try:
        decoded = json.loads(text)
    except json.JSONDecodeError:
        decoded = None
    if isinstance(decoded, list):
        options = []
        for index, value in enumerate(decoded):
            if isinstance(value, dict):
                options.append({
                    "option_key": str(value.get("key") or chr(65 + index)).strip().upper(),
                    "text_html": str(value.get("text", "")),
                    "is_correct": int(bool(value.get("is_correct", False))),
                    "correct_order": value.get("correct_order"),
                    "distractor_rationale": str(value.get("distractor_rationale", "")),
                })
            else:
                options.append({
                    "option_key": chr(65 + index), "text_html": str(value),
                    "is_correct": 0, "correct_order": None, "distractor_rationale": "",
                })
        return options
    options = []
    for index, value in enumerate(re.split(r"[|\n]", text)):
        value = value.strip()
        if not value:
            continue
        match = re.match(r"^([A-Z])[\).:\-]\s*(.*)$", value, re.I)
        if match:
            key, option_text = match.group(1).upper(), match.group(2)
        else:
            key, option_text = chr(65 + index), value
        options.append({
            "option_key": key, "text_html": option_text, "is_correct": 0,
            "correct_order": None, "distractor_rationale": "",
        })
    return options


def _parse_correct_keys(raw):
    text = (raw or "").strip()
    if not text:
        return []
    try:
        decoded = json.loads(text)
    except json.JSONDecodeError:
        decoded = None
    values = decoded if isinstance(decoded, list) else re.split(r"[,|]", text)
    return [str(value).strip().upper() for value in values if str(value).strip()]


def _uploaded_image_is_valid(filename):
    if not filename or secure_filename(filename) != filename or filename.startswith("."):
        return False
    root = _import_upload_dir()
    path = os.path.abspath(os.path.join(root, filename))
    try:
        if os.path.commonpath((root, path)) != root or os.path.getsize(path) > 5 * 1024 * 1024:
            return False
        with open(path, "rb") as image_file:
            head = image_file.read(16)
    except OSError:
        return False
    return (
        head.startswith(b"\xff\xd8\xff")
        or head.startswith(b"\x89PNG\r\n\x1a\n")
        or head.startswith((b"GIF87a", b"GIF89a"))
        or (len(head) >= 12 and head.startswith(b"RIFF") and head[8:12] == b"WEBP")
    )


def _import_image(reference, column, row_number):
    name = question_images.resolve_image_reference(reference)
    if not name or not _uploaded_image_is_valid(name):
        raise ValueError(f"Row {row_number}: {column} '{reference[:150]}' was not found. Upload it to the image library first.")
    return name


def _import_image_text(alt, caption, prefix, row_number, require_alt=True):
    try:
        return question_images.clean_image_text(
            alt, caption, require_alt=require_alt,
            alt_label=prefix + "image_alt", caption_label=prefix + "image_caption")
    except ValueError as exc:
        raise ValueError(f"Row {row_number}: {exc}")


def _normalized_stem(stem):
    plain = re.sub(r"<[^>]*>", " ", stem or "")
    return " ".join(plain.casefold().split())


def _normalize_import_row(row, row_number):
    track = _normalize_track(row.get("track"))
    subject = _normalize_subject(track, row.get("subject"))
    question_type = (row.get("question_type") or "").strip().lower()
    difficulty = (row.get("difficulty") or "medium").strip().lower()
    if track not in TRACKS or subject not in config.TRACK_SUBJECT_PRESETS.get(track, {}):
        raise ValueError(f"Row {row_number}: choose a supported track and subject.")
    if question_type not in QUESTION_TYPES:
        raise ValueError(f"Row {row_number}: invalid question_type.")
    if difficulty not in DIFFICULTIES:
        raise ValueError(f"Row {row_number}: invalid difficulty.")
    stem = (row.get("stem") or "").strip()
    if not stem or len(stem) > 30000:
        raise ValueError(f"Row {row_number}: stem is required and must be under 30,000 characters.")
    options = _parse_import_options(row.get("options"))
    keys = [item["option_key"] for item in options]
    if len(set(keys)) != len(keys) or any(not re.fullmatch(r"[A-Z]", key or "") for key in keys):
        raise ValueError(f"Row {row_number}: option keys must be unique letters.")
    correct = _parse_correct_keys(row.get("correct_answer"))
    if question_type in {"mcq", "sata", "ordered"}:
        if len(options) < 2 or not correct or any(key not in keys for key in correct):
            raise ValueError(f"Row {row_number}: answer options and valid correct_answer keys are required.")
        if question_type == "mcq" and len(correct) != 1:
            raise ValueError(f"Row {row_number}: mcq needs exactly one correct answer.")
        if question_type == "sata" and len(set(correct)) < 1:
            raise ValueError(f"Row {row_number}: sata needs at least one correct answer.")
        for option in options:
            option["is_correct"] = int(option["option_key"] in correct)
        if question_type == "ordered":
            for order, key in enumerate(correct, start=1):
                next(item for item in options if item["option_key"] == key)["correct_order"] = order
            if len(correct) != len(options):
                raise ValueError(f"Row {row_number}: ordered answers must rank every option.")
    accepted_raw = (row.get("accepted_text_answers") or "").strip()
    if accepted_raw:
        try:
            accepted = json.loads(accepted_raw)
        except json.JSONDecodeError:
            accepted = re.split(r"[|\n]", accepted_raw)
        if not isinstance(accepted, list):
            if isinstance(accepted, dict):
                raise ValueError(f"Row {row_number}: accepted_text_answers must be a JSON list, scalar, or delimited text.")
            accepted = [
                json.dumps(accepted, ensure_ascii=False) if accepted is None else accepted
            ]
        accepted = [str(value).strip() for value in accepted if str(value).strip()]
    else:
        accepted = []
    numeric_value = (row.get("numeric_value") or "").strip()
    numeric_tolerance = (row.get("numeric_tolerance") or "").strip()
    try:
        numeric_value = float(numeric_value) if numeric_value else None
        numeric_tolerance = float(numeric_tolerance) if numeric_tolerance else None
    except ValueError:
        raise ValueError(f"Row {row_number}: numeric value and tolerance must be numeric.")
    if numeric_tolerance is not None and numeric_tolerance < 0:
        raise ValueError(f"Row {row_number}: numeric tolerance cannot be negative.")
    if question_type == "fill_blank" and not accepted and numeric_value is None:
        raise ValueError(f"Row {row_number}: fill_blank needs accepted text or a numeric value.")
    hotspot_image = (row.get("hotspot_image") or "").strip()
    image_ref = (row.get("image") or "").strip()
    image_alt = (row.get("image_alt") or "").strip()
    image_caption = (row.get("image_caption") or "").strip()
    if image_ref:
        image_name = _import_image(image_ref, "image", row_number)
        if hotspot_image and (question_images.resolve_image_reference(hotspot_image) or hotspot_image) != image_name:
            raise ValueError(f"Row {row_number}: image and hotspot_image name different files. Fill in only one.")
        hotspot_image = image_name
    elif question_type == "hotspot" and hotspot_image and not _uploaded_image_is_valid(hotspot_image):
        hotspot_image = question_images.resolve_image_reference(hotspot_image) or hotspot_image
    if image_ref or (question_type == "hotspot" and (image_alt or image_caption)):
        image_alt, image_caption = _import_image_text(
            image_alt, image_caption, "", row_number, require_alt=question_type != "hotspot")
    elif image_alt or image_caption:
        raise ValueError(f"Row {row_number}: image_alt and image_caption need a file named in the image column.")
    else:
        image_alt = image_caption = None
    passage_ref = (row.get("passage_image") or "").strip()
    passage_alt = (row.get("passage_image_alt") or "").strip()
    passage_caption = (row.get("passage_image_caption") or "").strip()
    passage_image = None
    if passage_ref:
        if not (row.get("passage_key") or "").strip():
            raise ValueError(f"Row {row_number}: passage_image needs a passage_key.")
        passage_image = _import_image(passage_ref, "passage_image", row_number)
        passage_alt, passage_caption = _import_image_text(passage_alt, passage_caption, "passage_", row_number)
    elif passage_alt or passage_caption:
        raise ValueError(f"Row {row_number}: passage_image_alt and passage_image_caption need a file named in passage_image.")
    else:
        passage_alt = passage_caption = None
    hotspot_meta = None
    if question_type == "hotspot":
        if not _uploaded_image_is_valid(hotspot_image):
            raise ValueError(f"Row {row_number}: hotspot_image must name a valid uploaded JPG, PNG, GIF, or WebP file.")
        try:
            hotspot_meta = json.loads(row.get("hotspot_meta_json") or "{}")
        except json.JSONDecodeError:
            raise ValueError(f"Row {row_number}: hotspot_meta_json must be valid JSON.")
        rect = _valid_rect(
            hotspot_meta.get("x"), hotspot_meta.get("y"),
            hotspot_meta.get("width"), hotspot_meta.get("height"),
        ) if isinstance(hotspot_meta, dict) else None
        if not rect:
            raise ValueError(f"Row {row_number}: hotspot metadata needs a normalized rectangle within 0–100%.")
        hotspot_meta = rect
    elif hotspot_image or (row.get("hotspot_meta_json") or "").strip():
        if hotspot_image and not _uploaded_image_is_valid(hotspot_image):
            raise ValueError(f"Row {row_number}: hotspot_image must name a valid uploaded image file.")
    try:
        distractor_notes = json.loads(row.get("distractor_notes_json") or "{}")
    except json.JSONDecodeError:
        raise ValueError(f"Row {row_number}: distractor_notes_json must be valid JSON.")
    if not isinstance(distractor_notes, dict) or "general" in distractor_notes or any(
        key not in keys for key in distractor_notes
    ):
        raise ValueError(f"Row {row_number}: distractor note keys must match option keys; 'general' is not allowed.")
    unscored_raw = (row.get("is_unscored_pretest") or "0").strip().lower()
    bool_values = {"1": 1, "true": 1, "yes": 1, "0": 0, "false": 0, "no": 0}
    if unscored_raw not in bool_values:
        raise ValueError(f"Row {row_number}: is_unscored_pretest must be 1/0, true/false, or yes/no.")
    status = (row.get("qa_status") or "draft").strip().lower()
    if status not in QUESTION_STATUSES:
        raise ValueError(f"Row {row_number}: invalid qa_status.")
    return {
        "track": track,
        "subject": subject,
        "question_type": question_type,
        "stem": stem,
        "options": options,
        "correct": correct,
        "rationale_concept": row.get("rationale_concept") or "",
        "rationale_steps": row.get("rationale_steps") or row.get("rationale") or "",
        "subtopic": (row.get("subtopic") or "").strip(),
        "difficulty": difficulty,
        "accepted": accepted,
        "numeric_value": numeric_value,
        "numeric_tolerance": numeric_tolerance,
        "hotspot_image": hotspot_image or None,
        "hotspot_meta": hotspot_meta,
        "image_alt": image_alt,
        "image_caption": image_caption,
        "passage_image": passage_image,
        "passage_image_alt": passage_alt,
        "passage_image_caption": passage_caption,
        "passage_key": (row.get("passage_key") or "").strip(),
        "passage_title": row.get("passage_title") or "",
        "passage_body": row.get("passage_body") or "",
        "unscored": bool_values[unscored_raw],
        "distractor_notes": distractor_notes,
        "mnemonic": row.get("mnemonic") or "",
        "qa_status": status,
        "row_number": row_number,
    }


def _read_import_csv(content):
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("CSV must be encoded as UTF-8.")
    reader = csv.DictReader(io.StringIO(text))
    headers = [header.strip() for header in (reader.fieldnames or [])]
    if headers not in (IMPORT_COLUMNS, LEGACY_IMPORT_COLUMNS):
        extra = [header for header in headers if header in IMAGE_IMPORT_COLUMNS]
        base = headers[:len(headers) - len(extra)]
        if not (extra and len(set(extra)) == len(extra) and headers[len(base):] == extra
                and base in (IMPORT_COLUMNS, LEGACY_IMPORT_COLUMNS)):
            raise ValueError("CSV must use the 23-column template or the compatible 14-column format, "
                             "optionally followed by the image columns.")
    rows = []
    for row_number, raw in enumerate(reader, start=2):
        if None in raw:
            raise ValueError(f"Row {row_number}: the CSV contains more cells than its header.")
        rows.append({
            **{(key or "").strip(): (value or "").strip() for key, value in raw.items()},
            "__row_number": row_number,
        })
    if len(rows) > 5000:
        raise ValueError("CSV imports are limited to 5,000 rows.")
    if not rows:
        raise ValueError("CSV contains no question rows.")
    return rows


def _validate_import_rows(raw_rows, skip_duplicates, target_exam_id=None):
    db = get_db()
    target_exam = None
    errors = []
    if target_exam_id:
        try:
            target_exam_id = int(target_exam_id)
        except (TypeError, ValueError):
            target_exam = None
        else:
            target_exam = db.execute("SELECT * FROM exams WHERE id=?", (target_exam_id,)).fetchone()
        if not target_exam:
            errors.append("Choose a valid target exam.")
    seen = set()
    passage_images = {}
    validated = []
    for raw in raw_rows:
        row_number = int(raw.get("__row_number", 0) or 0)
        try:
            item = _normalize_import_row(raw, row_number)
        except (ValueError, TypeError) as exc:
            errors.append(str(exc))
            validated.append({"row_number": row_number, "errors": [str(exc)], "raw": raw})
            continue
        item["errors"] = []
        if target_exam and (
            target_exam["track"] != item["track"]
            or (target_exam["subject"] and target_exam["subject"] != item["subject"])
        ):
            item["errors"].append(f"Row {row_number}: question does not match the target exam.")
        stem_key = (item["track"], item["subject"], _normalized_stem(item["stem"]))
        duplicate = stem_key in seen
        if not duplicate:
            existing = db.execute(
                "SELECT stem_html FROM questions WHERE track=? AND subject=?",
                (item["track"], item["subject"]),
            ).fetchall()
            duplicate = any(_normalized_stem(row["stem_html"]) == stem_key[2] for row in existing)
        if duplicate and skip_duplicates:
            item["skip"] = True
        elif duplicate:
            item["skip"] = False
        else:
            item["skip"] = False
        seen.add(stem_key)
        if item["passage_image"] and not item["skip"]:
            key = (item["track"], item["subject"], item["passage_key"])
            if key in passage_images:
                if passage_images[key] != item["passage_image"]:
                    item["errors"].append(f"Row {row_number}: passage '{key[2]}' already has a different passage_image in this file.")
            else:
                passage_images[key] = item["passage_image"]
                current = db.execute(
                    """SELECT image_path FROM passages WHERE track=? AND subject=? AND passage_key=?
                       ORDER BY id LIMIT 1""", key).fetchone()
                if current and current["image_path"] and os.path.basename(current["image_path"]) != item["passage_image"]:
                    item["errors"].append(f"Row {row_number}: passage '{key[2]}' already has a different image. Change it in the passage editor.")
        if item["errors"]:
            errors.extend(item["errors"])
        validated.append(item)
    return validated, errors, target_exam


def _preview_context(raw_rows, skip_duplicates, publish_immediately, target_exam_id):
    validated, errors, target_exam = _validate_import_rows(raw_rows, skip_duplicates, target_exam_id)
    return {
        "preview_rows": validated,
        "import_errors": errors,
        "skip_duplicates": skip_duplicates,
        "publish_immediately": publish_immediately,
        "target_exam_id": int(target_exam_id) if str(target_exam_id or "").isdigit() else None,
        "target_exam": target_exam,
        "can_commit": bool(validated) and not errors,
    }


def _import_template_response():
    output = io.StringIO(newline="")
    output.write(",".join(csv_safe_cell(column) for column in IMPORT_COLUMNS + IMAGE_IMPORT_COLUMNS) + "\r\n")
    response = make_response(output.getvalue())
    response.headers["Content-Type"] = "text/csv; charset=utf-8"
    response.headers["Content-Disposition"] = "attachment; filename=question-import-template.csv"
    return response


@admin.get("/admin/questions/import/template")
@role_required("admin", "examiner")
def question_import_template():
    return _import_template_response()


def _render_import(context=None, error=None):
    exams = get_db().execute(
        "SELECT id,title,track,subject FROM exams ORDER BY title"
    ).fetchall()
    context = context or {}
    return _render_portal(
        "admin/import.html", "Import questions", "/admin/questions/import",
        exams=exams, error=error, **context,
    )


def _import_rows_from_stage(token):
    path = _import_stage_path(token)
    if not path or not os.path.isfile(path):
        return None
    with open(path, "rb") as staged:
        return _read_import_csv(staged.read())


def _insert_import_rows(db, rows, publish_immediately, target_exam):
    passage_ids = {}
    imported_ids = []
    next_orders = {}
    if target_exam:
        for section in db.execute(
            "SELECT id,subject FROM exam_sections WHERE exam_id=?", (target_exam["id"],)
        ).fetchall():
            next_orders[section["id"]] = db.execute(
                "SELECT COALESCE(MAX(question_order),0)+1 FROM exam_questions WHERE exam_id=? AND section_id=?",
                (target_exam["id"], section["id"]),
            ).fetchone()[0]
        if not target_exam["subject"] and not next_orders:
            raise ValueError("Add matching subject sections to the target exam before importing.")
        if target_exam["subject"] and not next_orders:
            next_orders[None] = db.execute(
                "SELECT COALESCE(MAX(question_order),0)+1 FROM exam_questions WHERE exam_id=? AND section_id IS NULL",
                (target_exam["id"],),
            ).fetchone()[0]
    for item in sorted(rows, key=lambda row: int(row.get("__row_number", 0) or 0)):
        if item.get("skip"):
            continue
        if item.get("errors"):
            raise ValueError("Correct all row validation errors before confirming import.")
        passage_id = None
        key = item["passage_key"]
        if key:
            passage_key = (item["track"], item["subject"], key)
            passage_id = passage_ids.get(passage_key)
            if passage_id is None:
                existing = db.execute(
                    """SELECT id FROM passages WHERE track=? AND subject=? AND passage_key=?
                       ORDER BY id LIMIT 1""",
                    passage_key,
                ).fetchone()
                if existing:
                    passage_id = existing["id"]
                else:
                    cursor = db.execute(
                        """INSERT INTO passages(track,subject,passage_key,title,body_html,created_by,created_at)
                           VALUES (?,?,?,?,?,?,?)""",
                        (
                            item["track"], item["subject"], key,
                            sanitize_html(item["passage_title"]),
                            sanitize_html(item["passage_body"]), session["user_id"], utcnow(),
                        ),
                    )
                    passage_id = cursor.lastrowid
                passage_ids[passage_key] = passage_id
            if item.get("passage_image"):
                db.execute(
                    """UPDATE passages SET image_path=?,image_alt=?,image_caption=?
                       WHERE id=? AND (image_path IS NULL OR image_path='')""",
                    (os.path.join(_import_upload_dir(), item["passage_image"]),
                     item["passage_image_alt"], item["passage_image_caption"], passage_id),
                )
        accepted_json = json.dumps(
            {
                "answers": item["accepted"],
                "numeric_value": item["numeric_value"],
                "numeric_tolerance": item["numeric_tolerance"],
            },
            ensure_ascii=False,
        ) if item["question_type"] == "fill_blank" else None
        qa_status = "published" if publish_immediately else "draft"
        image_path = os.path.join(_import_upload_dir(), item["hotspot_image"]) if item["hotspot_image"] else None
        cursor = db.execute(
            """INSERT INTO questions
               (track,subject,subtopic,question_type,stem_html,passage_id,image_path,
                correct_answer_json,accepted_text_answers_json,hotspot_meta_json,
                rationale_concept,rationale_steps,distractor_notes_json,mnemonic,
                difficulty,is_unscored_pretest,qa_status,created_by,created_at,updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                item["track"], item["subject"], item["subtopic"] or None,
                item["question_type"], sanitize_html(item["stem"]), passage_id, image_path,
                json.dumps(item["correct"], ensure_ascii=False), accepted_json,
                json.dumps(item["hotspot_meta"], ensure_ascii=False) if item["hotspot_meta"] else None,
                sanitize_html(item["rationale_concept"]),
                sanitize_html(item["rationale_steps"]),
                json.dumps({key: sanitize_html(str(value)) for key, value in item["distractor_notes"].items()}, ensure_ascii=False),
                sanitize_html(item["mnemonic"]), item["difficulty"], item["unscored"],
                qa_status, session["user_id"], utcnow(), utcnow(),
            ),
        )
        question_id = cursor.lastrowid
        if item.get("image_alt") or item.get("image_caption"):
            db.execute("UPDATE questions SET image_alt=?,image_caption=? WHERE id=?",
                       (item["image_alt"], item["image_caption"], question_id))
        imported_ids.append(question_id)
        for index, option in enumerate(item["options"]):
            db.execute(
                """INSERT INTO options
                   (question_id,option_key,text_html,is_correct,correct_order,distractor_rationale,sort_order)
                   VALUES (?,?,?,?,?,?,?)""",
                (
                    question_id, option["option_key"], sanitize_html(option["text_html"]),
                    int(option["option_key"] in item["correct"]), option.get("correct_order"),
                    sanitize_html(option.get("distractor_rationale", "")), index,
                ),
            )
        if target_exam:
            if target_exam["subject"]:
                section = next(
                    (row for row in db.execute(
                        "SELECT id,subject FROM exam_sections WHERE exam_id=?",
                        (target_exam["id"],),
                    ).fetchall() if row["subject"] == item["subject"]),
                    None,
                )
                section_id = section["id"] if section else None
            else:
                section = next(
                    (row for row in db.execute(
                        "SELECT id,subject FROM exam_sections WHERE exam_id=?",
                        (target_exam["id"],),
                    ).fetchall() if row["subject"] == item["subject"]),
                    None,
                )
                if not section:
                    raise ValueError(f"Target exam has no section for {item['subject']}.")
                section_id = section["id"]
            order = next_orders.get(section_id)
            if order is None:
                order = db.execute(
                    "SELECT COALESCE(MAX(question_order),0)+1 FROM exam_questions WHERE exam_id=? AND section_id IS ?",
                    (target_exam["id"], section_id),
                ).fetchone()[0]
            db.execute(
                """INSERT INTO exam_questions(exam_id,section_id,question_id,question_order)
                   VALUES (?,?,?,?)""",
                (target_exam["id"], section_id, question_id, order),
            )
            next_orders[section_id] = order + 1
    return imported_ids


@admin.route("/admin/questions/import", methods=["GET", "POST"])
@role_required("admin", "examiner")
def questions_import():
    if request.method == "GET":
        token = session.get("admin_import_stage")
        if token:
            raw_rows = _import_rows_from_stage(token)
            if raw_rows is not None:
                options = session.get("admin_import_options", {})
                return _render_import(_preview_context(
                    raw_rows, options.get("skip_duplicates", True),
                    options.get("publish_immediately", False), options.get("target_exam_id"),
                ))
        return _render_import()
    action = request.form.get("action", "preview")
    if action == "preview":
        _clear_import_stage()
        uploaded = request.files.get("csv_file")
        if not uploaded or not uploaded.filename:
            return _render_import(error="Choose a CSV file to preview.")
        content = uploaded.read(5 * 1024 * 1024 + 1)
        if len(content) > 5 * 1024 * 1024:
            return _render_import(error="CSV files are limited to 5 MB.")
        try:
            raw_rows = _read_import_csv(content)
        except ValueError as exc:
            return _render_import(error=str(exc))
        token = secrets.token_hex(16)
        staging_dir = os.path.join(_import_upload_dir(), ".import-staging")
        os.makedirs(staging_dir, exist_ok=True)
        path = _import_stage_path(token)
        with open(path, "wb") as staged:
            staged.write(content)
        skip_duplicates = request.form.get("skip_duplicates") == "1"
        publish_immediately = request.form.get("publish_immediately") == "1"
        target_exam_id = request.form.get("target_exam_id", "")
        session["admin_import_stage"] = token
        session["admin_import_options"] = {
            "skip_duplicates": skip_duplicates,
            "publish_immediately": publish_immediately,
            "target_exam_id": target_exam_id or None,
        }
        return _render_import(_preview_context(
            raw_rows, skip_duplicates, publish_immediately, target_exam_id,
        ))
    if action == "discard":
        _clear_import_stage()
        session.pop("admin_import_options", None)
        return redirect(url_for("admin.questions_import"))
    if action != "confirm":
        abort(400)
    token = session.get("admin_import_stage")
    raw_rows = _import_rows_from_stage(token) if token else None
    if raw_rows is None:
        _clear_import_stage()
        session.pop("admin_import_options", None)
        return _render_import(error="The staged CSV is no longer available. Upload it again.")
    options = session.get("admin_import_options", {})
    context = _preview_context(
        raw_rows, options.get("skip_duplicates", True),
        options.get("publish_immediately", False), options.get("target_exam_id"),
    )
    if not context["can_commit"]:
        return _render_import(context, "Fix the listed row errors before confirming import.")
    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        validated, errors, target_exam = _validate_import_rows(
            raw_rows,
            options.get("skip_duplicates", True),
            options.get("target_exam_id"),
        )
        if errors:
            db.rollback()
            return _render_import(
                _preview_context(raw_rows, options.get("skip_duplicates", True),
                                 options.get("publish_immediately", False), options.get("target_exam_id")),
                "Import validation changed; review the row errors and preview again.",
            )
        imported = _insert_import_rows(
            db, validated, options.get("publish_immediately", False), target_exam
        )
        db.commit()
    except (ValueError, sqlite3.IntegrityError) as exc:
        db.rollback()
        return _render_import(context, str(exc))
    _clear_import_stage()
    session.pop("admin_import_options", None)
    flash(f"Imported {len(imported)} question(s).", "success")
    return redirect(url_for("admin.questions_list"))


@admin.get("/admin/passages")
@role_required("admin", "examiner")
def passages_list():
    track = request.args.get("track", "")
    subject = request.args.get("subject", "")
    keyword = request.args.get("q", "").strip()[:100]
    clauses, params = [], []
    if track in TRACKS:
        clauses.append("p.track=?")
        params.append(track)
    else:
        track = ""
    if subject:
        clauses.append("p.subject=?")
        params.append(subject)
    if keyword:
        clauses.append("(p.title LIKE ? OR p.passage_key LIKE ? OR p.body_html LIKE ?)")
        params.extend([f"%{keyword}%"] * 3)
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    rows = get_db().execute(
        f"""SELECT p.*,(SELECT COUNT(*) FROM questions q WHERE q.passage_id=p.id) AS question_count
            FROM passages p{where} ORDER BY p.track,p.subject,p.title,p.id""",
        params,
    ).fetchall()
    return _render_portal(
        "admin/passages.html", "Shared passages", "/admin/passages",
        passages=rows, track=track, subject=subject, keyword=keyword,
        tracks=TRACKS, subjects_by_track=config.TRACK_SUBJECT_PRESETS,
    )


def _passage_form(existing=None, error=None):
    values = dict(existing) if existing else {
        "track": "teas7", "subject": "", "passage_key": "",
        "title": "", "body_html": "", "source_note": "",
    }
    if request.method == "POST":
        values.update(request.form)
    return _render_portal(
        "admin/passage_form.html",
        "Edit passage" if existing else "Create passage",
        f"/admin/passages/{existing['id']}/edit" if existing else "/admin/passages/new",
        passage=existing, values=values, error=error,
        image_url=_admin_image_url(existing["image_path"]) if existing else None,
        subjects_by_track=config.TRACK_SUBJECT_PRESETS,
    )


def _passage_image_values(existing=None):
    """Return (image_path, alt, caption) for a submitted passage form."""
    old_image = existing["image_path"] if existing else None
    image_path = None if request.form.get("remove_image") == "1" else old_image
    _, upload = _form_upload("passage_image")
    if not upload and not image_path:
        return None, None, None
    alt, caption = question_images.clean_image_text(
        request.form.get("image_alt", existing["image_alt"] if existing else ""),
        request.form.get("image_caption", existing["image_caption"] if existing else ""),
    )
    if upload:
        image_path = question_images.save_image(upload)
    return image_path, alt, caption


@admin.route("/admin/passages/new", methods=["GET", "POST"])
@role_required("admin", "examiner")
def passage_new():
    if request.method == "POST":
        track = request.form.get("track", "")
        subject = request.form.get("subject", "")
        title = request.form.get("title", "").strip()
        if not _track_subject_valid(track, subject) or not title:
            return _passage_form(error="Choose a valid track and subject and enter a title.")
        try:
            image_values = _passage_image_values()
        except ValueError as exc:
            return _passage_form(error=str(exc))
        db = get_db()
        db.execute(
            """INSERT INTO passages(track,subject,passage_key,title,body_html,source_note,created_by,created_at,
                                    image_path,image_alt,image_caption)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (
                track, subject, request.form.get("passage_key", "").strip()[:100] or None,
                title[:180], sanitize_html(request.form.get("body_html", "")),
                sanitize_html(request.form.get("source_note", "")), session["user_id"], utcnow(),
                *image_values,
            ),
        )
        db.commit()
        flash("Passage created.", "success")
        return redirect(url_for("admin.passages_list"))
    return _passage_form()


@admin.route("/admin/passages/<int:passage_id>/edit", methods=["GET", "POST"])
@role_required("admin", "examiner")
def passage_edit(passage_id):
    db = get_db()
    passage = db.execute("SELECT * FROM passages WHERE id=?", (passage_id,)).fetchone()
    if not passage:
        abort(404)
    if request.method == "POST":
        track = request.form.get("track", "")
        subject = request.form.get("subject", "")
        title = request.form.get("title", "").strip()
        if not _track_subject_valid(track, subject) or not title:
            return _passage_form(passage, "Choose a valid track and subject and enter a title.")
        try:
            image_values = _passage_image_values(passage)
        except ValueError as exc:
            return _passage_form(passage, str(exc))
        db.execute(
            """UPDATE passages SET track=?,subject=?,passage_key=?,title=?,body_html=?,source_note=?,
               image_path=?,image_alt=?,image_caption=?
               WHERE id=?""",
            (
                track, subject, request.form.get("passage_key", "").strip()[:100] or None,
                title[:180], sanitize_html(request.form.get("body_html", "")),
                sanitize_html(request.form.get("source_note", "")), *image_values, passage_id,
            ),
        )
        db.commit()
        if passage["image_path"] and passage["image_path"] != image_values[0]:
            _delete_image_if_unreferenced(passage["image_path"])
        flash("Passage updated.", "success")
        return redirect(url_for("admin.passages_list"))
    return _passage_form(passage)


@admin.post("/admin/passages/<int:passage_id>/delete")
@role_required("admin", "examiner")
def passage_delete(passage_id):
    db = get_db()
    refs = db.execute("SELECT COUNT(*) FROM questions WHERE passage_id=?", (passage_id,)).fetchone()[0]
    if refs:
        flash(f"This passage is used by {refs} question(s); unlink it from those questions before deleting.", "warning")
    else:
        old = db.execute("SELECT image_path FROM passages WHERE id=?", (passage_id,)).fetchone()
        db.execute("DELETE FROM passages WHERE id=?", (passage_id,))
        db.commit()
        if old and old["image_path"]:
            _delete_image_if_unreferenced(old["image_path"])
        flash("Passage deleted.", "success")
    return redirect(url_for("admin.passages_list"))


@admin.get("/admin/flags")
@role_required("admin", "examiner")
def flags_list():
    status = request.args.get("status", "")
    reason = request.args.get("reason", "").strip()[:80]
    clauses, params = [], []
    if status in FLAG_STATUSES:
        clauses.append("f.status=?")
        params.append(status)
    else:
        status = ""
    if reason:
        clauses.append("f.reason=?")
        params.append(reason)
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    rows = get_db().execute(
        f"""SELECT f.*,q.track,q.subject,q.question_type,q.stem_html,
                   reporter.email AS reporter_email,ea.id AS exam_attempt_id
            FROM question_flags f JOIN questions q ON q.id=f.question_id
            JOIN users reporter ON reporter.id=f.reported_by
            LEFT JOIN exam_attempts ea ON ea.id=f.attempt_id
            {where} ORDER BY CASE f.status WHEN 'open' THEN 0 WHEN 'reviewing' THEN 1 ELSE 2 END,
                         f.created_at DESC""",
        params,
    ).fetchall()
    reasons = [
        row["reason"] for row in get_db().execute(
            "SELECT DISTINCT reason FROM question_flags WHERE reason IS NOT NULL ORDER BY reason"
        ).fetchall()
    ]
    return _render_portal(
        "admin/flags.html", "QA question flags", "/admin/flags",
        flags=rows, status=status, reason=reason, reasons=reasons,
        statuses=sorted(FLAG_STATUSES),
    )


@admin.post("/admin/flags/<int:flag_id>")
@role_required("admin", "examiner")
def flag_update(flag_id):
    db = get_db()
    flag = db.execute("SELECT id FROM question_flags WHERE id=?", (flag_id,)).fetchone()
    if not flag:
        abort(404)
    status = request.form.get("status", "")
    if status not in FLAG_STATUSES:
        abort(400)
    resolved_at = utcnow() if status in {"resolved", "dismissed"} else None
    resolved_by = session["user_id"] if resolved_at else None
    db.execute(
        """UPDATE question_flags SET status=?,admin_resolution_note=?,resolved_by=?,resolved_at=?
           WHERE id=?""",
        (
            status, sanitize_html(request.form.get("admin_resolution_note", "")),
            resolved_by, resolved_at, flag_id,
        ),
    )
    db.commit()
    flash("QA flag updated.", "success")
    return redirect(url_for("admin.flags_list"))


@admin.get("/admin/resources")
@role_required("admin", "examiner")
def resources_list():
    resources = get_db().execute(
        "SELECT * FROM study_resources ORDER BY track,subject,title,id"
    ).fetchall()
    flashcards = get_db().execute(
        "SELECT * FROM flashcards ORDER BY track,subject,subtopic,id"
    ).fetchall()
    return _render_portal(
        "admin/resources.html", "Flashcards & study resources", "/admin/resources",
        resources=resources, flashcards=flashcards,
        subjects_by_track=config.TRACK_SUBJECT_PRESETS,
    )


def _resource_form(existing=None, error=None):
    values = dict(existing) if existing else {
        "track": "teas7", "subject": "", "title": "", "resource_type": "article",
        "file_path": "", "is_free": 1, "is_published": 0,
    }
    if request.method == "POST":
        values.update(request.form)
    return _render_portal(
        "admin/resource_form.html", "Edit study resource" if existing else "Create study resource",
        f"/admin/resources/{existing['id']}/edit" if existing else "/admin/resources/new",
        resource=existing, values=values, error=error,
    )


def _save_resource(existing=None):
    track, subject = request.form.get("track", ""), request.form.get("subject", "")
    title = request.form.get("title", "").strip()
    resource_type = request.form.get("resource_type", "").strip()[:40]
    file_path = request.form.get("file_path", "").strip()[:500]
    if track not in TRACKS or (subject and not _track_subject_valid(track, subject)) or not title:
        raise ValueError("Choose a valid track and enter a resource title.")
    if file_path and not file_path.startswith(("/", "https://", "http://")):
        raise ValueError("Resource links must be site paths or HTTP(S) URLs.")
    values = (
        track, subject or None, title[:180], resource_type or None, file_path or None,
        int(request.form.get("is_free") == "1"),
        int(request.form.get("is_published") == "1"),
    )
    db = get_db()
    if existing:
        db.execute(
            """UPDATE study_resources SET track=?,subject=?,title=?,resource_type=?,file_path=?,
               is_free=?,is_published=? WHERE id=?""",
            (*values, existing["id"]),
        )
    else:
        db.execute(
            """INSERT INTO study_resources
               (track,subject,title,resource_type,file_path,is_free,is_published,created_by,created_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (*values, session["user_id"], utcnow()),
        )
    db.commit()


@admin.route("/admin/resources/new", methods=["GET", "POST"])
@role_required("admin", "examiner")
def resource_new():
    if request.method == "POST":
        try:
            _save_resource()
            flash("Study resource created.", "success")
            return redirect(url_for("admin.resources_list"))
        except ValueError as exc:
            return _resource_form(error=str(exc))
    return _resource_form()


@admin.route("/admin/resources/<int:resource_id>/edit", methods=["GET", "POST"])
@role_required("admin", "examiner")
def resource_edit(resource_id):
    db = get_db()
    resource = db.execute("SELECT * FROM study_resources WHERE id=?", (resource_id,)).fetchone()
    if not resource:
        abort(404)
    if request.method == "POST":
        try:
            _save_resource(resource)
            flash("Study resource updated.", "success")
            return redirect(url_for("admin.resources_list"))
        except ValueError as exc:
            return _resource_form(resource, str(exc))
    return _resource_form(resource)


@admin.post("/admin/resources/<int:resource_id>/delete")
@role_required("admin", "examiner")
def resource_delete(resource_id):
    db = get_db()
    db.execute("DELETE FROM study_resources WHERE id=?", (resource_id,))
    db.commit()
    flash("Study resource deleted.", "success")
    return redirect(url_for("admin.resources_list"))


def _flashcard_form(existing=None, error=None):
    values = dict(existing) if existing else {
        "track": "teas7", "subject": "", "subtopic": "",
        "front_html": "", "back_html": "", "mnemonic": "", "is_published": 0,
    }
    if request.method == "POST":
        values.update(request.form)
    return _render_portal(
        "admin/flashcard_form.html", "Edit flashcard" if existing else "Create flashcard",
        f"/admin/resources/flashcards/{existing['id']}/edit" if existing else "/admin/resources/flashcards/new",
        flashcard=existing, values=values, error=error,
    )


def _save_flashcard(existing=None):
    track, subject = request.form.get("track", ""), request.form.get("subject", "")
    front, back = request.form.get("front_html", ""), request.form.get("back_html", "")
    if track not in TRACKS or (subject and not _track_subject_valid(track, subject)) or not front.strip() or not back.strip():
        raise ValueError("Choose a valid track and provide both sides of the flashcard.")
    values = (
        track, subject or None, request.form.get("subtopic", "").strip()[:120] or None,
        sanitize_html(front), sanitize_html(back),
        sanitize_html(request.form.get("mnemonic", "")),
        int(request.form.get("is_published") == "1"),
    )
    db = get_db()
    if existing:
        db.execute(
            """UPDATE flashcards SET track=?,subject=?,subtopic=?,front_html=?,back_html=?,
               mnemonic=?,is_published=? WHERE id=?""",
            (*values, existing["id"]),
        )
    else:
        db.execute(
            """INSERT INTO flashcards
               (track,subject,subtopic,front_html,back_html,mnemonic,is_published,created_by,created_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (*values, session["user_id"], utcnow()),
        )
    db.commit()


@admin.route("/admin/resources/flashcards/new", methods=["GET", "POST"])
@role_required("admin", "examiner")
def flashcard_new():
    if request.method == "POST":
        try:
            _save_flashcard()
            flash("Flashcard created.", "success")
            return redirect(url_for("admin.resources_list"))
        except ValueError as exc:
            return _flashcard_form(error=str(exc))
    return _flashcard_form()


@admin.route("/admin/resources/flashcards/<int:flashcard_id>/edit", methods=["GET", "POST"])
@role_required("admin", "examiner")
def flashcard_edit(flashcard_id):
    db = get_db()
    card = db.execute("SELECT * FROM flashcards WHERE id=?", (flashcard_id,)).fetchone()
    if not card:
        abort(404)
    if request.method == "POST":
        try:
            _save_flashcard(card)
            flash("Flashcard updated.", "success")
            return redirect(url_for("admin.resources_list"))
        except ValueError as exc:
            return _flashcard_form(card, str(exc))
    return _flashcard_form(card)


@admin.post("/admin/resources/flashcards/<int:flashcard_id>/delete")
@role_required("admin", "examiner")
def flashcard_delete(flashcard_id):
    get_db().execute("DELETE FROM flashcards WHERE id=?", (flashcard_id,))
    get_db().commit()
    flash("Flashcard deleted.", "success")
    return redirect(url_for("admin.resources_list"))


@admin.get("/admin/audit")
@role_required("admin")
def audit_log():
    rows = get_db().execute(
        """SELECT l.id,l.action,l.target_type,l.target_id,l.details,l.created_at,
                  u.full_name,u.email
           FROM admin_audit_log l LEFT JOIN users u ON u.id=l.actor_user_id
           ORDER BY l.created_at DESC,l.id DESC LIMIT 500"""
    ).fetchall()
    return _render_portal(
        "admin/audit.html", "Admin audit log", "/admin/audit", rows=rows,
    )


@admin.get("/admin/users")
@role_required("admin")
def users_list():
    keyword = request.args.get("q", "").strip()[:100]
    role = request.args.get("role", "")
    active = request.args.get("active", "")
    filter_name = request.args.get("filter", "")
    clauses, params = [], []
    if keyword:
        clauses.append("(email LIKE ? OR full_name LIKE ?)")
        params.extend([f"%{keyword}%"] * 2)
    if role in {"student", "examiner", "admin"}:
        clauses.append("role=?")
        params.append(role)
    else:
        role = ""
    if active in {"0", "1"}:
        clauses.append("is_active=?")
        params.append(int(active))
    else:
        active = ""
    now = datetime.now(timezone.utc)
    if filter_name == "free":
        clauses.append("plan_tier='free'")
    elif filter_name == "paid":
        clauses.append("plan_tier='paid'")
    elif filter_name == "expiring":
        clauses.append("plan_tier='paid' AND access_expires_at IS NOT NULL")
        clauses.append("access_expires_at <= ?")
        params.append((now + timedelta(days=7)).isoformat())
    elif filter_name == "inactive":
        clauses.append("(last_active_at IS NULL OR last_active_at <= ?)")
        params.append((now - timedelta(days=14)).isoformat())
    elif filter_name == "exam_month":
        clauses.append("target_exam_date >= ? AND target_exam_date < ?")
        params.append(now.replace(day=1).date().isoformat())
        next_month = (now.replace(day=28) + timedelta(days=4)).replace(day=1)
        params.append(next_month.date().isoformat())
    else:
        filter_name = ""
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    users = get_db().execute(
        f"""SELECT id,email,full_name,role,primary_track,plan_tier,access_expires_at,
                   is_active,created_at,last_login_at,last_active_at,referral_source,
                   signup_device_type FROM users{where}
            ORDER BY created_at DESC,id DESC LIMIT 200""",
        params,
    ).fetchall()
    return _render_portal(
        "admin/users.html", "Users & students", "/admin/users",
        users=users, keyword=keyword, selected_role=role, active=active,
        selected_filter=filter_name,
    )


@admin.get("/admin/users/<int:user_id>")
@role_required("admin")
def user_detail(user_id):
    db = get_db()
    user = db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    if not user:
        abort(404)
    try:
        access = json.loads(user["active_track_access_json"] or "[]")
        goals_subjects = json.loads(user["hesi_selected_subjects_json"] or "[]")
        recent_locations = json.loads(user["recent_login_locations_json"] or "[]")
    except json.JSONDecodeError:
        abort(500)
    if not isinstance(access, list):
        access = []
    if not isinstance(goals_subjects, list):
        goals_subjects = []
    if not isinstance(recent_locations, list):
        recent_locations = []
    attempts = db.execute(
        """SELECT ea.id,ea.status,ea.track,ea.started_at,ea.submitted_at,ea.score_pct,e.title
           FROM exam_attempts ea JOIN exams e ON e.id=ea.exam_id
           WHERE ea.user_id=? ORDER BY ea.started_at DESC LIMIT 50""",
        (user_id,),
    ).fetchall()
    abandoned = db.execute(
        """SELECT ea.id,ea.started_at,e.title,ea.mode,ea.total_questions,
                  COALESCE(MAX(sa.answered_at),ea.started_at) AS last_activity_at,
                  MAX(eq.question_order) AS last_question_number
           FROM exam_attempts ea
           JOIN exams e ON e.id=ea.exam_id
           LEFT JOIN student_answers sa ON sa.attempt_id=ea.id
           LEFT JOIN exam_questions eq ON eq.exam_id=ea.exam_id AND eq.question_id=sa.question_id
           WHERE ea.user_id=? AND ea.status='in_progress'
           GROUP BY ea.id ORDER BY ea.started_at DESC""",
        (user_id,),
    ).fetchall()
    missed_due = db.execute(
        """SELECT COUNT(*) AS count FROM missed_queue
           WHERE user_id=? AND is_mastered=0
             AND (next_review_at IS NULL OR next_review_at <= ?)""",
        (user_id, utcnow()),
    ).fetchone()["count"]
    missed_total = db.execute(
        "SELECT COUNT(*) AS count FROM missed_queue WHERE user_id=?",
        (user_id,),
    ).fetchone()["count"]
    payments = db.execute(
        """SELECT id,reference,channel,provider,track,plan_name,amount_minor,currency,
                  access_days,status,created_at,refund_status,refund_note
           FROM payments WHERE user_id=? ORDER BY created_at DESC,id DESC""",
        (user_id,),
    ).fetchall()
    notes = db.execute(
        """SELECT n.id,n.note,n.created_at,u.full_name,u.email
           FROM admin_notes n JOIN users u ON u.id=n.admin_user_id
           WHERE n.user_id=? ORDER BY n.created_at DESC,n.id DESC""",
        (user_id,),
    ).fetchall()
    compact_audit = db.execute(
        """SELECT l.id,l.action,l.details,l.created_at,u.full_name,u.email
           FROM admin_audit_log l LEFT JOIN users u ON u.id=l.actor_user_id
           WHERE l.target_type='user' AND l.target_id=? ORDER BY l.created_at DESC LIMIT 20""",
        (str(user_id),),
    ).fetchall()
    flags = db.execute(
        """SELECT f.id,f.question_id,f.status,f.reason,f.created_at,f.reported_by,
                  ea.user_id AS attempt_user_id
           FROM question_flags f LEFT JOIN exam_attempts ea ON ea.id=f.attempt_id
           WHERE f.reported_by=? OR ea.user_id=? ORDER BY f.created_at DESC""",
        (user_id, user_id),
    ).fetchall()
    support = db.execute(
        "SELECT * FROM support_messages WHERE lower(email)=lower(?) ORDER BY created_at DESC",
        (user["email"],),
    ).fetchall()
    inviter = db.execute(
        "SELECT id,full_name,email,referral_code FROM users WHERE id=?",
        (user["referred_by_user_id"],),
    ).fetchone() if user["referred_by_user_id"] else None
    invited = db.execute(
        """SELECT u.id,u.full_name,u.email,u.created_at,r.status,r.bonus_days_awarded,r.rewarded_at
           FROM referrals r JOIN users u ON u.id=r.referred_user_id
           WHERE r.referrer_user_id=? ORDER BY r.created_at DESC""",
        (user_id,),
    ).fetchall()
    referral_row = db.execute(
        "SELECT * FROM referrals WHERE referred_user_id=?",
        (user_id,),
    ).fetchone()
    outcomes = db.execute(
        "SELECT * FROM student_outcomes WHERE user_id=? ORDER BY created_at DESC",
        (user_id,),
    ).fetchall()
    readiness = {"numeric_estimate": None, "band": "Insufficient Data"}
    track = user["primary_track"] or "teas7"
    try:
        readiness = get_student_analytics(db, user_id, track)["readiness"]
    except Exception:
        readiness = {"numeric_estimate": None, "band": "Insufficient Data"}
    first_free_before_paid = None
    if user["plan_tier"] == "paid":
        first_paid = db.execute(
            "SELECT created_at FROM payments WHERE user_id=? AND status='success' ORDER BY created_at,id LIMIT 1",
            (user_id,),
        ).fetchone()
        if first_paid:
            first_free = db.execute(
                """SELECT ea.submitted_at FROM exam_attempts ea
                   JOIN exams e ON e.id=ea.exam_id
                   WHERE ea.user_id=? AND ea.status IN ('submitted','expired')
                     AND e.is_free=1 AND ea.submitted_at IS NOT NULL
                     AND ea.submitted_at < ? ORDER BY ea.submitted_at LIMIT 1""",
                (user_id, first_paid["created_at"]),
            ).fetchone()
            first_free_before_paid = bool(first_free)
    try:
        kick_count = int(user["single_session_kick_count"] or 0)
    except (TypeError, ValueError):
        kick_count = 0
    return _render_portal(
        "admin/user_detail.html", "Student profile", f"/admin/users/{user_id}",
        user=user, access=access, goal_subjects=goals_subjects, attempts=attempts,
        abandoned=abandoned, missed_due=missed_due, missed_total=missed_total,
        readiness=readiness, payments=payments, notes=notes, compact_audit=compact_audit,
        flags=flags, support=support, inviter=inviter, invited=invited,
        referral_row=referral_row, outcomes=outcomes, recent_locations=recent_locations,
        kick_count=kick_count, first_free_before_paid=first_free_before_paid,
        tracks=sorted(TRACKS),
    )


@admin.post("/admin/users/<int:user_id>/active")
@role_required("admin")
def user_active_toggle(user_id):
    value = request.form.get("is_active")
    if value not in {"0", "1"}:
        abort(400)
    reason = request.form.get("reason", "").strip()[:500]
    db = get_db()
    cursor = db.execute(
        """UPDATE users SET is_active=?,active_session_token=CASE WHEN ?=0
           THEN NULL ELSE active_session_token END WHERE id=?""",
        (int(value), int(value), user_id),
    )
    if not cursor.rowcount:
        abort(404)
    _audit(db, "reactivate" if value == "1" else "suspend", "user", user_id, {"reason": reason})
    db.commit()
    flash("User access updated.", "success")
    return redirect(url_for("admin.user_detail", user_id=user_id))


@admin.post("/admin/users/<int:user_id>/force-logout")
@admin.post("/admin/users/<int:user_id>/force_logout")
@role_required("admin")
def user_force_logout(user_id):
    db = get_db()
    user = db.execute("SELECT id FROM users WHERE id=?", (user_id,)).fetchone()
    if not user:
        abort(404)
    reason = request.form.get("reason", "").strip()[:500] or "Admin force logout"
    db.execute("UPDATE users SET active_session_token=NULL WHERE id=?", (user_id,))
    db.execute(
        """INSERT INTO login_security_events
           (user_id,event_type,details,created_at) VALUES (?,?,?,?)""",
        (user_id, "admin_force_logout", reason, utcnow()),
    )
    _audit(db, "force_logout", "user", user_id, {"reason": reason})
    db.commit()
    flash("The user's active session was invalidated.", "success")
    return redirect(url_for("admin.user_detail", user_id=user_id))


@admin.post("/admin/users/<int:user_id>/notes")
@role_required("admin")
def user_add_note(user_id):
    note = request.form.get("note", "").strip()[:5000]
    if not note:
        flash("Enter an internal note.", "error")
        return redirect(url_for("admin.user_detail", user_id=user_id))
    db = get_db()
    if not db.execute("SELECT id FROM users WHERE id=?", (user_id,)).fetchone():
        abort(404)
    db.execute(
        "INSERT INTO admin_notes(user_id,admin_user_id,note,created_at) VALUES (?,?,?,?)",
        (user_id, session["user_id"], note, utcnow()),
    )
    _audit(db, "add_admin_note", "user", user_id, {"note_length": len(note)})
    db.commit()
    flash("Internal note added.", "success")
    return redirect(url_for("admin.user_detail", user_id=user_id))


@admin.post("/admin/users/<int:user_id>/payments/<int:payment_id>/marker")
@role_required("admin")
def payment_marker(user_id, payment_id):
    status = request.form.get("refund_status", "")
    if status not in {"none", "refund_requested", "refunded", "disputed"}:
        abort(400)
    note = request.form.get("refund_note", "").strip()[:5000]
    db = get_db()
    row = db.execute(
        "SELECT id,status FROM payments WHERE id=? AND user_id=?",
        (payment_id, user_id),
    ).fetchone()
    if not row:
        abort(404)
    db.execute(
        """UPDATE payments SET refund_status=?,refund_note=?,refunded_at=?,
           refunded_by=? WHERE id=?""",
        (status, note, utcnow() if status in {"refunded", "refund_requested", "disputed"} else None,
         session["user_id"], payment_id),
    )
    _audit(db, f"payment_{status}", "payment", payment_id,
           {"user_id": user_id, "status": status, "note": note})
    db.commit()
    flash("Payment marker updated.", "success")
    return redirect(url_for("admin.user_detail", user_id=user_id))


@admin.post("/admin/users/<int:user_id>/access")
@role_required("admin")
def user_track_access(user_id):
    db = get_db()
    user = db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    if not user:
        abort(404)
    try:
        access = json.loads(user["active_track_access_json"] or "[]")
    except json.JSONDecodeError:
        abort(500)
    if not isinstance(access, list):
        abort(500)
    track = request.form.get("track", "")
    action = request.form.get("action", "")
    reason = request.form.get("reason", "").strip()[:500]
    if track not in TRACKS or action not in {"grant", "revoke", "extend"}:
        abort(400)
    reason_was_submitted = "reason" in request.form
    if action in {"extend", "revoke"} and reason_was_submitted and not reason:
        flash("A short reason is required.", "error")
        return redirect(url_for("admin.user_detail", user_id=user_id))
    if action == "extend":
        days = int(request.form.get("days", "0"))
        if days not in {7, 30}:
            abort(400)
        now = datetime.now(timezone.utc)
        existing = None
        for item in access:
            if isinstance(item, dict) and item.get("track") == track:
                try:
                    existing = datetime.fromisoformat(item["expires_at"])
                    if existing.tzinfo is None:
                        existing = existing.replace(tzinfo=timezone.utc)
                except (KeyError, TypeError, ValueError):
                    existing = None
                break
        expires = max(now, existing or now) + timedelta(days=days)
        access = [
            item for item in access
            if not (isinstance(item, dict) and item.get("track") == track)
            and item != track
        ]
        access.append({
            "track": track,
            "expires_at": expires.isoformat(),
            "granted_by": session["user_id"],
            "granted_at": utcnow(),
        })
        db.execute(
            "UPDATE users SET active_track_access_json=?,plan_tier='paid' WHERE id=?",
            (json.dumps(access, ensure_ascii=False), user_id),
        )
        _audit(db, f"extend_{days}_days", "user", user_id,
               {"track": track, "days": days, "reason": reason})
        db.commit()
        flash(f"{track} access extended by {days} days.", "success")
        return redirect(url_for("admin.user_detail", user_id=user_id))
    access = [
        item for item in access
        if not (isinstance(item, dict) and item.get("track") == track)
        and item != track
    ]
    if action == "grant":
        expiry = request.form.get("expires_at", "").strip()
        try:
            expires = datetime.strptime(expiry, "%Y-%m-%d").replace(
                hour=23, minute=59, second=59, tzinfo=timezone.utc
            )
        except ValueError:
            flash("Choose a valid access expiry date.", "error")
            return redirect(url_for("admin.user_detail", user_id=user_id))
        access.append({
            "track": track,
            "expires_at": expires.isoformat(),
            "granted_by": session["user_id"],
            "granted_at": utcnow(),
        })
        _audit(db, "manual_unlock", "user", user_id,
               {"track": track, "expires_at": expires.isoformat(), "reason": reason})
    else:
        _audit(db, "revoke_access", "user", user_id, {"track": track, "reason": reason})
    db.execute(
        "UPDATE users SET active_track_access_json=? WHERE id=?",
        (json.dumps(access, ensure_ascii=False), user_id),
    )
    db.commit()
    flash(f"{track} access {'granted' if action == 'grant' else 'revoked'}.", "success")
    return redirect(url_for("admin.user_detail", user_id=user_id))


@admin.route("/admin/users/new-examiner", methods=["GET", "POST"])
@role_required("admin")
def examiner_new():
    error = None
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        name = request.form.get("full_name", "").strip()[:100]
        password = request.form.get("password", "")
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) or len(email) > 254:
            error = "Enter a valid email address."
        elif len(password) < 12:
            error = "Staff passwords must contain at least 12 characters."
        elif len(password.encode("utf-8")) > 72:
            error = "Passwords must be no more than 72 UTF-8 bytes."
        elif get_db().execute("SELECT id FROM users WHERE email=?", (email,)).fetchone():
            error = "An account with that email already exists."
        else:
            db = get_db()
            try:
                db.execute(
                    """INSERT INTO users(email,password_hash,full_name,role,created_at)
                       VALUES (?,?,?,'examiner',?)""",
                    (
                        email, bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode(),
                        name or None, utcnow(),
                    ),
                )
                db.commit()
            except sqlite3.IntegrityError:
                db.rollback()
                error = "An account with that email already exists."
            if not error:
                flash("Examiner account created.", "success")
                return redirect(url_for("admin.users_list", role="examiner"))
    return _render_portal(
        "admin/examiner_form.html", "Create examiner account", "/admin/users/new-examiner",
        error=error,
    )


@admin.post("/admin/users/<int:user_id>/reset-password")
@role_required("admin")
def user_password_reset(user_id):
    password = request.form.get("password", "")
    user = get_db().execute("SELECT role FROM users WHERE id=?", (user_id,)).fetchone()
    if not user:
        abort(404)
    minimum = 12 if user["role"] in {"admin", "examiner"} else 8
    if len(password) < minimum or len(password.encode("utf-8")) > 72:
        flash(f"Password must be {minimum} or more characters and no more than 72 UTF-8 bytes.", "error")
        return redirect(url_for("admin.user_detail", user_id=user_id))
    db = get_db()
    db.execute(
        "UPDATE users SET password_hash=?,active_session_token=NULL WHERE id=?",
        (bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode(), user_id),
    )
    _audit(db, "admin_password_reset", "user", user_id, {"sessions_invalidated": True})
    db.commit()
    flash("Password reset; existing sessions have been invalidated.", "success")
    return redirect(url_for("admin.user_detail", user_id=user_id))


@admin.get("/admin/support")
@role_required("admin")
def support_inbox():
    status = request.args.get("status", "")
    show_spam = request.args.get("show_spam") == "1"
    clauses, params = [], []
    if status in {"new", "replied", "closed"}:
        clauses.append("status=?")
        params.append(status)
    else:
        status = ""
    if not show_spam:
        clauses.append("honeypot_triggered=0")
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    messages = get_db().execute(
        f"SELECT * FROM support_messages{where} ORDER BY created_at DESC,id DESC LIMIT 300",
        params,
    ).fetchall()
    return _render_portal(
        "admin/support.html", "Support inbox", "/admin/support",
        messages=messages, status=status, show_spam=show_spam,
    )


@admin.post("/admin/support/<int:message_id>")
@role_required("admin")
def support_update(message_id):
    status = request.form.get("status", "")
    if status not in {"new", "replied", "closed"}:
        abort(400)
    db = get_db()
    if not db.execute("SELECT id FROM support_messages WHERE id=?", (message_id,)).fetchone():
        abort(404)
    db.execute(
        "UPDATE support_messages SET status=?,admin_note=? WHERE id=?",
        (status, sanitize_html(request.form.get("admin_note", "")), message_id),
    )
    db.commit()
    flash("Support message updated.", "success")
    return redirect(url_for("admin.support_inbox", show_spam=request.args.get("show_spam", "")))


@admin.post("/admin/support/<int:message_id>/delete-spam")
@role_required("admin")
def support_delete_spam(message_id):
    db = get_db()
    message = db.execute(
        "SELECT honeypot_triggered FROM support_messages WHERE id=?", (message_id,)
    ).fetchone()
    if not message:
        abort(404)
    if message["honeypot_triggered"] != 1:
        abort(400)
    db.execute("DELETE FROM support_messages WHERE id=?", (message_id,))
    db.commit()
    flash("Spam message deleted.", "success")
    return redirect(url_for("admin.support_inbox", show_spam="1"))


@admin.get("/admin/reviews")
@role_required("admin")
def reviews_moderation():
    status = request.args.get("status", "")
    track = request.args.get("track", "")
    clauses, params = [], []
    if status in {"pending", "approved", "rejected"}:
        clauses.append("r.status=?")
        params.append(status)
    else:
        status = ""
    if track in TRACKS:
        clauses.append("r.track=?")
        params.append(track)
    else:
        track = ""
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    reviews = get_db().execute(
        f"""SELECT r.*,u.email FROM student_reviews r JOIN users u ON u.id=r.user_id
            {where} ORDER BY CASE r.status WHEN 'pending' THEN 0 ELSE 1 END,r.created_at DESC""",
        params,
    ).fetchall()
    return _render_portal(
        "admin/reviews.html", "Review moderation", "/admin/reviews",
        reviews=reviews, status=status, track=track, tracks=TRACKS,
    )


@admin.post("/admin/reviews/<int:review_id>")
@role_required("admin")
def review_moderate(review_id):
    action = request.form.get("action", "")
    if action not in {"approve", "reject", "delete"}:
        abort(400)
    db = get_db()
    review = db.execute("SELECT id FROM student_reviews WHERE id=?", (review_id,)).fetchone()
    if not review:
        abort(404)
    if action == "delete":
        db.execute("DELETE FROM student_reviews WHERE id=?", (review_id,))
    elif action == "approve":
        db.execute(
            "UPDATE student_reviews SET status='approved',approved_at=? WHERE id=?",
            (utcnow(), review_id),
        )
    else:
        db.execute(
            "UPDATE student_reviews SET status='rejected',approved_at=NULL WHERE id=?",
            (review_id,),
        )
    db.commit()
    labels = {"approve": "approved", "reject": "rejected", "delete": "deleted"}
    flash(f"Review {labels[action]}.", "success")
    return redirect(url_for("admin.reviews_moderation"))


@admin.get("/admin/announcements")
@role_required("admin")
def announcements_list():
    rows = get_db().execute(
        "SELECT * FROM announcements ORDER BY is_active DESC,created_at DESC,id DESC"
    ).fetchall()
    return _render_portal(
        "admin/announcements.html", "Announcements", "/admin/announcements",
        announcements=rows,
    )


def _announcement_form(existing=None, error=None):
    values = dict(existing) if existing else {
        "track": "all", "title": "", "body_html": "", "is_active": 1,
        "starts_at": "", "ends_at": "",
    }
    if request.method == "POST":
        values.update(request.form)
    return _render_portal(
        "admin/announcement_form.html",
        "Edit announcement" if existing else "Create announcement",
        f"/admin/announcements/{existing['id']}/edit" if existing else "/admin/announcements/new",
        announcement=existing, values=values, error=error,
    )


def _save_announcement(existing=None):
    track = request.form.get("track", "")
    title = request.form.get("title", "").strip()
    if track not in {"all", *TRACKS} or not title:
        raise ValueError("Choose a track and enter an announcement title.")
    starts = request.form.get("starts_at", "").strip() or None
    ends = request.form.get("ends_at", "").strip() or None
    for value in (starts, ends):
        if value:
            try:
                datetime.fromisoformat(value)
            except ValueError:
                raise ValueError("Announcement dates must be valid ISO date/time values.")
    values = (
        track, title[:180], sanitize_html(request.form.get("body_html", "")),
        int(request.form.get("is_active") == "1"), starts, ends,
    )
    db = get_db()
    if existing:
        db.execute(
            """UPDATE announcements SET track=?,title=?,body_html=?,is_active=?,
               starts_at=?,ends_at=? WHERE id=?""",
            (*values, existing["id"]),
        )
    else:
        db.execute(
            """INSERT INTO announcements
               (track,title,body_html,is_active,starts_at,ends_at,created_by,created_at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (*values, session["user_id"], utcnow()),
        )
    db.commit()


@admin.route("/admin/announcements/new", methods=["GET", "POST"])
@role_required("admin")
def announcement_new():
    if request.method == "POST":
        try:
            _save_announcement()
            flash("Announcement created.", "success")
            return redirect(url_for("admin.announcements_list"))
        except ValueError as exc:
            return _announcement_form(error=str(exc))
    return _announcement_form()


@admin.route("/admin/announcements/<int:announcement_id>/edit", methods=["GET", "POST"])
@role_required("admin")
def announcement_edit(announcement_id):
    db = get_db()
    announcement = db.execute("SELECT * FROM announcements WHERE id=?", (announcement_id,)).fetchone()
    if not announcement:
        abort(404)
    if request.method == "POST":
        try:
            _save_announcement(announcement)
            flash("Announcement updated.", "success")
            return redirect(url_for("admin.announcements_list"))
        except ValueError as exc:
            return _announcement_form(announcement, str(exc))
    return _announcement_form(announcement)


@admin.post("/admin/announcements/<int:announcement_id>/delete")
@role_required("admin")
def announcement_delete(announcement_id):
    db = get_db()
    db.execute("DELETE FROM announcements WHERE id=?", (announcement_id,))
    db.commit()
    flash("Announcement deleted.", "success")
    return redirect(url_for("admin.announcements_list"))


from routes.admin_free_practice import register_routes as _register_free_practice_routes

_register_free_practice_routes(admin, _render_portal, _audit, _as_int)
