import json
import html
import io
import math
import os
import re
import secrets
import sqlite3
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse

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

import config
import question_images
from analytics import get_student_analytics
from db import get_db, utcnow
from exam_display import (
    answer_text, format_answer, format_datetime, format_duration, group_questions_by_passage,
    ordered_review, render_distractor_notes, render_passage_text, render_rich_text, track_label,
)
from grading import grade_question
from public_free_tests import PUBLIC_TRACKS, public_subject_catalog
from security import is_safe_url, role_required

student = Blueprint("student", __name__)
TRACKS = tuple(config.TRACK_SUBJECT_PRESETS)
PORTAL_ROLES = ("student", "admin", "examiner")
CONFIDENCE_LEVELS = {"low", "medium", "high"}
FLAG_REASONS = {"content_error", "answer_key", "typo", "accessibility", "other"}
EXAM_MODE_LABELS = {
    "tutor": "Tutor mode",
    "timed": "Timed quiz",
    "simulation": "Full simulation",
}


def _now():
    return datetime.now(timezone.utc)


def _parse_datetime(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _decode_json(value, fallback):
    if value in (None, ""):
        return fallback
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return fallback


def _student_user():
    row = get_db().execute(
        "SELECT * FROM users WHERE id=? AND is_active=1", (session["user_id"],)
    ).fetchone()
    if not row:
        abort(401)
    return row


def _active_track_grants(user):
    payload = _decode_json(user["active_track_access_json"], [])
    if not isinstance(payload, list):
        return set()
    active = set()
    now = _now()
    for grant in payload:
        if isinstance(grant, str):
            track, expires = grant, None
        elif isinstance(grant, dict):
            track, expires = grant.get("track"), grant.get("expires_at")
        else:
            continue
        expiry = _parse_datetime(expires)
        if track in TRACKS and (not expires or (expiry and expiry >= now)):
            active.add(track)
    return active


def user_has_track_access(user, track):
    if track not in TRACKS:
        return False
    if user["role"] in {"admin", "examiner"}:
        return True
    if user["primary_track"] == track and user["plan_tier"] == "paid":
        expiry = _parse_datetime(user["access_expires_at"])
        if not user["access_expires_at"] or (expiry and expiry >= _now()):
            return True
    return track in _active_track_grants(user)


def _student_track_state(user):
    grants = _active_track_grants(user)
    dual_track_access = set(TRACKS).issubset(grants)
    selected = session.get("active_student_track")
    if dual_track_access and selected in TRACKS:
        active_track = selected
    else:
        session.pop("active_student_track", None)
        active_track = user["primary_track"]
    if active_track not in TRACKS:
        abort(403)
    return active_track, dual_track_access


def _page_meta(title, path):
    base = config.SITE_CONFIG["canonical_base_url"].rstrip("/") + "/"
    return {
        "page_title": f"{title} | PrepForNursingExams",
        "meta_description": "Personalized nursing entrance exam preparation workspace.",
        "canonical_url": urljoin(base, path.lstrip("/")),
        "og_image_url": urljoin(base, "static/img/og-share.png"),
    }


def _render_portal(template, title, path, user, active_track, dual_track_access, **context):
    context.setdefault("published_sections", _published_sections(active_track))
    return render_template(
        template,
        **_page_meta(title, path),
        current_user=user,
        page_heading=title,
        active_track=active_track,
        dual_track_access=dual_track_access,
        **context,
    )


def _published_sections(track):
    rows = get_db().execute(
        """SELECT 'simulations' AS section,COUNT(*) AS total FROM exams
             WHERE track=? AND is_published=1 AND exam_kind IN ('full_simulation','diagnostic')
           UNION ALL
           SELECT 'flashcards',COUNT(*) FROM flashcards WHERE track=? AND is_published=1
           UNION ALL
           SELECT 'resources',COUNT(*) FROM study_resources WHERE track=? AND is_published=1""",
        (track, track, track),
    ).fetchall()
    return {row["section"]: row["total"] for row in rows}


def _subjects_for(user, track):
    subjects = list(config.TRACK_SUBJECT_PRESETS[track])
    if track != "hesi_a2":
        return subjects
    selected = _decode_json(user["hesi_selected_subjects_json"], [])
    if not isinstance(selected, list):
        selected = []
    chosen = [subject for subject in subjects if subject in selected]
    return chosen or subjects


def _exam_accessible(user, exam):
    if exam["is_published"] and exam["is_free"]:
        return True
    return user_has_track_access(user, exam["track"])


def _wrong_track_response(user, exam, track, dual):
    """Explain a cross-track exam link. Access stays denied with a 403."""
    if exam["track"] not in TRACKS:
        abort(403)
    can_switch = bool(dual) and user["role"] == "student"
    page = _render_portal(
        "student/wrong_track.html", "Different study track", f"/student/exams/{exam['id']}",
        user, track, dual, exam_track=exam["track"], can_switch=can_switch,
    )
    return page, 403


def _track_access_info(user, track):
    if user["role"] in {"admin", "examiner"}:
        return {"unlocked": True, "expires_at": None, "label": "Staff access"}
    if user["primary_track"] == track and user["plan_tier"] == "paid":
        expiry = _parse_datetime(user["access_expires_at"])
        if not user["access_expires_at"] or (expiry and expiry >= _now()):
            return {"unlocked": True, "expires_at": expiry.isoformat() if expiry else None, "label": "Unlocked"}
    grants = _decode_json(user["active_track_access_json"], [])
    for grant in grants if isinstance(grants, list) else []:
        if isinstance(grant, str) and grant == track:
            return {"unlocked": True, "expires_at": None, "label": "Unlocked"}
        if isinstance(grant, dict) and grant.get("track") == track:
            expiry = _parse_datetime(grant.get("expires_at"))
            if not grant.get("expires_at") or (expiry and expiry >= _now()):
                return {"unlocked": True, "expires_at": expiry.isoformat() if expiry else None, "label": "Unlocked"}
    return {"unlocked": False, "expires_at": None, "label": "Free access"}


def _days_left(user):
    try:
        target = date.fromisoformat(user["target_exam_date"])
    except (TypeError, ValueError):
        return None
    return (target - _now().date()).days


def _weak_topics(user_id, track):
    rows = get_db().execute(
        """SELECT q.subject,q.subtopic,COUNT(*) AS misses
           FROM student_answers sa
           JOIN exam_attempts ea ON ea.id=sa.attempt_id
           JOIN questions q ON q.id=sa.question_id
           WHERE ea.user_id=? AND ea.status IN ('submitted','expired')
             AND ea.track=? AND sa.is_correct=0 AND q.subtopic IS NOT NULL AND q.subtopic!=''
           GROUP BY q.subject,q.subtopic ORDER BY misses DESC,q.subject,q.subtopic LIMIT 12""",
        (user_id, track),
    ).fetchall()
    return rows


def _weekly_plan(user, track, weak_topics, completed_attempts):
    subjects = _subjects_for(user, track)
    target_days = _days_left(user)
    target_score = user["target_score_pct"]
    tasks = []
    today = _now().date()
    for index in range(7):
        subject = subjects[index % len(subjects)] if subjects else "Core review"
        day = today + timedelta(days=index)
        if weak_topics:
            topic = weak_topics[index % len(weak_topics)]
            focus = f"{topic['subject']} · {topic['subtopic']}"
            action = "Review a weak subtopic, then complete a focused practice set."
        elif completed_attempts:
            focus = subject
            action = "Complete a subject practice test and review every rationale."
        else:
            focus = subject
            action = "Build your Week 1 foundation with a short lesson and free practice."
        if target_score:
            action += f" Track your progress toward your {target_score:g}% score goal."
        if target_days is not None and 0 <= target_days <= 7 and index == 6:
            action = "Take a calm final review and protect time for rest before exam day."
        tasks.append({
            "date": day.isoformat(),
            "day": day.strftime("%a"),
            "focus": focus,
            "action": action,
        })
    return tasks


def _dashboard_context(user, track):
    db = get_db()
    now = utcnow()
    published_sections = _published_sections(track)
    summary = db.execute(
        """SELECT COUNT(*) AS completed,AVG(score_pct) AS average_score
           FROM exam_attempts WHERE user_id=? AND track=? AND status IN ('submitted','expired')
             AND score_pct IS NOT NULL""",
        (user["id"], track),
    ).fetchone()
    study_seconds = db.execute(
        """SELECT COALESCE(SUM(sa.time_spent_sec),0)
           FROM student_answers sa JOIN exam_attempts ea ON ea.id=sa.attempt_id
           WHERE ea.user_id=? AND ea.track=?""",
        (user["id"], track),
    ).fetchone()[0]
    due_count = db.execute(
        """SELECT COUNT(*) FROM missed_queue
           WHERE user_id=? AND track=? AND is_mastered=0
             AND next_review_at IS NOT NULL AND next_review_at<=?""",
        (user["id"], track, now),
    ).fetchone()[0]
    resume = db.execute(
        """SELECT ea.id,ea.mode,ea.started_at,e.title,e.track
           FROM exam_attempts ea JOIN exams e ON e.id=ea.exam_id
           WHERE ea.user_id=? AND ea.status='in_progress' AND ea.track=?
           ORDER BY ea.started_at DESC LIMIT 1""",
        (user["id"], track),
    ).fetchone()
    announcements = db.execute(
        """SELECT id,title,body_html,starts_at,ends_at FROM announcements
           WHERE is_active=1 AND track IN ('all',?)
             AND (starts_at IS NULL OR starts_at<=?)
             AND (ends_at IS NULL OR ends_at>=?)
           ORDER BY COALESCE(starts_at,created_at) DESC,id DESC""",
        (track, now, now),
    ).fetchall()
    days_left = _days_left(user)
    nudges = []
    if due_count:
        nudges.append({
            "id": f"missed-{date.today().isoformat()}",
            "title": f"{due_count} missed question{'s are' if due_count != 1 else ' is'} due today",
            "body": "Revisit your missed questions while the rationale is still fresh.",
            "href": url_for("student.missed"),
            "action": "Review missed questions",
        })
    if days_left is not None and 0 <= days_left <= 14 and published_sections["simulations"]:
        nudges.append({
            "id": f"countdown-{user['target_exam_date']}",
            "title": f"Your exam is {days_left} day{'s' if days_left != 1 else ''} away",
            "body": "Build confidence with a full simulation and a focused review.",
            "href": url_for("student.simulations"),
            "action": "See simulations",
        })
    elif days_left is not None and 0 <= days_left <= 14:
        nudges.append({
            "id": f"countdown-{user['target_exam_date']}",
            "title": f"Your exam is {days_left} day{'s' if days_left != 1 else ''} away",
            "body": "Review your weekly plan and leave time for rest before exam day.",
            "href": None,
            "action": None,
        })
    for announcement in announcements:
        nudges.append({
            "id": f"announcement-{announcement['id']}",
            "title": announcement["title"],
            "body": announcement["body_html"] or "",
            "href": None,
            "action": None,
        })
    dismissed = session.get("dismissed_student_nudges", [])
    if isinstance(dismissed, list):
        nudges = [nudge for nudge in nudges if nudge["id"] not in dismissed]
    weak_topics = _weak_topics(user["id"], track)
    tasks = _weekly_plan(user, track, weak_topics, summary["completed"])
    return {
        "summary": summary,
        "study_seconds": study_seconds,
        "due_count": due_count,
        "resume_attempt": resume,
        "days_left": days_left,
        "nudges": nudges,
        "weekly_tasks": tasks,
        "weak_topics": weak_topics,
        "active_subjects": _subjects_for(user, track),
        "track_access": _track_access_info(user, track),
        "published_sections": published_sections,
    }


@student.get("/student")
@role_required(*PORTAL_ROLES)
def dashboard():
    user = _student_user()
    track, dual = _student_track_state(user)
    context = _dashboard_context(user, track)
    return _render_portal(
        "student/dashboard.html", "Study dashboard", "/student",
        user, track, dual, **context,
    )


def _personal_study_plan(user, track):
    db = get_db()
    analytics = get_student_analytics(db, user["id"], track)
    subjects = _subjects_for(user, track)
    selected_hesi = _decode_json(user["hesi_selected_subjects_json"], [])
    if not isinstance(selected_hesi, list):
        selected_hesi = []
    hesi_subjects_unselected = (
        track == "hesi_a2"
        and not any(subject in config.TRACK_SUBJECT_PRESETS[track] for subject in selected_hesi)
    )
    subject_positions = {subject: index for index, subject in enumerate(subjects)}
    heatmap = [
        row for row in analytics["heatmap"]
        if row["subject"] in subject_positions and row["accuracy_pct"] is not None
    ]
    heatmap.sort(key=lambda row: (
        row["accuracy_pct"],
        -row["total"],
        subject_positions[row["subject"]],
        row["subtopic"].casefold(),
    ))

    subject_totals = {}
    for row in heatmap:
        summary = subject_totals.setdefault(
            row["subject"], {"subject": row["subject"], "total": 0, "correct": 0}
        )
        summary["total"] += row["total"]
        summary["correct"] += row["correct"]
    subject_priorities = [
        {
            **summary,
            "accuracy_pct": round(summary["correct"] / summary["total"] * 100, 1),
        }
        for summary in subject_totals.values()
    ]
    subject_priorities.sort(key=lambda row: (
        row["accuracy_pct"],
        -row["total"],
        subject_positions[row["subject"]],
    ))
    prioritized_subjects = [
        row["subject"] for row in subject_priorities
    ] + [
        subject for subject in subjects
        if subject not in subject_totals
    ]

    now = utcnow()
    due_rows = db.execute(
        """SELECT mq.subject,q.subtopic,COUNT(*) AS due_count
           FROM missed_queue mq JOIN questions q ON q.id=mq.question_id
           WHERE mq.user_id=? AND mq.track=? AND q.track=? AND mq.is_mastered=0
             AND mq.next_review_at IS NOT NULL AND mq.next_review_at<=?
           GROUP BY mq.subject,q.subtopic
           ORDER BY due_count DESC,mq.subject,q.subtopic""",
        (user["id"], track, track, now),
    ).fetchall()
    due_items = [
        dict(row) for row in due_rows
        if row["subject"] in subject_positions
    ]
    due_count = sum(row["due_count"] for row in due_items)

    exam_rows = db.execute(
        """SELECT e.id,e.track,e.subject,e.title,e.exam_kind,e.duration_minutes,
                  e.is_free,e.is_published,e.ladder_order,
                  COUNT(eq.question_id) AS question_count
           FROM exams e LEFT JOIN exam_questions eq ON eq.exam_id=e.id
           WHERE e.track=? AND e.is_published=1
             AND e.exam_kind IN ('practice_ladder','subject_quiz','free_sample')
           GROUP BY e.id
           ORDER BY CASE e.is_free WHEN 1 THEN 0 ELSE 1 END,
                    e.subject,e.ladder_order,e.title,e.id""",
        (track,),
    ).fetchall()
    exams_by_subject = {}
    for row in exam_rows:
        exam = dict(row)
        if (
            exam["subject"] in subject_positions
            and exam["question_count"] > 0
            and _exam_accessible(user, exam)
        ):
            exam["url"] = url_for("student.exam_instructions", exam_id=exam["id"])
            exams_by_subject.setdefault(exam["subject"], []).append(exam)
    suggested_tests = [
        exams_by_subject[subject][0]
        for subject in prioritized_subjects
        if exams_by_subject.get(subject)
    ]
    suggested_by_subject = {
        exam["subject"]: exam for exam in suggested_tests
    }

    account_diagnostic = None
    if not analytics["submitted_attempts"]:
        subject_placeholders = ",".join("?" for _ in subjects)
        diagnostic_rows = db.execute(
            """SELECT e.id,e.track,e.subject,e.title,e.is_free,e.is_published,
                      COUNT(eq.question_id) AS question_count
               FROM exams e LEFT JOIN exam_questions eq ON eq.exam_id=e.id
               WHERE e.track=? AND e.is_published=1 AND e.exam_kind='diagnostic'
                 AND NOT EXISTS (
                   SELECT 1 FROM exam_questions diagnostic_eq
                   JOIN questions diagnostic_q ON diagnostic_q.id=diagnostic_eq.question_id
                   WHERE diagnostic_eq.exam_id=e.id
                     AND diagnostic_q.subject NOT IN ({})
                 )
               GROUP BY e.id
               ORDER BY CASE e.is_free WHEN 1 THEN 0 ELSE 1 END,e.title,e.id""".format(
                   subject_placeholders
               ),
            (track, *subjects),
        ).fetchall()
        account_diagnostic = next(
            (
                dict(row) for row in diagnostic_rows
                if row["question_count"] > 0
                and (not row["subject"] or row["subject"] in subject_positions)
                and _exam_accessible(user, row)
            ),
            None,
        )
    public_catalog = public_subject_catalog(db, track).get(track, [])
    if track == "hesi_a2" and not hesi_subjects_unselected:
        selected_subjects = set(subjects)
        if any(item["subject"] not in selected_subjects for item in public_catalog):
            public_catalog = []
    public_track_slug = next(
        (slug for slug, value in PUBLIC_TRACKS.items() if value == track),
        None,
    )
    public_diagnostic_url = (
        url_for("public.free_diagnostic", track_slug=public_track_slug)
        if public_catalog and public_track_slug
        else None
    )
    if account_diagnostic:
        start_url = url_for(
            "student.exam_instructions", exam_id=account_diagnostic["id"]
        )
        start_label = "Start your account-based diagnostic"
        start_note = "This signed-in attempt will contribute to your study analytics."
    elif not analytics["submitted_attempts"] and public_diagnostic_url:
        start_url = public_diagnostic_url
        start_label = "Take a free no-account diagnostic"
        start_note = "Public diagnostic results are not attached to your account; signed-in practice updates this plan."
    elif suggested_tests:
        start_url = suggested_tests[0]["url"]
        start_label = "Start your next practice test"
        start_note = "Choose a published test from your active track and selected subjects."
    else:
        start_url = url_for("student.practice")
        start_label = "Browse track-matched practice"
        start_note = "Choose a published practice test for one of your active subjects."

    target_days = _days_left(user)
    if target_days is None:
        pacing_message = "Add a target exam date in Goal & Subjects to see your countdown."
    elif target_days > 0:
        pacing_message = (
            f"Your target exam date is {target_days} days away. "
            "This plan lays out the next seven days; revisit it as your results change."
        )
    elif target_days == 0:
        pacing_message = "Your target exam date is today. Use the plan for a focused final review."
    else:
        pacing_message = (
            "Your target exam date has passed. Keep practicing at your own pace "
            "or update your date in Goal & Subjects."
        )

    tasks = []
    today = _now().date()
    for index in range(7):
        day = today + timedelta(days=index)
        if index == 0 and due_count:
            focus = "Due missed-question review"
            action = f"Review {due_count} question{'s' if due_count != 1 else ''} due today."
            href = url_for("student.missed")
        elif heatmap:
            topic = heatmap[(index - int(bool(due_count))) % len(heatmap)]
            focus = f"{topic['subject']} · {topic['subtopic']}"
            exam = suggested_by_subject.get(topic["subject"])
            action = (
                f"Review this area ({topic['correct']} of {topic['total']} correct), "
                "then complete a focused practice test."
            )
            href = exam["url"] if exam else url_for(
                "student.practice", subject=topic["subject"]
            )
        elif suggested_tests:
            exam = suggested_tests[(index - int(bool(due_count))) % len(suggested_tests)]
            focus = exam["subject"]
            action = f"Complete {exam['title']} and review its explanations."
            href = exam["url"]
        elif public_diagnostic_url and not analytics["submitted_attempts"] and index == 0:
            focus = "Build a baseline"
            action = "Take a diagnostic before choosing your next areas to review."
            href = public_diagnostic_url
        else:
            subject = subjects[index % len(subjects)] if subjects else "Core review"
            focus = subject
            action = "Choose a published practice test and review the explanations."
            href = url_for("student.practice", subject=subject) if subjects else url_for("student.practice")
        tasks.append({
            "date": day.isoformat(),
            "day": day.strftime("%a"),
            "focus": focus,
            "action": action,
            "href": href,
        })

    return {
        "analytics": analytics,
        "subjects": subjects,
        "hesi_subjects_unselected": hesi_subjects_unselected,
        "subject_priorities": subject_priorities,
        "priority_topics": heatmap[:6],
        "due_items": due_items,
        "due_count": due_count,
        "suggested_tests": suggested_tests,
        "start_url": start_url,
        "start_label": start_label,
        "start_note": start_note,
        "target_days": target_days,
        "pacing_message": pacing_message,
        "weekly_tasks": tasks,
    }


@student.get("/student/study-plan")
@role_required("student")
def study_plan():
    user = _student_user()
    track, dual = _student_track_state(user)
    plan = _personal_study_plan(user, track)
    return _render_portal(
        "student/study_plan.html", "Personal study plan", "/student/study-plan",
        user, track, dual, plan=plan,
    )


@student.post("/student/switch-track")
@role_required("student")
def switch_track():
    user = _student_user()
    grants = _active_track_grants(user)
    track = request.form.get("track")
    if not set(TRACKS).issubset(grants) or track not in TRACKS:
        abort(403)
    session["active_student_track"] = track
    flash(f"Study track switched to {'TEAS 7' if track == 'teas7' else 'HESI A2'}.", "success")
    return redirect(request.referrer if is_safe_url(request.referrer) else url_for("student.dashboard"))


@student.post("/student/nudges/<path:nudge_id>/dismiss")
@role_required("student")
def dismiss_nudge(nudge_id):
    dismissed = session.get("dismissed_student_nudges", [])
    if not isinstance(dismissed, list):
        dismissed = []
    if nudge_id not in dismissed:
        dismissed.append(nudge_id)
    session["dismissed_student_nudges"] = dismissed[-100:]
    return jsonify({"dismissed": True})


@student.get("/student/practice")
@role_required(*PORTAL_ROLES)
def practice():
    user = _student_user()
    track, dual = _student_track_state(user)
    show_all = request.args.get("show_all") == "1"
    selected_subjects = _subjects_for(user, track)
    subjects = list(config.TRACK_SUBJECT_PRESETS[track])
    subject_filter = request.args.get("subject", "")
    if subject_filter not in subjects:
        subject_filter = ""
    rows = get_db().execute(
        """SELECT e.*,
                  (SELECT COUNT(*) FROM exam_questions eq WHERE eq.exam_id=e.id) AS question_count
           FROM exams e WHERE e.track=? AND e.is_published=1
             AND e.exam_kind IN ('practice_ladder','subject_quiz','free_sample')
           ORDER BY e.subject,e.ladder_order,e.title,e.id""",
        (track,),
    ).fetchall()
    grouped = {subject: [] for subject in subjects}
    for exam in rows:
        if exam["subject"] in grouped:
            item = dict(exam)
            item["unlocked"] = _exam_accessible(user, exam)
            grouped[exam["subject"]].append(item)
    ordering = selected_subjects + [subject for subject in subjects if subject not in selected_subjects]
    if track == "hesi_a2" and not show_all:
        ordering = selected_subjects
    if subject_filter:
        ordering = [subject_filter]
    return _render_portal(
        "student/practice.html", "Practice ladders", "/student/practice",
        user, track, dual, grouped=grouped, subject_order=ordering,
        selected_subjects=selected_subjects, show_all=show_all,
        subject_filter=subject_filter,
    )


@student.get("/student/simulations")
@role_required(*PORTAL_ROLES)
def simulations():
    user = _student_user()
    track, dual = _student_track_state(user)
    exams = get_db().execute(
        """SELECT e.*,
                  (SELECT COUNT(*) FROM exam_questions eq WHERE eq.exam_id=e.id) AS question_count
           FROM exams e WHERE e.track=? AND e.is_published=1
             AND e.exam_kind IN ('full_simulation','diagnostic')
           ORDER BY CASE e.exam_kind WHEN 'full_simulation' THEN 0 ELSE 1 END,e.title,e.id""",
        (track,),
    ).fetchall()
    section_rows = get_db().execute(
        """SELECT s.exam_id,s.id,s.title,s.subject,s.section_order,s.duration_minutes,
                  s.unscored_count,COUNT(eq.question_id) AS question_count,
                  COALESCE(SUM(q.is_unscored_pretest),0) AS actual_unscored
           FROM exam_sections s LEFT JOIN exam_questions eq ON eq.section_id=s.id
           LEFT JOIN questions q ON q.id=eq.question_id
           WHERE s.exam_id IN (SELECT id FROM exams WHERE track=? AND is_published=1
             AND exam_kind IN ('full_simulation','diagnostic'))
           GROUP BY s.id ORDER BY s.exam_id,s.section_order""",
        (track,),
    ).fetchall()
    sections = {}
    for section in section_rows:
        sections.setdefault(section["exam_id"], []).append(dict(section))
    exams = [
        {**dict(exam), "unlocked": _exam_accessible(user, exam)}
        for exam in exams
    ]
    return _render_portal(
        "student/simulations.html", "Full simulations", "/student/simulations",
        user, track, dual, exams=exams, sections=sections,
    )


@student.get("/student/missed")
@role_required(*PORTAL_ROLES)
def missed():
    user = _student_user()
    track, dual = _student_track_state(user)
    subject = request.args.get("subject", "")
    subjects = list(config.TRACK_SUBJECT_PRESETS[track])
    if subject not in subjects:
        subject = ""
    now = _now().isoformat()
    try:
        page = max(1, int(request.args.get("page", "1")))
    except (TypeError, ValueError):
        page = 1
    page_size = 20
    total = get_db().execute(
        """SELECT COUNT(*) FROM missed_queue mq JOIN questions q ON q.id=mq.question_id
           WHERE mq.user_id=? AND mq.track=? AND q.track=? AND (?='' OR mq.subject=?)""",
        (user["id"], track, track, subject, subject),
    ).fetchone()[0]
    pages = max(1, (total + page_size - 1) // page_size)
    page = min(page, pages)
    rows = get_db().execute(
        f"""SELECT mq.*,q.question_type,q.stem_html,q.subtopic,q.rationale_concept,
                  q.rationale_steps,q.mnemonic,q.correct_answer_json,q.accepted_text_answers_json,
                  q.hotspot_meta_json,q.passage_id,p.title AS passage_title,p.body_html AS passage_body,
                  q.image_path,{_IMAGE_COLUMNS}
           FROM missed_queue mq JOIN questions q ON q.id=mq.question_id
           LEFT JOIN passages p ON p.id=q.passage_id
           WHERE mq.user_id=? AND mq.track=? AND q.track=?
             AND (?='' OR mq.subject=?)
           ORDER BY mq.is_mastered,mq.next_review_at,mq.last_missed_at DESC
           LIMIT ? OFFSET ?""",
        (user["id"], track, track, subject, subject, page_size, (page - 1) * page_size),
    ).fetchall()
    missed_questions = []
    option_keys = []
    for row in rows:
        item = _attach_images(dict(row), "student.missed_review_image", "student.missed_review_passage_image")
        item["correct_answer"] = _expected_for_grading(row)
        missed_questions.append(item)
        option_keys.append(item["question_id"])
    option_map = {question_id: [] for question_id in option_keys}
    if option_keys:
        placeholders = ",".join("?" for _ in option_keys)
        for option in get_db().execute(
            f"""SELECT question_id,option_key,text_html,is_correct,distractor_rationale
                FROM options WHERE question_id IN ({placeholders}) ORDER BY sort_order,id""",
            option_keys,
        ).fetchall():
            option_map[option["question_id"]].append(dict(option))
    for item in missed_questions:
        item["options"] = option_map[item["question_id"]]
        item["correct_answer_html"] = format_answer(
            item["question_type"], item["correct_answer"], item["options"],
            is_correct_key=True,
            accepted=_fill_blank_grading_values(item)[0] if item["question_type"] == "fill_blank" else None,
            stem=item["stem_html"],
        )
    box_counts = {
        row["leitner_box"]: row["count"]
        for row in get_db().execute(
            """SELECT leitner_box,COUNT(*) AS count FROM missed_queue
               WHERE user_id=? AND track=? AND is_mastered=0
                 AND (?='' OR subject=?)
               GROUP BY leitner_box""",
            (user["id"], track, subject, subject),
        ).fetchall()
    }
    due_count = get_db().execute(
        """SELECT COUNT(*) AS count FROM missed_queue
           WHERE user_id=? AND track=? AND is_mastered=0
             AND next_review_at IS NOT NULL AND next_review_at<=?
             AND (?='' OR subject=?)""",
        (user["id"], track, now, subject, subject),
    ).fetchone()["count"]
    return _render_portal(
        "student/missed.html", "Missed questions", "/student/missed",
        user, track, dual, missed_questions=missed_questions, box_counts=box_counts,
        due_count=due_count, selected_subject=subject, subjects=subjects,
        page=page, pages=pages, total=total,
    )


_IMAGE_COLUMNS = """q.image_alt,q.image_caption,p.image_path AS passage_image_path,
                  p.image_alt AS passage_image_alt,p.image_caption AS passage_image_caption"""


def _attach_images(question, question_endpoint, passage_endpoint, **params):
    def link(endpoint, path):
        return url_for(endpoint, question_id=question["id"], filename=os.path.basename(path), **params)

    question["image_url"] = (
        link(question_endpoint, question["image_path"]) if question_images.question_image_visible(question) else None
    )
    question["passage_image_url"] = (
        link(passage_endpoint, question["passage_image_path"]) if question["passage_image_path"] else None
    )
    return question


def _attach_attempt_images(question, attempt_id):
    return _attach_images(question, "student.question_image", "student.passage_image", attempt_id=attempt_id)


def _due_review_question(user_id, track, subject):
    row = get_db().execute(
        f"""SELECT mq.*,q.question_type,q.stem_html,q.image_path,q.correct_answer_json,
                  q.accepted_text_answers_json,q.hotspot_meta_json,q.rationale_concept,
                  q.rationale_steps,q.mnemonic,q.track AS question_track,
                  p.title AS passage_title,p.body_html AS passage_body,{_IMAGE_COLUMNS}
           FROM missed_queue mq JOIN questions q ON q.id=mq.question_id
           LEFT JOIN passages p ON p.id=q.passage_id
           WHERE mq.user_id=? AND mq.track=? AND mq.is_mastered=0
             AND q.track=?
             AND mq.next_review_at IS NOT NULL AND mq.next_review_at<=?
             AND (?='' OR mq.subject=?)
           ORDER BY mq.next_review_at,mq.id LIMIT 1""",
        (user_id, track, track, _now().isoformat(), subject, subject),
    ).fetchone()
    if not row:
        return None
    question = dict(row)
    question["queue_id"] = question["id"]
    question["id"] = question["question_id"]
    question["options"] = [
        dict(option)
        for option in get_db().execute(
            """SELECT option_key,text_html,sort_order
               FROM options WHERE question_id=? ORDER BY sort_order,id""",
            (question["question_id"],),
        ).fetchall()
    ]
    return _attach_images(question, "student.missed_review_image", "student.missed_review_passage_image")


@student.route("/student/missed/review", methods=["GET", "POST"])
@role_required("student")
def missed_review():
    user = _student_user()
    track, dual = _student_track_state(user)
    subject = request.values.get("subject", "")
    if subject not in config.TRACK_SUBJECT_PRESETS[track]:
        subject = ""
    result = None
    question = _due_review_question(user["id"], track, subject)
    if request.method == "POST":
        payload = request.get_json(silent=True) if request.is_json else request.form
        try:
            queue_id = int(payload.get("queue_id", ""))
        except (TypeError, ValueError):
            abort(400)
        if not question or queue_id != question["queue_id"]:
            abort(409)
        raw_answer = payload.get("answer")
        if not request.is_json:
            if question["question_type"] == "sata":
                raw_answer = request.form.getlist("answer")
            elif question["question_type"] in {"ordered", "hotspot"}:
                try:
                    raw_answer = json.loads(request.form.get("answer_json", ""))
                except (TypeError, json.JSONDecodeError):
                    abort(400)
            else:
                raw_answer = request.form.get("answer")
        try:
            answer = _parse_answer_for_question(question, raw_answer)
            if not _has_answer(answer):
                raise ValueError("Provide an answer before checking your review.")
            accepted, tolerance = _fill_blank_grading_values(question)
            grade = grade_question(
                question["question_type"], answer,
                _expected_for_grading(question),
                accepted_answers=accepted, tolerance=tolerance,
            )
        except ValueError as exc:
            result = {"error": str(exc)}
        else:
            now = _now()
            if grade["is_correct"]:
                new_box = min(5, int(question["leitner_box"]) + 1)
                mastered = int(new_box == 5)
                days_by_box = {2: 3, 3: 7, 4: 14}
                next_review = (
                    (now + timedelta(days=days_by_box[new_box])).isoformat()
                    if new_box in days_by_box else None
                )
                consecutive = int(question["consecutive_correct"]) + 1
            else:
                new_box = 1
                mastered = 0
                next_review = (now + timedelta(days=1)).isoformat()
                consecutive = 0
            get_db().execute(
                """UPDATE missed_queue
                   SET leitner_box=?,consecutive_correct=?,is_mastered=?,
                       last_missed_at=CASE WHEN ?=1 THEN last_missed_at ELSE ? END,
                       next_review_at=? WHERE id=? AND user_id=? AND track=?""",
                (new_box, consecutive, mastered, int(grade["is_correct"]),
                 now.isoformat(), next_review, question["queue_id"], user["id"], track),
            )
            get_db().commit()
            question["leitner_box"] = new_box
            question["consecutive_correct"] = consecutive
            question["is_mastered"] = mastered
            question["next_review_at"] = next_review
            result = {
                "correct": bool(grade["is_correct"]),
                "new_box": new_box,
                "mastered": bool(mastered),
                "rationale_concept": question["rationale_concept"],
                "rationale_steps": question["rationale_steps"],
                "mnemonic": question["mnemonic"],
            }
    return _render_portal(
        "student/missed_review.html", "Daily missed-question review",
        "/student/missed/review", user, track, dual,
        question=question, review_result=result, subject=subject,
    )


@student.get("/student/missed/review/image/<int:question_id>/<path:filename>")
@role_required("student")
def missed_review_image(question_id, filename):
    return _missed_image(question_id, filename, passage=False)


@student.get("/student/missed/review/passage-image/<int:question_id>/<path:filename>")
@role_required("student")
def missed_review_passage_image(question_id, filename):
    return _missed_image(question_id, filename, passage=True)


def _checked_image_path(row, filename, passage):
    if not row:
        abort(404)
    if passage:
        path = row["passage_image_path"]
    else:
        path = row["image_path"] if question_images.question_image_visible(row) else None
    if not path or os.path.basename(path) != filename:
        abort(404)


def _missed_image(question_id, filename, passage):
    user = _student_user()
    track, _ = _student_track_state(user)
    row = get_db().execute(
        """SELECT q.image_path,q.image_alt,q.question_type,p.image_path AS passage_image_path
           FROM missed_queue mq
           JOIN questions q ON q.id=mq.question_id
           LEFT JOIN passages p ON p.id=q.passage_id
           WHERE mq.user_id=? AND mq.track=? AND q.track=? AND mq.question_id=?""",
        (user["id"], track, track, question_id),
    ).fetchone()
    _checked_image_path(row, filename, passage)
    return question_images.serve_image(filename)


@student.get("/student/analytics")
@role_required("student")
def analytics():
    user = _student_user()
    track, dual = _student_track_state(user)
    data = get_student_analytics(get_db(), user["id"], track)
    return _render_portal(
        "student/analytics.html", "Study analytics", "/student/analytics",
        user, track, dual, analytics=data,
    )


@student.get("/student/analytics/print")
@role_required("student")
def analytics_print():
    user = _student_user()
    track, dual = _student_track_state(user)
    data = get_student_analytics(get_db(), user["id"], track)
    weak_topics = [
        row for row in data["heatmap"]
        if row["accuracy_pct"] is not None and row["accuracy_pct"] < 75
    ]
    missed = get_db().execute(
        """SELECT DISTINCT q.subject,q.subtopic,q.rationale_concept,q.rationale_steps,q.mnemonic
           FROM missed_queue mq JOIN questions q ON q.id=mq.question_id
           WHERE mq.user_id=? AND mq.track=? AND q.track=? AND mq.is_mastered=0
           ORDER BY q.subject,q.subtopic,q.id""",
        (user["id"], track, track),
    ).fetchall()
    return _render_portal(
        "student/analytics_print.html", "Study cheat sheet", "/student/analytics/print",
        user, track, dual, weak_topics=weak_topics, missed_questions=missed,
    )


@student.get("/student/flashcards")
@role_required(*PORTAL_ROLES)
def flashcards():
    user = _student_user()
    track, dual = _student_track_state(user)
    subject = request.args.get("subject", "")
    clauses = ["track=?", "is_published=1"]
    params = [track]
    if subject in config.TRACK_SUBJECT_PRESETS[track]:
        clauses.append("subject=?")
        params.append(subject)
    rows = get_db().execute(
        f"""SELECT id,track,subject,subtopic,front_html,back_html,mnemonic
            FROM flashcards WHERE {' AND '.join(clauses)}
            ORDER BY subject,subtopic,id""",
        params,
    ).fetchall()
    return _render_portal(
        "student/flashcards.html", "Flashcards", "/student/flashcards",
        user, track, dual, flashcards=rows, selected_subject=subject,
        subjects=config.TRACK_SUBJECT_PRESETS[track],
    )


@student.get("/student/resources")
@role_required(*PORTAL_ROLES)
def resources():
    user = _student_user()
    track, dual = _student_track_state(user)
    rows = get_db().execute(
        """SELECT id,track,subject,title,resource_type,file_path,is_free,is_published
           FROM study_resources WHERE track=? AND is_published=1 ORDER BY subject,title,id""",
        (track,),
    ).fetchall()
    resources = [
        {**dict(row), "unlocked": bool(row["is_free"] or user_has_track_access(user, track))}
        for row in rows
    ]
    return _render_portal(
        "student/resources.html", "Study resources", "/student/resources",
        user, track, dual, resources=resources,
    )


@student.get("/student/resources/<int:resource_id>/download")
@role_required(*PORTAL_ROLES)
def resource_download(resource_id):
    user = _student_user()
    track, _ = _student_track_state(user)
    resource = get_db().execute(
        """SELECT * FROM study_resources
           WHERE id=? AND track=? AND is_published=1""",
        (resource_id, track),
    ).fetchone()
    if not resource:
        abort(404)
    if not resource["is_free"] and not user_has_track_access(user, track):
        flash("This resource is part of a paid track plan.", "warning")
        return redirect(url_for("public.pricing", track=track))
    path = resource["file_path"] or ""
    parsed = urlparse(path)
    if path.startswith("/") and not path.startswith("//"):
        return redirect(path)
    if parsed.scheme in {"http", "https"} and parsed.netloc:
        return redirect(path)
    abort(404)


@student.get("/student/history")
@role_required(*PORTAL_ROLES)
def history():
    user = _student_user()
    track, dual = _student_track_state(user)
    attempts = get_db().execute(
        """SELECT ea.id,ea.mode,ea.status,ea.started_at,ea.submitted_at,ea.score_pct,
                  ea.total_questions,ea.scored_questions,e.title,e.exam_kind
           FROM exam_attempts ea JOIN exams e ON e.id=ea.exam_id
           WHERE ea.user_id=? AND ea.track=?
           ORDER BY ea.started_at DESC,ea.id DESC LIMIT 100""",
        (user["id"], track),
    ).fetchall()
    return _render_portal(
        "student/history.html", "Attempt history", "/student/history",
        user, track, dual, attempts=attempts,
    )


@student.get("/student/referrals")
@role_required("student")
def referrals():
    user = _student_user()
    track, dual = _student_track_state(user)
    if not user["referral_code"]:
        db = get_db()
        for _ in range(3):
            code = "PFNE-" + secrets.token_hex(5).upper()
            try:
                db.execute(
                    "UPDATE users SET referral_code=? WHERE id=? AND referral_code IS NULL",
                    (code, user["id"]),
                )
                db.commit()
            except sqlite3.IntegrityError:
                db.rollback()
                continue
            user = _student_user()
            if user["referral_code"]:
                break
        else:
            current_app.logger.error("Could not allocate a unique student referral code.")
            abort(503)
    rows = get_db().execute(
        """SELECT r.status,r.created_at,r.bonus_days_awarded,u.full_name
           FROM referrals r JOIN users u ON u.id=r.referred_user_id
           WHERE r.referrer_user_id=? ORDER BY r.created_at DESC,r.id DESC""",
        (user["id"],),
    ).fetchall()
    totals = {
        "pending": sum(row["status"] == "pending" for row in rows),
        "rewarded": sum(row["status"] == "rewarded" for row in rows),
    }
    referral_url = urljoin(
        config.SITE_CONFIG["canonical_base_url"].rstrip("/") + "/",
        url_for("auth.register", ref=user["referral_code"]).lstrip("/"),
    )
    return _render_portal(
        "student/referrals.html", "Study-buddy referrals", "/student/referrals",
        user, track, dual, referrals=rows, referral_totals=totals,
        referral_url=referral_url,
    )


@student.route("/student/settings", methods=["GET", "POST"])
@role_required("student")
def settings():
    user = _student_user()
    track, dual = _student_track_state(user)
    error = None
    if request.method == "POST":
        target_date = request.form.get("target_exam_date", "").strip()
        score_raw = request.form.get("target_score_pct", "").strip()
        try:
            if target_date:
                date.fromisoformat(target_date)
            score = float(score_raw) if score_raw else None
            if score is not None and (not math.isfinite(score) or not 50 <= score <= 100):
                raise ValueError("Target score must be between 50 and 100.")
            if track == "hesi_a2":
                selected = request.form.getlist("hesi_subjects")
                allowed = set(config.TRACK_SUBJECT_PRESETS[track])
                if not selected or any(subject not in allowed for subject in selected):
                    raise ValueError("Select at least one valid HESI A2 subject.")
                selected = [subject for subject in config.TRACK_SUBJECT_PRESETS[track] if subject in selected]
            else:
                selected = _decode_json(user["hesi_selected_subjects_json"], [])
            email_nudges = request.form.get("email_nudges_opt_in", "0")
            if email_nudges not in {"0", "1"}:
                raise ValueError("Choose whether to receive study reminder emails.")
            db = get_db()
            db.execute(
                """UPDATE users SET target_exam_date=?,target_score_pct=?,
                   hesi_selected_subjects_json=?,email_nudges_opt_in=? WHERE id=?""",
                (
                    target_date or None, score,
                    json.dumps(selected, ensure_ascii=False), int(email_nudges), user["id"],
                ),
            )
            db.commit()
            flash("Study goals saved.", "success")
            return redirect(url_for("student.settings"))
        except ValueError as exc:
            error = str(exc)
            user = _student_user()
    selected_subjects = _decode_json(user["hesi_selected_subjects_json"], [])
    return _render_portal(
        "student/settings.html", "Goal & subjects", "/student/settings",
        user, track, dual, subjects=config.TRACK_SUBJECT_PRESETS[track],
        selected_subjects=selected_subjects, error=error,
    )


def _load_attempt(user, attempt_id, track):
    return get_db().execute(
        """SELECT ea.*,e.title AS exam_title,e.exam_kind,e.duration_minutes,
                  e.pass_score_pct,e.negative_marking_ratio,e.allow_section_backtrack,
                  e.fullscreen_proctoring,e.is_free,e.is_published
           FROM exam_attempts ea JOIN exams e ON e.id=ea.exam_id
           WHERE ea.id=? AND ea.user_id=? AND ea.track=? AND e.track=?""",
        (attempt_id, user["id"], track, track),
    ).fetchone()


def _has_answer(value):
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, dict)):
        return bool(value)
    return True


