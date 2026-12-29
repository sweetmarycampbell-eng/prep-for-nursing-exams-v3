import json
from datetime import date, datetime, time, timezone

import config
from grading import grade_question


READINESS_DISCLAIMER = "Practice readiness estimate — not an official ATI/Elsevier score."
HEATMAP_BANDS = (
    (60, "weak"),
    (75, "developing"),
    (85, "proficient"),
    (101, "mastered"),
)
MODE_WEIGHTS = {"tutor": 1.0, "timed": 1.25, "simulation": 1.5}
QUARTILES = (
    ("Q1", "0–25%"),
    ("Q2", "26–50%"),
    ("Q3", "51–75%"),
    ("Q4", "76–100%"),
)


def _rows(conn, query, params=()):
    cursor = conn.execute(query, params)
    names = [item[0] for item in cursor.description]
    return [
        dict(row) if hasattr(row, "keys") else dict(zip(names, row))
        for row in cursor.fetchall()
    ]


def _one(conn, query, params=()):
    rows = _rows(conn, query, params)
    return rows[0] if rows else None


def _json_value(value, default=None):
    if value in (None, ""):
        return default
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return default


def _answer_list(value):
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def _has_answer(value):
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, dict)):
        return bool(value)
    return True


def _expected_answer(question):
    answer = _json_value(question.get("correct_answer_json"))
    if question.get("question_type") == "mcq" and isinstance(answer, list):
        return answer[0] if answer else None
    if question.get("question_type") == "hotspot":
        return _json_value(question.get("hotspot_meta_json"), answer)
    return answer


def _fill_blank_values(question):
    saved = _json_value(question.get("accepted_text_answers_json"), [])
    tolerance = 1e-9
    if isinstance(saved, dict):
        accepted = saved.get("answers", [])
        if not isinstance(accepted, list):
            accepted = [accepted] if accepted not in (None, "") else []
        number = saved.get("numeric_value")
        if number not in (None, ""):
            accepted = [*accepted, str(number)]
        raw_tolerance = saved.get("numeric_tolerance")
        if raw_tolerance not in (None, ""):
            try:
                tolerance = float(raw_tolerance)
            except (TypeError, ValueError):
                tolerance = 1e-9
    else:
        accepted = saved if isinstance(saved, list) else [saved] if saved not in (None, "") else []
    return accepted, tolerance


def _grade(question, answer):
    accepted, tolerance = _fill_blank_values(question)
    result = grade_question(
        question["question_type"],
        answer,
        _expected_answer(question),
        accepted_answers=accepted,
        tolerance=tolerance,
    )
    return bool(result["is_correct"])


def _target_subjects(user, track):
    subjects = list(config.TRACK_SUBJECT_PRESETS.get(track, {}))
    if track != "hesi_a2":
        return subjects
    selected = _json_value(user.get("hesi_selected_subjects_json"), [])
    if not isinstance(selected, list):
        selected = []
    selected = [subject for subject in subjects if subject in selected]
    return selected or subjects


def _accuracy_band(accuracy):
    for upper, label in HEATMAP_BANDS:
        if accuracy < upper:
            return label
    return "mastered"


def _readiness_band(estimate, target):
    if target is None:
        if estimate >= 85:
            return "Target Ready"
        if estimate >= 75:
            return "Near Target"
        if estimate >= 60:
            return "Building Momentum"
        return "Not Yet Ready"
    if estimate >= target:
        return "Target Ready"
    if estimate >= target - 5:
        return "Near Target"
    if estimate >= target - 15:
        return "Building Momentum"
    return "Not Yet Ready"


