import csv
import io
import json
import secrets
from datetime import datetime, timedelta, timezone

import pytest

from analytics import (
    get_question_distractors,
    get_question_psychometrics,
    get_revenue_and_funnel,
    get_student_analytics,
)
from db import get_db, utcnow


def _user(app, role="student", track="teas7", **fields):
    with app.app_context():
        db = get_db()
        cursor = db.execute(
            """INSERT INTO users
               (email,role,primary_track,active_track_access_json,plan_tier,
                target_exam_date,target_score_pct,hesi_selected_subjects_json,
                referral_code,active_session_token,created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (
                f"{secrets.token_hex(6)}@example.test", role, track,
                json.dumps(fields.get("grants", [])), fields.get("plan_tier", "free"),
                fields.get("target_exam_date"), fields.get("target_score_pct"),
                json.dumps(fields.get("hesi_subjects", []), ensure_ascii=False),
                fields.get("referral_code"), secrets.token_urlsafe(24), utcnow(),
            ),
        )
        db.commit()
        user = db.execute("SELECT id,active_session_token FROM users WHERE id=?", (cursor.lastrowid,)).fetchone()
        return user["id"], user["active_session_token"]


def _login(client, user_id, token, role="student"):
    with client.session_transaction() as browser_session:
        browser_session["user_id"] = user_id
        browser_session["session_token"] = token
        browser_session["role"] = role


def _question(db, *, track="teas7", subject="Reading", subtopic="Main idea",
              correct="A", kind="mcq", unscored=0):
    now = utcnow()
    cursor = db.execute(
        """INSERT INTO questions
           (track,subject,subtopic,question_type,stem_html,correct_answer_json,
            accepted_text_answers_json,hotspot_meta_json,rationale_concept,
            rationale_steps,mnemonic,is_unscored_pretest,qa_status,created_at,updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            track, subject, subtopic, kind, f"<p>{subject} stem ÷ × − ≤ ≥ ° —</p>",
            json.dumps([correct] if kind == "mcq" else [correct]),
            json.dumps(["H₂O"] if kind == "fill_blank" else []),
            json.dumps([{"x": 20, "y": 20, "width": 20, "height": 20}]),
            "Concept ÷ × − ≤ ≥ ° —", "Rationale H₂O", "Memory cue",
            unscored, "published", now, now,
        ),
    )
    question_id = cursor.lastrowid
    for index, key in enumerate(("A", "B", "C", "D")):
        db.execute(
            """INSERT INTO options(question_id,option_key,text_html,is_correct,sort_order)
               VALUES (?,?,?,?,?)""",
            (question_id, key, f"Choice {key}", int(key == correct), index),
        )
    return question_id


def _exam(db, question_ids, track="teas7"):
    now = utcnow()
    cursor = db.execute(
        """INSERT INTO exams
           (track,title,slug,exam_kind,pass_score_pct,is_free,is_published,created_at,updated_at)
           VALUES (?,?,?,'practice_ladder',75,1,1,?,?)""",
        (track, "Analytics practice", "analytics-" + secrets.token_hex(5), now, now),
    )
    exam_id = cursor.lastrowid
    for order, question_id in enumerate(question_ids, 1):
        db.execute(
            """INSERT INTO exam_questions(exam_id,question_id,question_order,points)
               VALUES (?,?,?,1)""",
            (exam_id, question_id, order),
        )
    return exam_id


def _attempt(db, user_id, exam_id, track, score, mode, submitted_at):
    return db.execute(
        """INSERT INTO exam_attempts
           (user_id,exam_id,track,mode,status,started_at,submitted_at,score_pct,
            total_questions,scored_questions)
           VALUES (?,?,?,?,'submitted',?,?,?,4,4)""",
        (user_id, exam_id, track, mode, submitted_at, submitted_at, score),
    ).lastrowid


def test_student_analytics_empty_state_has_no_fabricated_values(app):
    user_id, _ = _user(app, target_score_pct=85)
    with app.app_context():
        data = get_student_analytics(get_db(), user_id, "teas7")
    assert data["submitted_attempts"] == 0
    assert data["readiness"]["band"] == "Insufficient Data"
    assert data["readiness"]["estimate_pct"] is None
    assert data["score_trend"] == []
    assert data["heatmap"] == []
    assert data["pacing_quadrant"]["scatter_points"] == []
    assert all(row["accuracy_pct"] is None for row in data["fatigue_curve"])
    assert data["answer_changes"]["total"] == 0