def _attempt_sections(attempt_id):
    return get_db().execute(
        """SELECT s.*,COUNT(eq.question_id) AS question_count,
                  COALESCE(SUM(q.is_unscored_pretest),0) AS actual_unscored
           FROM exam_sections s LEFT JOIN exam_questions eq ON eq.section_id=s.id
           LEFT JOIN questions q ON q.id=eq.question_id
           WHERE s.exam_id=(SELECT exam_id FROM exam_attempts WHERE id=?)
           GROUP BY s.id ORDER BY s.section_order""",
        (attempt_id,),
    ).fetchall()


def _attempt_deadline(attempt):
    if attempt["mode"] == "simulation":
        deadlines = _decode_json(attempt["section_deadlines_json"], {})
        section_deadline = deadlines.get(str(attempt["current_section_order"])) if isinstance(deadlines, dict) else None
        if section_deadline:
            return section_deadline
    return attempt["server_deadline_at"]


def _answer_for_question(attempt_id, question_id):
    return get_db().execute(
        "SELECT * FROM student_answers WHERE attempt_id=? AND question_id=?",
        (attempt_id, question_id),
    ).fetchone()


def _canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _parse_answer_for_question(question, raw):
    qtype = question["question_type"]
    option_keys = {
        row["option_key"] for row in get_db().execute(
            "SELECT option_key FROM options WHERE question_id=?", (question["id"],)
        ).fetchall()
    }
    if raw in (None, ""):
        return None
    if qtype == "mcq":
        if not isinstance(raw, str) or raw not in option_keys:
            raise ValueError("Choose one of the listed answer options.")
        return raw
    if qtype == "sata":
        if not isinstance(raw, list) or len(raw) != len(set(raw)) or any(key not in option_keys for key in raw):
            raise ValueError("Choose one or more listed answer options.")
        return sorted(raw)
    if qtype == "fill_blank":
        if not isinstance(raw, (str, int, float)) or len(str(raw)) > 500:
            raise ValueError("Enter an answer of 500 characters or fewer.")
        return str(raw)
    if qtype == "ordered":
        if not isinstance(raw, list) or len(raw) != len(option_keys) or len(raw) != len(set(raw)) or set(raw) != option_keys:
            raise ValueError("Arrange every listed item in order.")
        return raw
    if qtype == "hotspot":
        if not isinstance(raw, dict):
            raise ValueError("Select a point on the image.")
        try:
            x, y = float(raw["x"]), float(raw["y"])
        except (KeyError, TypeError, ValueError):
            raise ValueError("Select a valid point on the image.") from None
        if not math.isfinite(x) or not math.isfinite(y) or not 0 <= x <= 100 or not 0 <= y <= 100:
            raise ValueError("The selected point must be within the image.")
        return {"x": round(x, 3), "y": round(y, 3)}
    raise ValueError("Unsupported question type.")