def get_student_analytics(conn, user_id, track):
    """Return real, track-scoped practice analytics for one student.

    Readiness uses score_pct weighted by mode (tutor=1, timed=1.25,
    simulation=1.5) and recency (1 / (1 + 0.2 * prior_attempts)). The
    estimate is then multiplied by the fraction of required subjects covered.
    """
    user = _one(
        conn,
        """SELECT target_score_pct,hesi_selected_subjects_json
           FROM users WHERE id=?""",
        (user_id,),
    ) or {}
    target = user.get("target_score_pct")
    target = float(target) if target is not None else None
    required_subjects = _target_subjects(user, track)

    attempts = _rows(
        conn,
        """SELECT ea.id,ea.mode,ea.started_at,ea.submitted_at,ea.score_pct,
                  e.title,e.subject AS exam_subject
           FROM exam_attempts ea JOIN exams e ON e.id=ea.exam_id
           WHERE ea.user_id=? AND ea.track=? AND ea.status='submitted'
             AND ea.score_pct IS NOT NULL
           ORDER BY COALESCE(ea.submitted_at,ea.started_at),ea.id""",
        (user_id, track),
    )
    attempts_recent_first = list(reversed(attempts))
    weighted_sum = total_weight = 0.0
    for prior, attempt in enumerate(attempts_recent_first):
        recency_weight = 1 / (1 + 0.2 * prior)
        weight = MODE_WEIGHTS.get(attempt["mode"], 1.0) * recency_weight
        weighted_sum += float(attempt["score_pct"]) * weight
        total_weight += weight
    weighted_accuracy = weighted_sum / total_weight if total_weight else None

    exposure_rows = _rows(
        conn,
        """SELECT DISTINCT q.subject
           FROM exam_attempts ea
           JOIN exam_questions eq ON eq.exam_id=ea.exam_id
           JOIN questions q ON q.id=eq.question_id
           WHERE ea.user_id=? AND ea.track=? AND ea.status='submitted'
             AND q.track=? AND q.is_unscored_pretest=0""",
        (user_id, track, track),
    )
    covered_subjects = sorted(
        {row["subject"] for row in exposure_rows if row["subject"] in required_subjects}
    )
    coverage_factor = (
        len(covered_subjects) / len(required_subjects) if required_subjects else 0.0
    )
    estimate = (
        weighted_accuracy * coverage_factor
        if weighted_accuracy is not None
        else None
    )
    readiness = {
        "band": "Insufficient Data" if estimate is None else _readiness_band(estimate, target),
        "estimate_pct": round(estimate, 2) if estimate is not None else None,
        "weighted_accuracy_pct": round(weighted_accuracy, 2) if weighted_accuracy is not None else None,
        "target_score_pct": target,
        "target_margin_pct": round(estimate - target, 2) if estimate is not None and target is not None else None,
        "covered_subjects": covered_subjects,
        "required_subjects": required_subjects,
        "coverage_factor": round(coverage_factor, 4),
        "disclaimer": READINESS_DISCLAIMER,
        "formula": "Mode-weighted, recency-weighted submitted scores × covered required subjects / required subjects.",
    }

    score_trend = [
        {
            "date": (attempt["submitted_at"] or attempt["started_at"] or "")[:10],
            "title": attempt["title"],
            "mode": attempt["mode"],
            "score_pct": float(attempt["score_pct"]),
            "target_score_pct": target,
        }
        for attempt in attempts
    ]

    heatmap_rows = _rows(
        conn,
        """SELECT q.subject,q.subtopic,COUNT(*) AS total,
                  SUM(CASE WHEN sa.is_correct=1 THEN 1 ELSE 0 END) AS correct,
                  AVG(COALESCE(sa.time_spent_sec,0)) AS avg_time_sec
           FROM exam_attempts ea
           JOIN exam_questions eq ON eq.exam_id=ea.exam_id
           JOIN questions q ON q.id=eq.question_id
           JOIN student_answers sa
             ON sa.attempt_id=ea.id AND sa.question_id=q.id
           WHERE ea.user_id=? AND ea.track=? AND ea.status='submitted'
             AND q.track=? AND sa.is_correct IS NOT NULL AND q.is_unscored_pretest=0
             AND q.subtopic IS NOT NULL AND q.subtopic!=''
           GROUP BY q.subject,q.subtopic ORDER BY q.subject,q.subtopic""",
        (user_id, track, track),
    )
    heatmap = []
    for row in heatmap_rows:
        total = int(row["total"])
        correct = int(row["correct"] or 0)
        accuracy = correct / total * 100 if total else None
        heatmap.append({
            "subject": row["subject"],
            "subtopic": row["subtopic"],
            "total": total,
            "correct": correct,
            "accuracy_pct": round(accuracy, 2) if accuracy is not None else None,
            "avg_time_sec": round(float(row["avg_time_sec"] or 0), 2),
            "band": _accuracy_band(accuracy) if accuracy is not None else "insufficient data",
        })

    pacing_rows = _rows(
        conn,
        """SELECT q.id AS question_id,q.subject,q.subtopic,q.stem_html,
                  sa.time_spent_sec,sa.is_correct
           FROM exam_attempts ea
           JOIN exam_questions eq ON eq.exam_id=ea.exam_id
           JOIN questions q ON q.id=eq.question_id
           JOIN student_answers sa
             ON sa.attempt_id=ea.id AND sa.question_id=q.id
           WHERE ea.user_id=? AND ea.track=? AND ea.status='submitted'
             AND q.track=? AND q.is_unscored_pretest=0 AND sa.is_correct IS NOT NULL""",
        (user_id, track, track),
    )
    pacing_quadrant = {
        "target_sec_per_question": 75,
        "fast_right": 0,
        "slow_right": 0,
        "fast_wrong": 0,
        "slow_wrong": 0,
        "points": [],
    }
    for row in pacing_rows:
        seconds = max(0, int(row["time_spent_sec"] or 0))
        fast = seconds <= pacing_quadrant["target_sec_per_question"]
        correct = bool(row["is_correct"])
        key = ("fast_" if fast else "slow_") + ("right" if correct else "wrong")
        pacing_quadrant[key] += 1
        pacing_quadrant["points"].append({
            "question_id": row["question_id"],
            "subject": row["subject"],
            "subtopic": row["subtopic"],
            "time_sec": seconds,
            "correct": correct,
            "quadrant": key,
        })
    pacing_quadrant["scatter_points"] = pacing_quadrant.pop("points")

    fatigue_attempt_rows = _rows(
        conn,
        """SELECT ea.id AS attempt_id,eq.question_id,eq.question_order,
                  sa.is_correct,q.is_unscored_pretest
           FROM exam_attempts ea
           JOIN exam_questions eq ON eq.exam_id=ea.exam_id
           JOIN questions q ON q.id=eq.question_id
           LEFT JOIN student_answers sa
             ON sa.attempt_id=ea.id AND sa.question_id=q.id
           WHERE ea.user_id=? AND ea.track=? AND ea.status='submitted'
             AND q.track=? AND q.is_unscored_pretest=0
           ORDER BY ea.id,eq.question_order,eq.id""",
        (user_id, track, track),
    )
    answers_by_attempt = {}
    for row in fatigue_attempt_rows:
        answers_by_attempt.setdefault(row["attempt_id"], []).append(row)
    fatigue_counts = [{"total": 0, "correct": 0} for _ in range(4)]
    qualifying_attempts = 0
    for rows in answers_by_attempt.values():
        if len(rows) < 4:
            continue
        qualifying_attempts += 1
        count = len(rows)
        for index, row in enumerate(rows):
            quartile = min(3, index * 4 // count)
            if row["is_correct"] is not None:
                fatigue_counts[quartile]["total"] += 1
                fatigue_counts[quartile]["correct"] += int(row["is_correct"] == 1)
    fatigue_curve = []
    for index, (label, range_label) in enumerate(QUARTILES):
        bucket = fatigue_counts[index]
        total = bucket["total"]
        fatigue_curve.append({
            "quartile": label,
            "range": range_label,
            "total": total,
            "correct": bucket["correct"],
            "accuracy_pct": round(bucket["correct"] / total * 100, 2) if total else None,
        })

    change_rows = _rows(
        conn,
        """SELECT q.question_type,q.correct_answer_json,q.accepted_text_answers_json,
                  q.hotspot_meta_json,sa.first_selected_json,sa.selected_answer_json
           FROM student_answers sa
           JOIN exam_attempts ea ON ea.id=sa.attempt_id
           JOIN questions q ON q.id=sa.question_id
           WHERE ea.user_id=? AND ea.track=? AND ea.status='submitted'
             AND q.is_unscored_pretest=0 AND sa.answer_change_count>0
               AND q.track=?
             AND sa.first_selected_json IS NOT NULL
             AND sa.selected_answer_json IS NOT NULL""",
        (user_id, track, track),
    )
    answer_changes = {
        "wrong_to_right": 0,
        "right_to_wrong": 0,
        "wrong_to_wrong": 0,
        "right_to_right": 0,
    }
    for row in change_rows:
        question = {
            "question_type": row["question_type"],
            "correct_answer_json": row["correct_answer_json"],
            "accepted_text_answers_json": row["accepted_text_answers_json"],
            "hotspot_meta_json": row["hotspot_meta_json"],
        }
        first = _json_value(row["first_selected_json"])
        final = _json_value(row["selected_answer_json"])
        first_correct = _grade(question, first)
        final_correct = _grade(question, final)
        category = (
            "right_to_right" if first_correct and final_correct else
            "right_to_wrong" if first_correct else
            "wrong_to_right" if final_correct else
            "wrong_to_wrong"
        )
        answer_changes[category] += 1
    answer_changes["total"] = sum(answer_changes.values())

    return {
        "readiness": readiness,
        "score_trend": score_trend,
        "heatmap": heatmap,
        "pacing_quadrant": pacing_quadrant,
        "fatigue_curve": fatigue_curve,
        "fatigue_attempts": qualifying_attempts,
        "answer_changes": answer_changes,
        "submitted_attempts": len(attempts),
    }


def _question_alerts(times_shown, p_value_pct, open_flags):
    alerts = []
    if times_shown >= 5 and p_value_pct is not None:
        if p_value_pct < 25:
            alerts.append("possible_bad_key")
        if p_value_pct > 95:
            alerts.append("too_easy")
    if open_flags:
        alerts.append("flagged")
    return alerts


def get_question_psychometrics(conn, filters=None):
    filters = filters or {}
    where = []
    params = []
    track = filters.get("track", "")
    subject = filters.get("subject", "")
    question_type = filters.get("question_type", "")
    if track in config.TRACK_SUBJECT_PRESETS:
        where.append("q.track=?")
        params.append(track)
    if subject:
        where.append("q.subject=?")
        params.append(subject)
    if question_type in {"mcq", "sata", "fill_blank", "ordered", "hotspot"}:
        where.append("q.question_type=?")
        params.append(question_type)
    where_sql = "WHERE " + " AND ".join(where) if where else ""
    rows = _rows(
        conn,
        f"""WITH exposures AS (
              SELECT eq.question_id,ea.id AS attempt_id,sa.is_correct,
                     sa.time_spent_sec,sa.answer_change_count
              FROM exam_questions eq
              JOIN exam_attempts ea ON ea.exam_id=eq.exam_id AND ea.status='submitted'
              JOIN questions exposed_q ON exposed_q.id=eq.question_id
              LEFT JOIN student_answers sa
                ON sa.attempt_id=ea.id AND sa.question_id=eq.question_id
              WHERE exposed_q.is_unscored_pretest=0
            ), open_flags AS (
              SELECT question_id,COUNT(*) AS open_flags
              FROM question_flags WHERE status='open' GROUP BY question_id
            )
            SELECT q.id,q.track,q.subject,q.subtopic,q.question_type,q.stem_html,
                   COUNT(x.attempt_id) AS times_shown,
                   SUM(CASE WHEN x.is_correct=1 THEN 1 ELSE 0 END) AS correct_count,
                   AVG(x.time_spent_sec) AS avg_time_sec,
                   SUM(CASE WHEN x.answer_change_count>0 THEN 1 ELSE 0 END) AS changed_count,
                   COALESCE(f.open_flags,0) AS open_flags
            FROM questions q
            LEFT JOIN exposures x ON x.question_id=q.id
            LEFT JOIN open_flags f ON f.question_id=q.id
            {where_sql}
            GROUP BY q.id
            ORDER BY q.track,q.subject,q.id""",
        params,
    )
    alert_filter = filters.get("alert", "all")
    results = []
    for row in rows:
        shown = int(row["times_shown"] or 0)
        correct = int(row["correct_count"] or 0)
        p_value = correct / shown * 100 if shown else None
        open_flags = int(row["open_flags"] or 0)
        alerts = _question_alerts(shown, p_value, open_flags)
        if alert_filter in {"possible_bad_key", "too_easy", "flagged"} and alert_filter not in alerts:
            continue
        item = {
            **row,
            "times_shown": shown,
            "correct_count": correct,
            "p_value_pct": round(p_value, 2) if p_value is not None else None,
            "avg_time_sec": round(float(row["avg_time_sec"]), 2) if row["avg_time_sec"] is not None else None,
            "changed_count": int(row["changed_count"] or 0),
            "change_rate_pct": round(int(row["changed_count"] or 0) / shown * 100, 2) if shown else None,
            "open_flags": open_flags,
            "alerts": alerts,
        }
        results.append(item)
    return results


def get_question_distractors(conn, question_id):
    question = _one(
        conn,
        """SELECT id,question_type,is_unscored_pretest
           FROM questions WHERE id=?""",
        (question_id,),
    )
    if not question or question["question_type"] not in {"mcq", "sata"}:
        return {"question_id": question_id, "question_type": question["question_type"] if question else None,
                "total_responses": 0, "options": [], "by_option": {}}
    option_rows = _rows(
        conn,
        """SELECT option_key,text_html,is_correct,sort_order
           FROM options WHERE question_id=? ORDER BY sort_order,id""",
        (question_id,),
    )
    answer_rows = _rows(
        conn,
        """SELECT sa.selected_answer_json
           FROM student_answers sa
           JOIN exam_attempts ea ON ea.id=sa.attempt_id AND ea.status='submitted'
           JOIN questions q ON q.id=sa.question_id AND q.is_unscored_pretest=0
           WHERE sa.question_id=? AND sa.selected_answer_json IS NOT NULL""",
        (question_id,),
    )
    counts = {row["option_key"]: 0 for row in option_rows}
    total_responses = 0
    for row in answer_rows:
        answer = _json_value(row["selected_answer_json"])
        if not _has_answer(answer):
            continue
        total_responses += 1
        selected = _answer_list(answer)
        for key in set(selected):
            if key in counts:
                counts[key] += 1
    options = [
        {
            **row,
            "count": counts[row["option_key"]],
            "pct": round(counts[row["option_key"]] / total_responses * 100, 2) if total_responses else None,
        }
        for row in option_rows
    ]
    return {
        "question_id": question_id,
        "question_type": question["question_type"],
        "total_responses": total_responses,
        "options": options,
        "by_option": {
            row["option_key"]: {
                "count": counts[row["option_key"]],
                "pct": round(counts[row["option_key"]] / total_responses * 100, 2) if total_responses else None,
            }
            for row in option_rows
        },
    }


def _parse_expiry(value):
    if not value:
        return None
    try:
        if len(str(value)) == 10:
            return datetime.combine(date.fromisoformat(value), time.max, tzinfo=timezone.utc)
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _currently_unlocked(user, now):
    if user["plan_tier"] == "paid":
        expiry = _parse_expiry(user["access_expires_at"])
        if not user["access_expires_at"] or (expiry and expiry >= now):
            return True
    grants = _json_value(user["active_track_access_json"], [])
    if not isinstance(grants, list):
        return False
    for grant in grants:
        if isinstance(grant, str) and grant in config.TRACK_SUBJECT_PRESETS:
            return True
        if isinstance(grant, dict) and grant.get("track") in config.TRACK_SUBJECT_PRESETS:
            expiry = _parse_expiry(grant.get("expires_at"))
            if not grant.get("expires_at") or (expiry and expiry >= now):
                return True
    return False


def get_revenue_and_funnel(conn):
    registered = _one(
        conn, "SELECT COUNT(*) AS count FROM users WHERE role='student'"
    )["count"]
    started = _one(
        conn,
        """SELECT COUNT(DISTINCT user_id) AS count FROM exam_attempts
           WHERE user_id IN (SELECT id FROM users WHERE role='student')""",
    )["count"]
    completed = _one(
        conn,
        """SELECT COUNT(DISTINCT ea.user_id) AS count FROM exam_attempts ea
           JOIN users u ON u.id=ea.user_id
           WHERE u.role='student' AND ea.status='submitted'""",
    )["count"]
    now = datetime.now(timezone.utc)
    students = _rows(
        conn,
        """SELECT plan_tier,access_expires_at,active_track_access_json
           FROM users WHERE role='student'""",
    )
    paid = sum(_currently_unlocked(user, now) for user in students)
    funnel = []
    for label, count in (
        ("Registered students", registered),
        ("Started at least one attempt", started),
        ("Completed at least one attempt", completed),
        ("Paid or unlocked students", paid),
    ):
        funnel.append({
            "label": label,
            "count": int(count),
            "conversion_pct": round(count / registered * 100, 2) if registered else None,
        })

    currency_totals = {
        currency: {"amount_minor": 0, "amount": 0.0, "transactions": 0, "by_track": {}, "by_plan": {}}
        for currency in ("USD", "KES")
    }
    payment_rows = _rows(
        conn,
        """SELECT currency,track,plan_name,SUM(amount_minor) AS amount_minor,COUNT(*) AS transactions
           FROM payments WHERE status='success'
           GROUP BY currency,track,plan_name ORDER BY currency,track,plan_name""",
    )
    for row in payment_rows:
        currency = row["currency"]
        if currency not in currency_totals:
            continue
        amount_minor = int(row["amount_minor"] or 0)
        total = currency_totals[currency]
        total["amount_minor"] += amount_minor
        total["transactions"] += int(row["transactions"] or 0)
        total["by_track"].setdefault(row["track"], {"amount_minor": 0, "transactions": 0})
        total["by_track"][row["track"]]["amount_minor"] += amount_minor
        total["by_track"][row["track"]]["transactions"] += int(row["transactions"] or 0)
        plan = row["plan_name"] or "Unspecified plan"
        total["by_plan"].setdefault(plan, {"amount_minor": 0, "transactions": 0})
        total["by_plan"][plan]["amount_minor"] += amount_minor
        total["by_plan"][plan]["transactions"] += int(row["transactions"] or 0)
    for total in currency_totals.values():
        total["amount"] = total["amount_minor"] / 100

    transactions = _rows(
        conn,
        """SELECT p.id,p.reference,p.track,p.plan_name,p.amount_minor,p.currency,
                  p.status,p.created_at,u.email
           FROM payments p LEFT JOIN users u ON u.id=p.user_id
           ORDER BY p.created_at DESC,p.id DESC LIMIT 200""",
    )
    return {
        "funnel": funnel,
        "currency_totals": currency_totals,
        "transactions": transactions,
    }