def test_empty_revenue_funnel_returns_real_zero_counts_and_no_conversion_rate(app):
    with app.app_context():
        report = get_revenue_and_funnel(get_db())
    assert [step["count"] for step in report["funnel"]] == [0, 0, 0, 0]
    assert all(step["conversion_pct"] is None for step in report["funnel"])
    assert report["currency_totals"]["USD"]["amount"] == 0
    assert report["currency_totals"]["KES"]["amount"] == 0
    assert report["transactions"] == []


def test_student_analytics_exact_readiness_heatmap_pacing_fatigue_and_changes(app):
    user_id, _ = _user(app, target_score_pct=80)
    subjects = ["Reading", "Mathematics", "Science", "English & Language Usage"]
    with app.app_context():
        db = get_db()
        questions = [
            _question(db, subject=subject, subtopic=f"Topic {index}", correct="A")
            for index, subject in enumerate(subjects)
        ]
        aux_questions = [
            _question(db, subject=subject, subtopic=f"Change {index}", correct=correct)
            for index, (subject, correct) in enumerate(zip(subjects, ["A", "B", "A", "B"]))
        ]
        exam_id = _exam(db, questions)
        old_time = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
        new_time = datetime.now(timezone.utc).isoformat()
        first_attempt = _attempt(db, user_id, exam_id, "teas7", 50, "timed", old_time)
        second_attempt = _attempt(db, user_id, exam_id, "teas7", 100, "simulation", new_time)
        patterns = [
            (first_attempt, [1, 0, 1, 0], [20, 20, 40, 100]),
            (second_attempt, [1, 1, 1, 1], [10, 100, 30, 120]),
        ]
        for attempt_id, correct_values, times in patterns:
            for question_id, is_correct, seconds in zip(questions, correct_values, times):
                db.execute(
                    """INSERT INTO student_answers
                       (attempt_id,question_id,selected_answer_json,first_selected_json,
                        is_correct,time_spent_sec,answer_change_count)
                       VALUES (?,?,?,?,?,?,0)""",
                    (attempt_id, question_id, json.dumps("A" if is_correct else "B"),
                     json.dumps("A" if is_correct else "B"), is_correct, seconds),
                )
        change_pairs = [("B", "A"), ("B", "A"), ("B", "B"), ("B", "B")]
        for question_id, (first, final) in zip(aux_questions, change_pairs):
            db.execute(
                """INSERT INTO student_answers
                   (attempt_id,question_id,selected_answer_json,first_selected_json,
                    answer_change_count,is_correct,time_spent_sec)
                   VALUES (?,?,?,?,1,1,1)""",
                (second_attempt, question_id, json.dumps(final), json.dumps(first)),
            )
        db.commit()
        data = get_student_analytics(db, user_id, "teas7")

    expected_weighted = (100 * 1.5 + 50 * (1.25 / 1.2)) / (1.5 + 1.25 / 1.2)
    assert data["readiness"]["estimate_pct"] == round(expected_weighted, 2)
    assert data["readiness"]["coverage_factor"] == 1
    assert data["readiness"]["target_score_pct"] == 80
    assert len(data["score_trend"]) == 2
    heatmap = {row["subject"]: row for row in data["heatmap"]}
    assert [heatmap[subject]["accuracy_pct"] for subject in subjects] == [100, 50, 100, 50]
    assert [heatmap[subject]["band"] for subject in subjects] == ["mastered", "weak", "mastered", "weak"]
    assert heatmap["Mathematics"]["avg_time_sec"] == 60
    pacing = data["pacing_quadrant"]
    assert (pacing["fast_right"], pacing["slow_right"], pacing["fast_wrong"], pacing["slow_wrong"]) == (4, 2, 1, 1)
    assert len(pacing["scatter_points"]) == 8
    assert [row["accuracy_pct"] for row in data["fatigue_curve"]] == [100, 50, 100, 50]
    assert data["answer_changes"] == {
        "wrong_to_right": 1, "right_to_wrong": 1, "wrong_to_wrong": 1,
        "right_to_right": 1, "total": 4,
    }