def _attempt_question(attempt, question_id):
    return get_db().execute(
        """SELECT q.id,q.track,q.subject,q.question_type,q.stem_html,q.passage_id,q.image_path,
                  eq.section_id,COALESCE(s.section_order,1) AS section_order,
                  eq.question_order
           FROM exam_questions eq JOIN questions q ON q.id=eq.question_id
           LEFT JOIN exam_sections s ON s.id=eq.section_id
           WHERE eq.exam_id=? AND q.id=?""",
        (attempt["exam_id"], question_id),
    ).fetchone()


def _begin_action(attempt_id, user, track):
    attempt = _load_attempt(user, attempt_id, track)
    if not attempt:
        abort(404)
    if attempt["status"] != "in_progress":
        return None
    deadline = _parse_datetime(_attempt_deadline(attempt))
    if deadline and deadline <= _now():
        db = get_db()
        db.execute("BEGIN IMMEDIATE")
        latest = _load_attempt(user, attempt_id, track)
        if latest and latest["status"] == "in_progress":
            _finalize_attempt(db, latest, "expired")
        db.commit()
        return None
    return attempt


def _expected_for_grading(question):
    answer = _decode_json(question["correct_answer_json"], None)
    if question["question_type"] == "mcq" and isinstance(answer, list):
        return answer[0] if answer else None
    if question["question_type"] == "hotspot":
        return _decode_json(question["hotspot_meta_json"], answer)
    return answer


def _fill_blank_grading_values(question):
    stored = _decode_json(question["accepted_text_answers_json"], [])
    tolerance = 1e-9
    if isinstance(stored, dict):
        accepted = stored.get("answers", [])
        if not isinstance(accepted, list):
            accepted = [accepted] if accepted not in (None, "") else []
        numeric_value = stored.get("numeric_value")
        if numeric_value not in (None, ""):
            accepted.append(str(numeric_value))
        numeric_tolerance = stored.get("numeric_tolerance")
        if numeric_tolerance not in (None, ""):
            try:
                tolerance = float(numeric_tolerance)
            except (TypeError, ValueError):
                current_app.logger.error("Invalid numeric tolerance stored for a fill-blank item.")
                tolerance = 1e-9
    else:
        accepted = stored if isinstance(stored, list) else [stored] if stored not in (None, "") else []
    return accepted, tolerance


def _answer_display(question, options, selected=None, formatter=format_answer):
    kind = question["question_type"]
    accepted = _fill_blank_grading_values(question)[0] if kind == "fill_blank" else None
    correct = formatter(kind, _expected_for_grading(question), options, is_correct_key=True,
                        accepted=accepted, stem=question["stem_html"])
    return correct, formatter(kind, selected, options)


def _finalize_attempt(db, attempt, final_status):
    rows = db.execute(
        """SELECT eq.question_id,eq.points,q.question_type,q.correct_answer_json,
                  q.accepted_text_answers_json,q.hotspot_meta_json,q.is_unscored_pretest,
                  q.track,q.subject
           FROM exam_questions eq JOIN questions q ON q.id=eq.question_id
           WHERE eq.exam_id=? ORDER BY eq.question_order,eq.id""",
        (attempt["exam_id"],),
    ).fetchall()
    answers = {
        row["question_id"]: row
        for row in db.execute(
            "SELECT * FROM student_answers WHERE attempt_id=?", (attempt["id"],)
        ).fetchall()
    }
    scored_count = correct_count = wrong_count = unanswered_count = 0
    raw_score = max_score = 0.0
    now = utcnow()
    for question in rows:
        answer = answers.get(question["question_id"])
        selected = _decode_json(answer["selected_answer_json"], None) if answer else None
        present = _has_answer(selected)
        correct = False
        earned = 0.0
        if present:
            accepted_answers, tolerance = _fill_blank_grading_values(question)
            grade = grade_question(
                question["question_type"],
                selected,
                _expected_for_grading(question),
                accepted_answers=accepted_answers,
                points=question["points"],
                negative_marking_ratio=attempt["negative_marking_ratio"],
                tolerance=tolerance,
            )
            correct = grade["is_correct"]
            earned = grade["points_earned"]
        db.execute(
            "UPDATE questions SET times_shown=times_shown+1,times_correct=times_correct+? WHERE id=?",
            (int(correct), question["question_id"]),
        )
        if answer:
            db.execute(
                "UPDATE student_answers SET is_correct=?,points_earned=? WHERE id=?",
                (int(correct) if present else None, earned, answer["id"]),
            )
        if question["is_unscored_pretest"]:
            continue
        scored_count += 1
        max_score += float(question["points"])
        if not present:
            unanswered_count += 1
        elif correct:
            correct_count += 1
            raw_score += earned
        else:
            wrong_count += 1
            raw_score += earned
            db.execute(
                """INSERT INTO missed_queue
                   (user_id,question_id,track,subject,leitner_box,consecutive_correct,
                    last_missed_at,next_review_at,is_mastered)
                   VALUES (?,?,?,?,1,0,?,?,0)
                   ON CONFLICT(user_id,question_id) DO UPDATE SET
                     track=excluded.track,subject=excluded.subject,leitner_box=1,
                     consecutive_correct=0,last_missed_at=excluded.last_missed_at,
                     next_review_at=excluded.next_review_at,is_mastered=0""",
                (
                    attempt["user_id"], question["question_id"], question["track"],
                    question["subject"], now, now,
                ),
            )
    score_pct = max(0.0, min(100.0, raw_score / max_score * 100.0)) if max_score else 0.0
    db.execute(
        """UPDATE exam_attempts SET status=?,submitted_at=?,total_questions=?,
           scored_questions=?,correct_count=?,wrong_count=?,unanswered_count=?,
           raw_score=?,max_score=?,score_pct=?
           WHERE id=? AND status='in_progress'""",
        (
            final_status, now, len(rows), scored_count, correct_count, wrong_count,
            unanswered_count, raw_score, max_score, score_pct, attempt["id"],
        ),
    )