def test_question_psychometrics_distractors_and_alerts_are_exact(app):
    user_id, _ = _user(app)
    with app.app_context():
        db = get_db()
        question_id = _question(db, correct="A")
        exam_id = _exam(db, [question_id])
        for index in range(6):
            attempt_id = _attempt(
                db, user_id, exam_id, "teas7", 100 if index == 0 else 0,
                "timed", (datetime.now(timezone.utc) + timedelta(seconds=index)).isoformat(),
            )
            db.execute(
                """INSERT INTO student_answers
                   (attempt_id,question_id,selected_answer_json,is_correct,
                    time_spent_sec,answer_change_count)
                   VALUES (?,?,?,?,?,?)""",
                (attempt_id, question_id, json.dumps("A" if index == 0 else "B"),
                 int(index == 0), 30 + index, int(index > 2)),
            )
        easy_question_id = _question(db, subject="Science", correct="A")
        easy_exam_id = _exam(db, [easy_question_id])
        for index in range(5):
            attempt_id = _attempt(
                db, user_id, easy_exam_id, "teas7", 100, "timed",
                (datetime.now(timezone.utc) + timedelta(minutes=index)).isoformat(),
            )
            db.execute(
                """INSERT INTO student_answers
                   (attempt_id,question_id,selected_answer_json,is_correct,time_spent_sec)
                   VALUES (?,?,?,1,20)""",
                (attempt_id, easy_question_id, json.dumps("A")),
            )
        db.execute(
            """INSERT INTO question_flags(question_id,reported_by,reason,created_at)
               VALUES (?,?,'answer_key',?)""",
            (question_id, user_id, utcnow()),
        )
        db.commit()
        metrics = get_question_psychometrics(db, {"track": "teas7", "alert": "possible_bad_key"})
        easy_metrics = get_question_psychometrics(db, {"track": "teas7", "alert": "too_easy"})
        distractors = get_question_distractors(db, question_id)
    assert len(metrics) == 1
    assert metrics[0]["times_shown"] == 6
    assert metrics[0]["p_value_pct"] == round(100 / 6, 2)
    assert metrics[0]["avg_time_sec"] == 32.5
    assert metrics[0]["change_rate_pct"] == 50
    assert metrics[0]["open_flags"] == 1
    assert metrics[0]["alerts"] == ["possible_bad_key", "flagged"]
    easy_item = next(item for item in easy_metrics if item["id"] == easy_question_id)
    assert easy_item["times_shown"] == 5
    assert easy_item["p_value_pct"] == 100
    assert "too_easy" in easy_item["alerts"]
    assert distractors["total_responses"] == 6
    assert distractors["by_option"]["A"] == {"count": 1, "pct": round(100 / 6, 2)}
    assert distractors["by_option"]["B"] == {"count": 5, "pct": round(500 / 6, 2)}


def test_leitner_review_advances_resets_and_renders_new_box_immediately(app):
    client = app.test_client()
    user_id, token = _user(app)
    _login(client, user_id, token)
    with app.app_context():
        db = get_db()
        question_id = _question(db)
        now = utcnow()
        queue_id = db.execute(
            """INSERT INTO missed_queue
               (user_id,question_id,track,subject,leitner_box,last_missed_at,next_review_at)
               VALUES (?,?,'teas7','Reading',1,?,?)""",
            (user_id, question_id, now, now),
        ).lastrowid
        db.commit()
    for expected_box in range(2, 6):
        with app.app_context():
            get_db().execute(
                "UPDATE missed_queue SET next_review_at=? WHERE id=?",
                (utcnow(), queue_id),
            )
            get_db().commit()
        response = client.post(
            "/student/missed/review",
            json={"queue_id": queue_id, "answer": "A", "subject": "Reading"},
        )
        assert response.status_code == 200
        assert f"Box {expected_box}" in response.get_data(as_text=True)
        with app.app_context():
            row = get_db().execute("SELECT * FROM missed_queue WHERE id=?", (queue_id,)).fetchone()
            assert row["leitner_box"] == expected_box
    assert "Mastered" in response.get_data(as_text=True)
    with app.app_context():
        db = get_db()
        question_id = _question(db, subject="Science", correct="A")
        now = utcnow()
        wrong_queue = db.execute(
            """INSERT INTO missed_queue
               (user_id,question_id,track,subject,leitner_box,consecutive_correct,last_missed_at,next_review_at)
               VALUES (?,?,'teas7','Science',4,3,?,?)""",
            (user_id, question_id, now, now),
        ).lastrowid
        db.commit()
    wrong = client.post(
        "/student/missed/review",
        json={"queue_id": wrong_queue, "answer": "B", "subject": "Science"},
    )
    assert wrong.status_code == 200
    assert "returned to Box 1" in wrong.get_data(as_text=True)
    with app.app_context():
        row = get_db().execute("SELECT * FROM missed_queue WHERE id=?", (wrong_queue,)).fetchone()
        assert row["leitner_box"] == 1
        assert row["consecutive_correct"] == 0
        assert row["is_mastered"] == 0