@student.get("/student/exams/<int:exam_id>")
@role_required(*PORTAL_ROLES)
def exam_instructions(exam_id):
    user = _student_user()
    track, dual = _student_track_state(user)
    exam = get_db().execute("SELECT * FROM exams WHERE id=?", (exam_id,)).fetchone()
    if not exam or not exam["is_published"]:
        abort(404)
    if exam["track"] != track:
        return _wrong_track_response(user, exam, track, dual)
    if not _exam_accessible(user, exam):
        flash("This exam is included with paid access for your track.", "warning")
        return redirect(url_for("public.pricing", track=track))
    sections = get_db().execute(
        """SELECT s.*,COUNT(eq.question_id) AS question_count,
                  COALESCE(SUM(q.is_unscored_pretest),0) AS actual_unscored
           FROM exam_sections s LEFT JOIN exam_questions eq ON eq.section_id=s.id
           LEFT JOIN questions q ON q.id=eq.question_id
           WHERE s.exam_id=? GROUP BY s.id ORDER BY s.section_order""",
        (exam_id,),
    ).fetchall()
    totals = get_db().execute(
        """SELECT COUNT(*) AS total,
                  COALESCE(SUM(CASE WHEN q.is_unscored_pretest=0 THEN 1 ELSE 0 END),0) AS scored,
                  COALESCE(SUM(q.is_unscored_pretest),0) AS unscored
           FROM exam_questions eq JOIN questions q ON q.id=eq.question_id
           WHERE eq.exam_id=?""",
        (exam_id,),
    ).fetchone()
    unfinished_attempt = _unfinished_attempt_for_exam(user, track, exam_id)
    return _render_portal(
        "student/exam_instructions.html", exam["title"], f"/student/exams/{exam_id}",
        user, track, dual, exam=exam, sections=sections, totals=totals,
        unfinished_attempt=unfinished_attempt,
    )


def _unfinished_attempt_for_exam(user, track, exam_id):
    rows = get_db().execute(
        """SELECT ea.id,ea.mode,ea.started_at,
                  COALESCE((SELECT MAX(sa.answered_at) FROM student_answers sa
                            WHERE sa.attempt_id=ea.id),ea.started_at) AS last_activity_at
           FROM exam_attempts ea
           WHERE ea.user_id=? AND ea.exam_id=? AND ea.track=? AND ea.status='in_progress'
           ORDER BY ea.started_at DESC,ea.id DESC""",
        (user["id"], exam_id, track),
    ).fetchall()
    for row in rows:
        active = _begin_action(row["id"], user, track)
        if not active:
            continue
        answers = get_db().execute(
            "SELECT selected_answer_json FROM student_answers WHERE attempt_id=?",
            (row["id"],),
        ).fetchall()
        attempt = dict(row)
        attempt["answered_count"] = sum(
            _has_answer(_decode_json(answer["selected_answer_json"], None))
            for answer in answers
        )
        attempt["mode_label"] = EXAM_MODE_LABELS[attempt["mode"]]
        return attempt
    return None


@student.post("/student/exams/<int:exam_id>/start")
@role_required(*PORTAL_ROLES)
def start_exam(exam_id):
    user = _student_user()
    track, _ = _student_track_state(user)
    exam = get_db().execute("SELECT * FROM exams WHERE id=?", (exam_id,)).fetchone()
    if not exam or not exam["is_published"]:
        abort(404)
    if exam["track"] != track:
        abort(403)
    if not _exam_accessible(user, exam):
        flash("This exam is included with paid access for your track.", "warning")
        return redirect(url_for("public.pricing", track=track))
    action = request.form.get("action", "fresh")
    if action == "resume":
        try:
            attempt_id = int(request.form.get("attempt_id", ""))
        except (TypeError, ValueError):
            abort(400)
        existing = _load_attempt(user, attempt_id, track)
        if not existing or existing["exam_id"] != exam_id:
            abort(404)
        active = _begin_action(attempt_id, user, track)
        if not active:
            return redirect(url_for("student.result", attempt_id=attempt_id))
        return redirect(url_for("student.attempt", attempt_id=attempt_id))
    if action != "fresh":
        abort(400)
    if request.form.get("acknowledged") != "1":
        flash("Please acknowledge the exam instructions before starting.", "warning")
        return redirect(url_for("student.exam_instructions", exam_id=exam_id))
    mode = request.form.get("mode", "timed")
    if mode not in {"tutor", "timed", "simulation"}:
        abort(400)
    sections = get_db().execute(
        "SELECT section_order,duration_minutes FROM exam_sections WHERE exam_id=? ORDER BY section_order",
        (exam_id,),
    ).fetchall()
    first_order = sections[0]["section_order"] if sections else 1
    now_dt = _now()
    now = now_dt.isoformat()
    duration = exam["duration_minutes"] or 60
    first_duration = next(
        (section["duration_minutes"] for section in sections if section["section_order"] == first_order),
        None,
    )
    deadline = None
    deadlines = {}
    if mode == "timed":
        deadline = (now_dt + timedelta(minutes=duration)).isoformat()
    elif mode == "simulation":
        deadline = (now_dt + timedelta(minutes=first_duration or duration)).isoformat()
        deadlines[str(first_order)] = deadline
    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    existing_rows = db.execute(
        """SELECT id FROM exam_attempts WHERE user_id=? AND exam_id=?
           AND status='in_progress' ORDER BY started_at DESC""",
        (user["id"], exam_id),
    ).fetchall()
    for existing in existing_rows:
        active = _load_attempt(user, existing["id"], track)
        deadline_at = _parse_datetime(_attempt_deadline(active)) if active else None
        if active and deadline_at and deadline_at <= _now():
            _finalize_attempt(db, active, "expired")
    cur = db.execute(
        """INSERT INTO exam_attempts
           (user_id,exam_id,track,mode,status,current_section_order,started_at,
            server_deadline_at,section_deadlines_json)
           VALUES (?,?,?,?,'in_progress',?,?,?,?)""",
        (
            user["id"], exam_id, track, mode, first_order, now, deadline,
            json.dumps(deadlines, separators=(",", ":")),
        ),
    )
    attempt_id = cur.lastrowid
    db.commit()
    return redirect(url_for("student.attempt", attempt_id=attempt_id))


@student.get("/student/attempts/<int:attempt_id>")
@role_required(*PORTAL_ROLES)
def attempt(attempt_id):
    user = _student_user()
    track, dual = _student_track_state(user)
    attempt_row = _load_attempt(user, attempt_id, track)
    if not attempt_row:
        abort(404)
    if attempt_row["status"] != "in_progress":
        return redirect(url_for("student.result", attempt_id=attempt_id))
    attempt_row = _begin_action(attempt_id, user, track)
    if not attempt_row:
        return redirect(url_for("student.result", attempt_id=attempt_id))
    locked = not attempt_row["allow_section_backtrack"]
    clauses = ["eq.exam_id=?"]
    params = [attempt_row["exam_id"]]
    if locked:
        clauses.append("COALESCE(s.section_order,1)=?")
        params.append(attempt_row["current_section_order"])
    question_rows = get_db().execute(
        f"""SELECT q.id,q.track,q.subject,q.question_type,q.stem_html,q.passage_id,
                   q.image_path,q.is_unscored_pretest,eq.section_id,eq.question_order,
                   COALESCE(s.section_order,1) AS section_order,p.title AS passage_title,
                   p.body_html AS passage_body,{_IMAGE_COLUMNS}
            FROM exam_questions eq JOIN questions q ON q.id=eq.question_id
            LEFT JOIN exam_sections s ON s.id=eq.section_id
            LEFT JOIN passages p ON p.id=q.passage_id
            WHERE {' AND '.join(clauses)}
            ORDER BY COALESCE(s.section_order,1),eq.question_order,eq.id""",
        params,
    ).fetchall()
    questions = []
    for row in question_rows:
        question = dict(row)
        question["options"] = [
            dict(option) for option in get_db().execute(
                """SELECT option_key,text_html,sort_order FROM options
                   WHERE question_id=? ORDER BY sort_order,id""",
                (row["id"],),
            ).fetchall()
        ]
        answer = _answer_for_question(attempt_id, row["id"])
        question["answer"] = dict(answer) if answer else None
        question["selected_answer"] = _decode_json(answer["selected_answer_json"], None) if answer else None
        question["eliminated_options"] = _decode_json(answer["is_eliminated_json"], []) if answer else []
        questions.append(_attach_attempt_images(question, attempt_id))
    player_groups = group_questions_by_passage(questions)
    questions = [question for group in player_groups for question in group["questions"]]
    for jump_index, question in enumerate(questions, 1):
        question["jump_index"] = jump_index
    if not questions:
        flash("This exam has no questions in the active section.", "warning")
    sections = _attempt_sections(attempt_id)
    mode_label = EXAM_MODE_LABELS.get(attempt_row["mode"], "Exam")
    deadline = _parse_datetime(_attempt_deadline(attempt_row))
    remaining_seconds = max(0, math.ceil((deadline - _now()).total_seconds())) if deadline else None
    timer_label = "{:02d}:{:02d}".format(*divmod(remaining_seconds, 60)) if remaining_seconds is not None else "No limit"
    has_next_section = any(row["section_order"] > attempt_row["current_section_order"] for row in sections)
    return _render_portal(
        "student/attempt.html", attempt_row["exam_title"], f"/student/attempts/{attempt_id}",
        user, track, dual, exam_attempt=attempt_row, questions=questions,
        player_groups=player_groups,
        sections=sections, locked_sections=locked, mode_label=mode_label,
        active_deadline=_attempt_deadline(attempt_row), remaining_seconds=remaining_seconds,
        timer_label=timer_label, has_next_section=has_next_section,
    )


@student.get("/student/attempts/<int:attempt_id>/question-image/<int:question_id>/<path:filename>")
@role_required(*PORTAL_ROLES)
def question_image(attempt_id, question_id, filename):
    return _attempt_image(attempt_id, question_id, filename, passage=False)


@student.get("/student/attempts/<int:attempt_id>/passage-image/<int:question_id>/<path:filename>")
@role_required(*PORTAL_ROLES)
def passage_image(attempt_id, question_id, filename):
    return _attempt_image(attempt_id, question_id, filename, passage=True)


def _attempt_image(attempt_id, question_id, filename, passage):
    user = _student_user()
    track, _ = _student_track_state(user)
    attempt_row = _load_attempt(user, attempt_id, track)
    if not attempt_row:
        abort(404)
    linked = get_db().execute(
        """SELECT q.image_path,q.image_alt,q.question_type,p.image_path AS passage_image_path,
                  COALESCE(s.section_order,1) AS section_order
           FROM exam_questions eq JOIN questions q ON q.id=eq.question_id
           LEFT JOIN exam_sections s ON s.id=eq.section_id
           LEFT JOIN passages p ON p.id=q.passage_id
           WHERE eq.exam_id=? AND q.id=?""",
        (attempt_row["exam_id"], question_id),
    ).fetchone()
    _checked_image_path(linked, filename, passage)
    if (
        attempt_row["status"] == "in_progress"
        and not attempt_row["allow_section_backtrack"]
        and linked["section_order"] != attempt_row["current_section_order"]
    ):
        abort(403)
    return question_images.serve_image(filename)


@student.get("/student/attempts/<int:attempt_id>/status")
@role_required(*PORTAL_ROLES)
def attempt_status(attempt_id):
    user = _student_user()
    track, _ = _student_track_state(user)
    attempt_row = _load_attempt(user, attempt_id, track)
    if not attempt_row:
        abort(404)
    if attempt_row["status"] == "in_progress":
        attempt_row = _begin_action(attempt_id, user, track)
    if not attempt_row:
        return jsonify({"status": "expired", "result_url": url_for("student.result", attempt_id=attempt_id)}), 410
    deadline = _parse_datetime(_attempt_deadline(attempt_row))
    remaining = max(0, math.ceil((deadline - _now()).total_seconds())) if deadline else None
    return jsonify({
        "status": attempt_row["status"],
        "deadline": _attempt_deadline(attempt_row),
        "remaining_seconds": remaining,
        "current_section_order": attempt_row["current_section_order"],
    })


@student.post("/student/attempts/<int:attempt_id>/answer")
@role_required(*PORTAL_ROLES)
def save_answer(attempt_id):
    user = _student_user()
    track, _ = _student_track_state(user)
    attempt_row = _begin_action(attempt_id, user, track)
    if not attempt_row:
        return jsonify({"error": "This attempt is no longer active.", "result_url": url_for("student.result", attempt_id=attempt_id)}), 410
    payload = request.get_json(silent=True) if request.is_json else request.form
    if not payload:
        return jsonify({"error": "A valid answer payload is required."}), 400
    try:
        question_id = int(payload.get("question_id"))
        question = _attempt_question(attempt_row, question_id)
        if not question:
            abort(404)
        if not attempt_row["allow_section_backtrack"] and question["section_order"] != attempt_row["current_section_order"]:
            return jsonify({"error": "This section is locked."}), 409
        previous = _answer_for_question(attempt_id, question_id)
        old_answer = _decode_json(previous["selected_answer_json"], None) if previous else None
        if "answer" in payload or "selected_answer" in payload:
            raw = payload.get("answer", payload.get("selected_answer"))
            if isinstance(raw, str) and raw.startswith("["):
                try:
                    raw = json.loads(raw)
                except json.JSONDecodeError:
                    pass
            answer = _parse_answer_for_question(question, raw)
        else:
            answer = old_answer
        changed = (
            _has_answer(old_answer)
            and _has_answer(answer)
            and _canonical_json(answer) != _canonical_json(old_answer)
        )
        first = previous["first_selected_json"] if previous else None
        if not first and _has_answer(answer):
            first = _canonical_json(answer)
        if first and not _has_answer(old_answer) and _has_answer(answer):
            # The first non-empty answer is recorded once and never replaced.
            pass
        try:
            delta = float(payload.get("time_delta_sec", 0) or 0)
        except (TypeError, ValueError):
            raise ValueError("Time delta must be a non-negative number.") from None
        if not math.isfinite(delta) or delta < 0:
            raise ValueError("Time delta must be a non-negative number.")
        delta = round(min(60, delta), 3)
        eliminated = payload.get("is_eliminated")
        if eliminated is None and previous:
            eliminated = _decode_json(previous["is_eliminated_json"], [])
        if isinstance(eliminated, str):
            eliminated = json.loads(eliminated) if eliminated else []
        if eliminated is None:
            eliminated = []
        option_keys = {
            row["option_key"] for row in get_db().execute(
                "SELECT option_key FROM options WHERE question_id=?", (question_id,)
            ).fetchall()
        }
        if not isinstance(eliminated, list) or any(key not in option_keys for key in eliminated) or len(eliminated) != len(set(eliminated)):
            raise ValueError("The eliminated option list is invalid.")
        confidence = payload.get("confidence_level")
        if "confidence_level" not in payload and previous:
            confidence = previous["confidence_level"]
        if confidence in ("", None):
            confidence = None
        if confidence not in (None, *CONFIDENCE_LEVELS):
            raise ValueError("Choose a valid confidence level.")
        flagged = previous["is_flagged"] if previous else 0
        if payload.get("is_flagged") is not None:
            raw_flagged = payload.get("is_flagged")
            if isinstance(raw_flagged, str):
                if raw_flagged.lower() not in {"0", "1", "false", "true", "no", "yes"}:
                    raise ValueError("The review flag value is invalid.")
                raw_flagged = raw_flagged.lower() in {"1", "true", "yes"}
            if raw_flagged not in (0, 1, False, True):
                raise ValueError("The review flag value is invalid.")
            flagged = int(bool(raw_flagged))
        db = get_db()
        db.execute(
            """INSERT INTO student_answers
               (attempt_id,question_id,selected_answer_json,first_selected_json,
                answer_change_count,time_spent_sec,is_flagged,is_eliminated_json,confidence_level,answered_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(attempt_id,question_id) DO UPDATE SET
                 selected_answer_json=excluded.selected_answer_json,
                 first_selected_json=COALESCE(student_answers.first_selected_json,excluded.first_selected_json),
                 answer_change_count=student_answers.answer_change_count+?,
                 time_spent_sec=student_answers.time_spent_sec+excluded.time_spent_sec,
                 is_flagged=excluded.is_flagged,
                 is_eliminated_json=excluded.is_eliminated_json,
                 confidence_level=excluded.confidence_level,answered_at=excluded.answered_at""",
            (
                attempt_id, question_id, _canonical_json(answer) if answer is not None else None,
                first, 0, delta, flagged, _canonical_json(eliminated), confidence,
                utcnow() if _has_answer(answer) else None, int(changed),
            ),
        )
        db.commit()
        return jsonify({"saved": True, "changed": changed, "is_flagged": bool(flagged)})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@student.post("/student/attempts/<int:attempt_id>/check")
@role_required(*PORTAL_ROLES)
def check_answer(attempt_id):
    user = _student_user()
    track, _ = _student_track_state(user)
    attempt_row = _begin_action(attempt_id, user, track)
    if not attempt_row:
        return jsonify({"error": "This attempt is no longer active."}), 410
    if attempt_row["mode"] != "tutor":
        abort(403)
    payload = request.get_json(silent=True) or request.form
    try:
        question_id = int(payload.get("question_id"))
    except (TypeError, ValueError):
        return jsonify({"error": "A valid question is required."}), 400
    row = get_db().execute(
        """SELECT q.*,eq.points,COALESCE(s.section_order,1) AS section_order
           FROM exam_questions eq JOIN questions q ON q.id=eq.question_id
           LEFT JOIN exam_sections s ON s.id=eq.section_id
           WHERE eq.exam_id=? AND q.id=?""",
        (attempt_row["exam_id"], question_id),
    ).fetchone()
    if not row:
        abort(404)
    if not attempt_row["allow_section_backtrack"] and row["section_order"] != attempt_row["current_section_order"]:
        return jsonify({"error": "This section is locked."}), 409
    answer_row = _answer_for_question(attempt_id, question_id)
    selected = _decode_json(answer_row["selected_answer_json"], None) if answer_row else None
    if not _has_answer(selected):
        return jsonify({"error": "Choose an answer before checking it."}), 400
    grade = grade_question(
        row["question_type"], selected, _expected_for_grading(row),
        accepted_answers=_fill_blank_grading_values(row)[0],
        points=row["points"], negative_marking_ratio=attempt_row["negative_marking_ratio"],
        tolerance=_fill_blank_grading_values(row)[1],
    )
    options = get_db().execute(
        "SELECT option_key,text_html FROM options WHERE question_id=? ORDER BY sort_order,id", (question_id,)
    ).fetchall()
    correct_html, _ = _answer_display(row, options, selected)
    return jsonify({
        "is_correct": grade["is_correct"],
        "correct_answer": _expected_for_grading(row),
        "correct_answer_html": str(correct_html),
        "rationale_concept": str(render_rich_text(row["rationale_concept"])),
        "rationale_steps": str(render_rich_text(row["rationale_steps"])),
        "distractor_notes": str(render_distractor_notes(
            row["distractor_notes_json"], row["question_type"], _expected_for_grading(row))),
        "mnemonic": str(render_rich_text(row["mnemonic"])),
    })


@student.post("/student/attempts/<int:attempt_id>/flag")
@role_required(*PORTAL_ROLES)
def toggle_review_flag(attempt_id):
    user = _student_user()
    track, _ = _student_track_state(user)
    attempt_row = _begin_action(attempt_id, user, track)
    if not attempt_row:
        return jsonify({"error": "This attempt is no longer active."}), 410
    payload = request.get_json(silent=True) or request.form
    try:
        question_id = int(payload.get("question_id"))
    except (TypeError, ValueError):
        return jsonify({"error": "A valid question is required."}), 400
    question = _attempt_question(attempt_row, question_id)
    if not question:
        abort(404)
    if not attempt_row["allow_section_backtrack"] and question["section_order"] != attempt_row["current_section_order"]:
        return jsonify({"error": "This section is locked."}), 409
    requested = payload.get("is_flagged")
    if isinstance(requested, str):
        requested = requested.lower() in {"1", "true", "yes"}
    flagged = int(bool(requested))
    get_db().execute(
        """INSERT INTO student_answers (attempt_id,question_id,is_flagged)
           VALUES (?,?,?) ON CONFLICT(attempt_id,question_id)
           DO UPDATE SET is_flagged=excluded.is_flagged""",
        (attempt_id, question_id, flagged),
    )
    get_db().commit()
    return jsonify({"is_flagged": bool(flagged)})