@pytest.mark.parametrize(
    ("kind", "answer", "expected"),
    [
        ("mcq", "A", None),
        ("sata", ["A", "B"], ["A", "B"]),
        ("fill_blank", "H₂O", None),
        ("ordered", ["B", "A", "C", "D"], ["B", "A", "C", "D"]),
        ("hotspot", {"x": 25, "y": 25}, None),
    ],
)
def test_leitner_review_grades_all_question_types(app, kind, answer, expected):
    user_id, token = _user(app)
    client = app.test_client()
    _login(client, user_id, token)
    with app.app_context():
        db = get_db()
        question_id = _question(db, kind=kind)
        if expected is not None:
            db.execute(
                "UPDATE questions SET correct_answer_json=? WHERE id=?",
                (json.dumps(expected), question_id),
            )
        now = utcnow()
        queue_id = db.execute(
            """INSERT INTO missed_queue
               (user_id,question_id,track,subject,last_missed_at,next_review_at)
               VALUES (?,?,'teas7','Reading',?,?)""",
            (user_id, question_id, now, now),
        ).lastrowid
        db.commit()
    if kind in {"mcq", "sata"}:
        review_html = client.get("/student/missed/review?subject=Reading").get_data(as_text=True)
        assert 'class="exam-options student-review-options"' in review_html
        assert 'class="exam-option student-review-option"' in review_html
    response = client.post(
        "/student/missed/review",
        json={"queue_id": queue_id, "answer": answer, "subject": "Reading"},
    )
    assert response.status_code == 200
    assert "Correct — now in Box 2" in response.get_data(as_text=True)


def test_printable_report_pdf_ownership_and_admin_examiner_revenue_rbac(app):
    student_id, student_token = _user(app)
    client = app.test_client()
    _login(client, student_id, student_token)
    with app.app_context():
        db = get_db()
        question_id = _question(db)
        exam_id = _exam(db, [question_id])
        submitted_at = utcnow()
        attempt_id = _attempt(db, student_id, exam_id, "teas7", 100, "timed", submitted_at)
        db.execute(
            """INSERT INTO student_answers
               (attempt_id,question_id,selected_answer_json,is_correct,time_spent_sec)
               VALUES (?,?,?,1,18)""",
            (attempt_id, question_id, json.dumps("A")),
        )
        db.commit()
    html_response = client.get(f"/student/attempts/{attempt_id}/report")
    pdf_response = client.get(f"/student/attempts/{attempt_id}/report.pdf")
    assert html_response.status_code == 200
    assert "Score Report" in html_response.get_data(as_text=True)
    assert pdf_response.status_code == 200
    assert pdf_response.data.startswith(b"%PDF")
    assert pdf_response.headers["Content-Type"] == "application/pdf"
    other_id, other_token = _user(app)
    other_client = app.test_client()
    _login(other_client, other_id, other_token)
    assert other_client.get(f"/student/attempts/{attempt_id}/report").status_code == 404
    assert other_client.get(f"/student/attempts/{attempt_id}/report.pdf").status_code == 404

    examiner_id, examiner_token = _user(app, role="examiner", track="teas7")
    examiner = app.test_client()
    _login(examiner, examiner_id, examiner_token, role="examiner")
    assert examiner.get("/admin/analytics").status_code == 200
    assert examiner.get(f"/admin/analytics/questions/{question_id}/distractors").status_code == 200
    assert examiner.get("/admin/revenue").status_code == 403
    assert examiner.get("/admin/revenue/export.csv").status_code == 403