@student.post("/student/attempts/<int:attempt_id>/next-section")
@role_required(*PORTAL_ROLES)
def next_section(attempt_id):
    user = _student_user()
    track, _ = _student_track_state(user)
    attempt_row = _begin_action(attempt_id, user, track)
    if not attempt_row:
        return jsonify({"result_url": url_for("student.result", attempt_id=attempt_id)}), 410
    sections = _attempt_sections(attempt_id)
    remaining = [row for row in sections if row["section_order"] > attempt_row["current_section_order"]]
    db = get_db()
    if not remaining:
        db.execute("BEGIN IMMEDIATE")
        latest = _load_attempt(user, attempt_id, track)
        if latest and latest["status"] == "in_progress":
            _finalize_attempt(db, latest, "submitted")
        db.commit()
        return jsonify({"finished": True, "result_url": url_for("student.result", attempt_id=attempt_id)})
    following = remaining[0]
    deadline = attempt_row["server_deadline_at"]
    deadlines = _decode_json(attempt_row["section_deadlines_json"], {})
    if not isinstance(deadlines, dict):
        deadlines = {}
    if attempt_row["mode"] == "simulation":
        deadline = (_now() + timedelta(minutes=following["duration_minutes"] or attempt_row["duration_minutes"] or 60)).isoformat()
        deadlines[str(following["section_order"])] = deadline
    db.execute(
        """UPDATE exam_attempts SET current_section_order=?,server_deadline_at=?,
           section_deadlines_json=? WHERE id=? AND status='in_progress'""",
        (
            following["section_order"], deadline,
            json.dumps(deadlines, separators=(",", ":")), attempt_id,
        ),
    )
    db.commit()
    return jsonify({
        "next_url": url_for("student.attempt", attempt_id=attempt_id),
        "section_order": following["section_order"],
    })


@student.post("/student/attempts/<int:attempt_id>/submit")
@role_required(*PORTAL_ROLES)
def submit_attempt(attempt_id):
    user = _student_user()
    track, _ = _student_track_state(user)
    attempt_row = _load_attempt(user, attempt_id, track)
    if not attempt_row:
        abort(404)
    if attempt_row["status"] == "in_progress":
        db = get_db()
        db.execute("BEGIN IMMEDIATE")
        latest = _load_attempt(user, attempt_id, track)
        deadline = _parse_datetime(_attempt_deadline(latest)) if latest else None
        if latest and latest["status"] == "in_progress":
            _finalize_attempt(db, latest, "expired" if deadline and deadline <= _now() else "submitted")
        db.commit()
    if request.is_json:
        return jsonify({"result_url": url_for("student.result", attempt_id=attempt_id)})
    return redirect(url_for("student.result", attempt_id=attempt_id))


@student.post("/student/attempts/<int:attempt_id>/proctor-event")
@role_required(*PORTAL_ROLES)
def proctor_event(attempt_id):
    user = _student_user()
    track, _ = _student_track_state(user)
    attempt_row = _begin_action(attempt_id, user, track)
    if not attempt_row:
        return jsonify({"error": "This attempt is no longer active."}), 410
    if attempt_row["mode"] != "simulation":
        abort(403)
    payload = request.get_json(silent=True) or request.form
    event = payload.get("event")
    column = {
        "tab_switch": "tab_switch_count",
        "fullscreen_exit": "fullscreen_exit_count",
    }.get(event)
    if not column:
        return jsonify({"error": "Unsupported proctoring event."}), 400
    get_db().execute(
        f"UPDATE exam_attempts SET {column}={column}+1 WHERE id=? AND status='in_progress'",
        (attempt_id,),
    )
    get_db().commit()
    return jsonify({"recorded": True})


@student.post("/student/questions/<int:question_id>/flag")
@role_required(*PORTAL_ROLES)
def flag_question(question_id):
    user = _student_user()
    track, _ = _student_track_state(user)
    attempt_id = request.form.get("attempt_id") or request.args.get("attempt_id")
    if attempt_id:
        try:
            attempt_id = int(attempt_id)
        except (TypeError, ValueError):
            abort(400)
        attempt_row = _load_attempt(user, attempt_id, track)
        if not attempt_row:
            abort(404)
        question = _attempt_question(attempt_row, question_id)
        if not question:
            abort(404)
        if (
            attempt_row["status"] == "in_progress"
            and not attempt_row["allow_section_backtrack"]
            and question["section_order"] != attempt_row["current_section_order"]
        ):
            abort(403)
    else:
        exists = get_db().execute(
            "SELECT id FROM questions WHERE id=? AND track=? AND qa_status='published'",
            (question_id, track),
        ).fetchone()
        if not exists:
            abort(404)
        attempt_id = None
    reason = request.form.get("reason", "other")
    if reason not in FLAG_REASONS:
        abort(400)
    note = request.form.get("student_note", "").strip()
    if len(note) > 2000:
        abort(400)
    get_db().execute(
        """INSERT INTO question_flags
           (question_id,attempt_id,reported_by,reason,student_note,created_at)
           VALUES (?,?,?,?,?,?)""",
        (question_id, attempt_id, user["id"], reason, note or None, utcnow()),
    )
    get_db().commit()
    flash("Thank you. Your question report was sent to the review team.", "success")
    if attempt_id:
        return redirect(url_for("student.attempt", attempt_id=attempt_id))
    return redirect(request.referrer or url_for("student.missed"))


def _percentile_for(attempt):
    db = get_db()
    same_exam_count = db.execute(
        """SELECT COUNT(*) FROM exam_attempts WHERE status='submitted'
           AND score_pct IS NOT NULL AND exam_id=? AND id<>?""",
        (attempt["exam_id"], attempt["id"]),
    ).fetchone()[0]
    if same_exam_count >= 5:
        population_clause, params = "exam_id=? AND id<>?", (attempt["exam_id"], attempt["id"])
    else:
        population_clause, params = "track=? AND id<>?", (attempt["track"], attempt["id"])
    population = db.execute(
        f"""SELECT COUNT(*) FROM exam_attempts WHERE status='submitted'
            AND score_pct IS NOT NULL AND {population_clause}""",
        params,
    ).fetchone()[0]
    if population < 5 or attempt["score_pct"] is None:
        return None, population
    below = db.execute(
        f"""SELECT COUNT(*) FROM exam_attempts WHERE status='submitted'
            AND score_pct IS NOT NULL AND {population_clause} AND score_pct<?""",
        (*params, attempt["score_pct"]),
    ).fetchone()[0]
    tied = db.execute(
        f"""SELECT COUNT(*) FROM exam_attempts WHERE status='submitted'
            AND score_pct IS NOT NULL AND {population_clause} AND score_pct=?""",
        (*params, attempt["score_pct"]),
    ).fetchone()[0]
    percentile = round((below + tied / 2) / population * 100)
    return percentile, population


@student.route("/student/attempts/<int:attempt_id>/result", methods=["GET", "POST"])
@role_required(*PORTAL_ROLES)
def result(attempt_id):
    user = _student_user()
    track, dual = _student_track_state(user)
    attempt_row = _load_attempt(user, attempt_id, track)
    if not attempt_row:
        abort(404)
    if attempt_row["status"] == "in_progress":
        return redirect(url_for("student.attempt", attempt_id=attempt_id))
    review_error = None
    already_reviewed = get_db().execute(
        "SELECT id FROM student_reviews WHERE user_id=? AND track=? LIMIT 1",
        (user["id"], track),
    ).fetchone()
    days_left = _days_left(user)
    review_eligible = not already_reviewed and (
        (attempt_row["score_pct"] is not None and attempt_row["score_pct"] >= 80)
        or (days_left is not None and days_left < 0)
    )
    if request.method == "POST":
        if not review_eligible:
            abort(403)
        try:
            rating = int(request.form.get("rating", "0"))
            display_name = request.form.get("display_name", "").strip()[:80]
            quote = request.form.get("quote", "").strip()
            score_raw = request.form.get("score_achieved", "").strip()
            score = float(score_raw) if score_raw else None
            if rating < 1 or rating > 5 or not display_name or len(quote) > 1200:
                raise ValueError("Add a display name, a rating from 1 to 5, and a short review.")
            if score is not None and (not math.isfinite(score) or not 0 <= score <= 100):
                raise ValueError("The optional score must be between 0 and 100.")
            source = "post_high_score" if attempt_row["score_pct"] is not None and attempt_row["score_pct"] >= 80 else "post_exam_date"
            get_db().execute(
                """INSERT INTO student_reviews
                   (user_id,track,display_name,rating,score_achieved,quote,source_context,status,created_at)
                   VALUES (?,?,?,?,?,?,?,'pending',?)""",
                (
                    user["id"], track, display_name, rating, score, quote or None,
                    source, utcnow(),
                ),
            )
            get_db().commit()
            flash("Thanks for sharing. Your review is pending moderation and will not be public until approved.", "success")
            return redirect(url_for("student.result", attempt_id=attempt_id))
        except (TypeError, ValueError) as exc:
            review_error = str(exc)
    percentile, population = _percentile_for(attempt_row)
    answer_rows = get_db().execute(
        f"""SELECT q.id,q.question_type,q.stem_html,q.correct_answer_json,q.image_path,
                  q.passage_id,p.title AS passage_title,p.body_html AS passage_body,{_IMAGE_COLUMNS},
                  q.accepted_text_answers_json,q.hotspot_meta_json,q.rationale_concept,
                  q.rationale_steps,q.distractor_notes_json,q.mnemonic,q.is_unscored_pretest,
                  eq.points,eq.question_order,sa.selected_answer_json,sa.first_selected_json,
                  sa.answer_change_count,sa.time_spent_sec,sa.is_correct,sa.is_flagged,
                  eq.section_id,s.title AS section_title,COALESCE(s.section_order,1) AS section_order
           FROM exam_questions eq JOIN questions q ON q.id=eq.question_id
           LEFT JOIN exam_sections s ON s.id=eq.section_id
           LEFT JOIN passages p ON p.id=q.passage_id
           LEFT JOIN student_answers sa ON sa.question_id=q.id AND sa.attempt_id=?
           WHERE eq.exam_id=?
           ORDER BY COALESCE(s.section_order,1),eq.question_order,eq.id""",
        (attempt_id, attempt_row["exam_id"]),
    ).fetchall()
    review_questions = []
    for row in answer_rows:
        item = _attach_attempt_images(dict(row), attempt_id)
        item["correct_answer"] = _expected_for_grading(row)
        item["selected_answer"] = _decode_json(row["selected_answer_json"], None)
        item["first_selected"] = _decode_json(row["first_selected_json"], None)
        item["options"] = [
            dict(option) for option in get_db().execute(
                """SELECT option_key,text_html,is_correct,correct_order,distractor_rationale
                   FROM options WHERE question_id=? ORDER BY sort_order,id""",
                (row["id"],),
            ).fetchall()
        ]
        item["correct_answer_html"], item["selected_answer_html"] = _answer_display(
            row, item["options"], item["selected_answer"])
        item["distractor_notes_html"] = render_distractor_notes(
            row["distractor_notes_json"], row["question_type"], item["correct_answer"])
        if row["question_type"] == "ordered":
            item["ordered_review"] = ordered_review(item["correct_answer"], item["selected_answer"], item["options"])
        review_questions.append(item)
    review_groups = group_questions_by_passage(review_questions)
    review_questions = [
        question for group in review_groups for question in group["questions"]
    ]
    for jump_index, question in enumerate(review_questions, 1):
        question["jump_index"] = jump_index
    sections = _attempt_sections(attempt_id)
    return _render_portal(
        "student/result.html", f"Results: {attempt_row['exam_title']}",
        f"/student/attempts/{attempt_id}/result", user, track, dual,
        exam_attempt=attempt_row, questions=review_questions, review_groups=review_groups,
        sections=sections,
        percentile=percentile, percentile_population=population,
        review_eligible=review_eligible, already_reviewed=already_reviewed,
        review_error=review_error, days_left=days_left,
    )


def _report_data(attempt_id):
    viewer = get_db().execute(
        "SELECT * FROM users WHERE id=? AND is_active=1", (session["user_id"],)
    ).fetchone()
    if not viewer:
        abort(401)
    attempt = get_db().execute(
        """SELECT ea.*,e.title AS exam_title,e.exam_kind,e.pass_score_pct,
                  u.full_name AS student_name,u.email AS student_email
           FROM exam_attempts ea JOIN exams e ON e.id=ea.exam_id
           JOIN users u ON u.id=ea.user_id WHERE ea.id=?""",
        (attempt_id,),
    ).fetchone()
    if not attempt:
        abort(404)
    if viewer["role"] == "student" and attempt["user_id"] != viewer["id"]:
        abort(404)
    if attempt["status"] == "in_progress":
        abort(409)
    answer_rows = get_db().execute(
        f"""SELECT q.id,q.subject,q.subtopic,q.question_type,q.stem_html,
                  q.passage_id,p.title AS passage_title,p.body_html AS passage_body,
                  q.image_path,{_IMAGE_COLUMNS},
                  q.correct_answer_json,q.accepted_text_answers_json,q.hotspot_meta_json,
                  q.rationale_concept,q.rationale_steps,q.distractor_notes_json,q.mnemonic,q.is_unscored_pretest,
                  eq.section_id,eq.question_order,s.title AS section_title,
                  COALESCE(s.section_order,1) AS section_order,
                  sa.selected_answer_json,sa.answer_change_count,sa.time_spent_sec,sa.is_correct
           FROM exam_questions eq JOIN questions q ON q.id=eq.question_id
           LEFT JOIN exam_sections s ON s.id=eq.section_id
           LEFT JOIN passages p ON p.id=q.passage_id
           LEFT JOIN student_answers sa ON sa.attempt_id=? AND sa.question_id=q.id
           WHERE eq.exam_id=? AND q.track=?
           ORDER BY COALESCE(s.section_order,1),eq.question_order,eq.id""",
        (attempt_id, attempt["exam_id"], attempt["track"]),
    ).fetchall()
    questions = []
    for row in answer_rows:
        item = _attach_attempt_images(dict(row), attempt_id)
        item["selected_answer"] = _decode_json(item["selected_answer_json"], None)
        item["correct_answer"] = _expected_for_grading(row)
        options = get_db().execute(
            """SELECT option_key,text_html,is_correct,distractor_rationale
               FROM options WHERE question_id=? ORDER BY sort_order,id""", (row["id"],)
        ).fetchall()
        item["options"] = [dict(option) for option in options]
        item["correct_answer_html"], item["selected_answer_html"] = _answer_display(
            row, options, item["selected_answer"])
        item["correct_answer_display"], item["selected_answer_display"] = _answer_display(
            row, options, item["selected_answer"], formatter=answer_text)
        item["distractor_notes_html"] = render_distractor_notes(
            row["distractor_notes_json"], row["question_type"], item["correct_answer"])
        questions.append(item)
    groups = group_questions_by_passage(questions)
    questions = [question for group in groups for question in group["questions"]]
    for jump_index, question in enumerate(questions, 1):
        question["jump_index"] = jump_index
    return viewer, attempt, questions


@student.get("/student/attempts/<int:attempt_id>/report")
@role_required(*PORTAL_ROLES)
def attempt_report(attempt_id):
    viewer, attempt_row, questions = _report_data(attempt_id)
    report_track = attempt_row["track"]
    return _render_portal(
        "student/report.html", f"Score report: {attempt_row['exam_title']}",
        f"/student/attempts/{attempt_id}/report", viewer, report_track, False,
        exam_attempt=attempt_row, report_questions=questions,
        report_groups=group_questions_by_passage(questions),
        show_pretest=viewer["role"] != "student",
    )


def _pdf_plain_text(value, unicode_font):
    text = re.sub(r"<[^>]*>", " ", str(value or ""))
    text = html.unescape(text)
    replacements = {
        "÷": " divided by ", "×": " times ", "−": "-", "≤": " less than or equal to ",
        "≥": " greater than or equal to ", "°": " degrees", "—": " - ",
    }
    if not unicode_font:
        for symbol, replacement in replacements.items():
            text = text.replace(symbol, replacement)
        text = text.encode("ascii", "replace").decode("ascii")
    return re.sub(r"\s+", " ", text).strip()


@student.get("/student/attempts/<int:attempt_id>/report.pdf")
@role_required(*PORTAL_ROLES)
def attempt_report_pdf(attempt_id):
    viewer, attempt_row, questions = _report_data(attempt_id)
    import reportlab
    from reportlab.lib.enums import TA_CENTER
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer

    unicode_font = False
    font_path = Path(reportlab.__file__).parent / "fonts" / "Vera.ttf"
    if font_path.is_file():
        if "PrepReport" not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont("PrepReport", str(font_path)))
        font_name = "PrepReport"
        unicode_font = True
    else:
        font_name = "Helvetica"
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "ReportTitle", parent=styles["Title"], fontName=font_name,
        alignment=TA_CENTER, spaceAfter=12,
    )
    body_style = ParagraphStyle(
        "ReportBody", parent=styles["BodyText"], fontName=font_name,
        leading=14, spaceAfter=6,
    )
    heading_style = ParagraphStyle(
        "ReportHeading", parent=styles["Heading2"], fontName=font_name,
        spaceBefore=10, spaceAfter=6,
    )
    from xml.sax.saxutils import escape
    def paragraph(value, style=body_style):
        return Paragraph(escape(_pdf_plain_text(value, unicode_font)), style)

    buffer = io.BytesIO()
    document = SimpleDocTemplate(buffer, pagesize=letter, title="Exam score report")
    story = [
        Paragraph("PrepForNursingExams · Score Report", title_style),
        paragraph(attempt_row["exam_title"], heading_style),
        paragraph(f"Student: {attempt_row['student_name'] or attempt_row['student_email']}"),
        paragraph(f"Track: {track_label(attempt_row['track'])} · Mode: {attempt_row['mode']} · Status: {attempt_row['status']}"),
        paragraph(f"Score: {float(attempt_row['score_pct'] or 0):.1f}% · "
                  f"{attempt_row['correct_count']} correct of {attempt_row['scored_questions']} scored questions"),
        paragraph(f"Completed: {format_datetime(attempt_row['submitted_at'], current_app.config.get('DISPLAY_TIME_ZONE', 'Africa/Nairobi'))}"),
        Spacer(1, 8),
    ]
    for group in group_questions_by_passage(questions):
        if group["passage_body"]:
            story.append(paragraph(group["passage_title"] or "Reading passage", heading_style))
            for passage_paragraph in re.split(r"\n\s*\n", render_passage_text(group["passage_body"]).__html__()):
                story.append(paragraph(passage_paragraph))
        for question in group["questions"]:
            parts = []
            heading = f"Question {question['question_order']}"
            if viewer["role"] != "student":
                heading += f" · {'Unscored pretest' if question['is_unscored_pretest'] else 'Scored'}"
            parts.append(paragraph(heading, heading_style))
            parts.append(paragraph(question["stem_html"]))
            for option in question["options"]:
                markers = []
                selected = question["selected_answer"]
                if option["is_correct"]:
                    markers.append("Correct")
                if selected and (
                    (question["question_type"] == "mcq" and selected == option["option_key"])
                    or (question["question_type"] == "sata" and option["option_key"] in selected)
                ):
                    markers.append("Your choice")
                label = f"{option['option_key']}. {_pdf_plain_text(option['text_html'], unicode_font)}"
                if markers:
                    label += " [" + ", ".join(markers) + "]"
                parts.append(paragraph(label))
                if option.get("distractor_rationale") and not option["is_correct"]:
                    parts.append(paragraph(f"Why {option['option_key']} is wrong: {option['distractor_rationale']}"))
            parts.append(paragraph(f"Your answer: {question['selected_answer_display']}"))
            parts.append(paragraph(f"Correct answer: {question['correct_answer_display']}"))
            parts.append(paragraph(f"Time spent: {format_duration(question['time_spent_sec'])}"))
            if question["rationale_concept"]:
                parts.append(paragraph(f"Concept: {question['rationale_concept']}"))
            if question["rationale_steps"]:
                parts.append(paragraph(f"Rationale: {question['rationale_steps']}"))
            if question["distractor_notes_html"]:
                parts.append(paragraph(f"Why the wrong answers are wrong: {question['distractor_notes_html']}"))
            if question["mnemonic"]:
                parts.append(paragraph(f"Memory cue: {question['mnemonic']}"))
            story.append(KeepTogether(parts))
    document.build(story)
    response = make_response(buffer.getvalue())
    response.headers["Content-Type"] = "application/pdf"
    response.headers["Content-Disposition"] = f'attachment; filename="score-report-{attempt_id}.pdf"'
    return response


@student.route("/student/outcomes", methods=["GET", "POST"])
@role_required("student")
def outcomes():
    user = _student_user()
    track, _ = _student_track_state(user)
    error = None
    if request.method == "POST":
        track = request.form.get("track", track)
        if track not in TRACKS:
            abort(400)
        score_raw = request.form.get("official_score", "").strip()
        score = None
        try:
            if score_raw:
                score = float(score_raw)
                if not math.isfinite(score) or not 0 <= score <= 100:
                    raise ValueError
        except (TypeError, ValueError):
            flash("Enter a valid official score from 0 to 100.", "error")
            return redirect(url_for("student.outcomes"))
        pass_fail = request.form.get("pass_fail", "")
        if pass_fail not in {"pass", "fail", "pending", ""}:
            abort(400)
        test_date = request.form.get("test_date", "").strip()
        if test_date:
            try:
                date.fromisoformat(test_date)
            except ValueError:
                flash("Enter a valid test date.", "error")
                return redirect(url_for("student.outcomes"))
        consent = int(request.form.get("public_review_consent") == "1")
        get_db().execute(
            """INSERT INTO student_outcomes
               (user_id,track,official_score,pass_fail,test_date,public_review_consent,created_at)
               VALUES (?,?,?,?,?,?,?)""",
            (user["id"], track, score, pass_fail or None, test_date or None, consent, utcnow()),
        )
        get_db().commit()
        flash("Outcome saved privately. Public review consent does not publish your outcome automatically.", "success")
        return redirect(url_for("student.outcomes"))
    rows = get_db().execute(
        "SELECT * FROM student_outcomes WHERE user_id=? ORDER BY created_at DESC",
        (user["id"],),
    ).fetchall()
    return _render_portal(
        "student/outcomes.html", "Post-exam outcome", "/student/outcomes",
        user, track, _student_track_state(user)[1], outcomes=rows, tracks=sorted(TRACKS),
    )


@student.post("/student/reviews")
@role_required("student")
def submit_review():
    user = _student_user()
    track, _ = _student_track_state(user)
    try:
        attempt_id = int(request.form.get("attempt_id", ""))
    except (TypeError, ValueError):
        abort(400)
    attempt_row = _load_attempt(user, attempt_id, track)
    if not attempt_row or attempt_row["status"] == "in_progress":
        abort(404)
    already_reviewed = get_db().execute(
        "SELECT id FROM student_reviews WHERE user_id=? AND track=? LIMIT 1",
        (user["id"], track),
    ).fetchone()
    days_left = _days_left(user)
    eligible = not already_reviewed and (
        (attempt_row["score_pct"] is not None and attempt_row["score_pct"] >= 80)
        or (days_left is not None and days_left < 0)
    )
    if not eligible:
        abort(403)
    try:
        rating = int(request.form.get("rating", "0"))
        display_name = request.form.get("display_name", "").strip()[:80]
        quote = request.form.get("quote", "").strip()
        score_raw = request.form.get("score_achieved", "").strip()
        score = float(score_raw) if score_raw else None
        if rating < 1 or rating > 5 or not display_name or len(quote) > 1200:
            raise ValueError("Add a display name, a rating from 1 to 5, and a short review.")
        if score is not None and (not math.isfinite(score) or not 0 <= score <= 100):
            raise ValueError("The optional score must be between 0 and 100.")
    except (TypeError, ValueError) as exc:
        flash(str(exc), "warning")
        return redirect(url_for("student.result", attempt_id=attempt_id))
    source = (
        "post_high_score"
        if attempt_row["score_pct"] is not None and attempt_row["score_pct"] >= 80
        else "post_exam_date"
    )
    get_db().execute(
        """INSERT INTO student_reviews
           (user_id,track,display_name,rating,score_achieved,quote,source_context,status,created_at)
           VALUES (?,?,?,?,?,?,?,'pending',?)""",
        (
            user["id"], track, display_name, rating, score, quote or None,
            source, utcnow(),
        ),
    )
    get_db().commit()
    flash("Thanks for sharing. Your review is pending moderation and will not be public until approved.", "success")
    return redirect(url_for("student.result", attempt_id=attempt_id))