def test_revenue_funnel_separates_currencies_and_csv_sanitizes_cells(app):
    admin_id, admin_token = _user(app, role="admin", track="teas7")
    client = app.test_client()
    _login(client, admin_id, admin_token, role="admin")
    with app.app_context():
        db = get_db()
        now = utcnow()
        db.execute(
            """INSERT INTO payments
               (user_id,reference,track,plan_name,amount_minor,currency,access_days,status,created_at)
               VALUES (?, '=unsafe-reference','teas7','Starter, Basic',12500,'USD',30,'success',?)""",
            (admin_id, now),
        )
        db.execute(
            """INSERT INTO payments
               (user_id,reference,track,plan_name,amount_minor,currency,access_days,status,created_at)
               VALUES (?, 'KES-reference','hesi_a2','Plus',450000,'KES',60,'success',?)""",
            (admin_id, now),
        )
        db.commit()
        report = get_revenue_and_funnel(db)
    assert report["currency_totals"]["USD"]["amount"] == 125
    assert report["currency_totals"]["KES"]["amount"] == 4500
    assert report["currency_totals"]["USD"]["by_track"]["teas7"]["amount_minor"] == 12500
    assert report["currency_totals"]["KES"]["by_plan"]["Plus"]["amount_minor"] == 450000
    assert client.get("/admin/revenue").status_code == 200
    export = client.get("/admin/revenue/export.csv")
    assert export.status_code == 200
    assert "'=unsafe-reference" in export.get_data(as_text=True)
    csv_rows = list(csv.reader(io.StringIO(export.get_data(as_text=True))))
    exported_by_reference = {row[1]: row for row in csv_rows[1:]}
    unsafe_row = exported_by_reference["'=unsafe-reference"]
    assert unsafe_row[4] == "Starter, Basic"
    assert export.headers["Content-Type"].startswith("text/csv")


def test_student_analytics_nudges_referrals_and_hesi_subject_filter(app):
    today = datetime.now(timezone.utc).date()
    user_id, token = _user(
        app, track="hesi_a2", hesi_subjects=["Math", "Biology"],
        target_exam_date=(today + timedelta(days=8)).isoformat(),
        target_score_pct=85, referral_code="HESI-BUDDY",
    )
    client = app.test_client()
    _login(client, user_id, token)
    with app.app_context():
        db = get_db()
        q_math = _question(db, track="hesi_a2", subject="Math")
        q_biology = _question(db, track="hesi_a2", subject="Biology")
        q_vocab = _question(db, track="hesi_a2", subject="Vocabulary")
        _exam(db, [q_math], track="hesi_a2")
        _exam(db, [q_biology], track="hesi_a2")
        _exam(db, [q_vocab], track="hesi_a2")
        db.execute(
            """INSERT INTO missed_queue(user_id,question_id,track,subject,last_missed_at,next_review_at)
               VALUES (?,?,'hesi_a2','Math',?,?)""",
            (user_id, q_math, utcnow(), utcnow()),
        )
        db.execute(
            """INSERT INTO announcements(track,title,body_html,is_active,created_at)
               VALUES ('all','HESI study alert','Real announcement',1,?)""",
            (utcnow(),),
        )
        db.commit()
    dashboard = client.get("/student")
    assert dashboard.status_code == 200
    assert "Real announcement" in dashboard.get_data(as_text=True)
    assert "Weekly study plan" in dashboard.get_data(as_text=True)
    assert "Your exam is 8 days away" in dashboard.get_data(as_text=True)
    assert "missed question is due today" in dashboard.get_data(as_text=True)
    assert client.get("/student/analytics").status_code == 200
    assert client.get("/student/analytics/print").status_code == 200
    practice = client.get("/student/practice").get_data(as_text=True)
    assert "Math" in practice and "Biology" in practice
    assert "Vocabulary" not in practice
    assert "Vocabulary" in client.get("/student/practice?show_all=1").get_data(as_text=True)
    missed = client.get("/student/missed")
    missed_html = missed.get_data(as_text=True)
    assert "Start Daily Review" in missed_html
    assert 'class="student-form missed-filter"' in missed_html
    assert 'class="missed-filter-controls"' in missed_html
    assert 'class="student-button missed-filter-submit"' in missed_html
    referrals = client.get("/student/referrals")
    assert "/register?ref=HESI-BUDDY" in referrals.get_data(as_text=True)

