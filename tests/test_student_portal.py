import json
import re
import secrets
from datetime import datetime, timedelta, timezone

import bcrypt
import pytest
from db import get_db, utcnow


def _create_user(app, *, role="student", track="teas7", grants=None, **fields):
    token = secrets.token_urlsafe(24)
    with app.app_context():
        db = get_db()
        cursor = db.execute(
            """INSERT INTO users
               (email,password_hash,full_name,role,primary_track,active_track_access_json,
                plan_tier,access_expires_at,target_exam_date,target_score_pct,
                hesi_selected_subjects_json,referral_code,active_session_token,created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                f"{secrets.token_hex(6)}@example.test",
                bcrypt.hashpw(b"secure-student-password", bcrypt.gensalt()).decode(),
                fields.get("full_name", "Casey Learner"), role, track,
                json.dumps(grants or []), fields.get("plan_tier", "free"),
                fields.get("access_expires_at"), fields.get("target_exam_date"),
                fields.get("target_score_pct"),
                json.dumps(fields.get("hesi_selected_subjects", []), ensure_ascii=False),
                fields.get("referral_code"), token, utcnow(),
            ),
        )
        db.commit()
        return cursor.lastrowid, token


def _as_user(client, user_id, token, role="student"):
    with client.session_transaction() as browser_session:
        browser_session["user_id"] = user_id
        browser_session["session_token"] = token
        browser_session["role"] = role


def _create_question(app, *, track="teas7", subject="Reading", kind="mcq",
                     stem="Which answer is correct?", correct=None, accepted=None,
                     hotspot=None, unscored=False, status="published"):
    if correct is None:
        correct = ["A"] if kind == "mcq" else []
    now = utcnow()
    options = [
        ("A", "Choice A", 0),
        ("B", "Choice B", 1),
    ]
    with app.app_context():
        db = get_db()
        cursor = db.execute(
            """INSERT INTO questions
               (track,subject,question_type,stem_html,correct_answer_json,
                accepted_text_answers_json,hotspot_meta_json,rationale_concept,
                rationale_steps,distractor_notes_json,mnemonic,difficulty,
                is_unscored_pretest,qa_status,created_at,updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                track, subject, kind, stem,
                json.dumps(correct, ensure_ascii=False) if correct is not None else None,
                json.dumps(accepted, ensure_ascii=False) if accepted is not None else None,
                json.dumps(hotspot, ensure_ascii=False) if hotspot is not None else None,
                "Concept ÷ × − √ H₂O x² —", "Rationale with Unicode — H₂O x²",
                json.dumps({"B": "Distractor rationale"}),
                "Memory cue π", "medium", int(unscored), status, now, now,
            ),
        )
        question_id = cursor.lastrowid
        if kind in {"mcq", "sata", "ordered"}:
            for key, text, order in options:
                db.execute(
                    """INSERT INTO options
                       (question_id,option_key,text_html,is_correct,correct_order,sort_order,distractor_rationale)
                       VALUES (?,?,?,?,?,?,?)""",
                    (
                        question_id, key, text, int(key in (correct or [])),
                        (correct or []).index(key) if key in (correct or []) else None,
                        order, "Try this supporting detail." if key == "B" else None,
                    ),
                )
        db.commit()
        return question_id


def _create_exam(app, question_ids, *, track="teas7", subject="Reading",
                 title="Student practice exam", free=True, published=True,
                 backtrack=True, duration=45, sectioned=False, kind="practice_ladder"):
    now = utcnow()
    with app.app_context():
        db = get_db()
        cursor = db.execute(
            """INSERT INTO exams
               (track,subject,title,slug,description,exam_kind,ladder_order,duration_minutes,
                pass_score_pct,negative_marking_ratio,allow_section_backtrack,
                fullscreen_proctoring,is_free,is_published,created_at,updated_at)
               VALUES (?,?,?,?,? ,?,1,?,75,0,?,0,?,?,?,?)""",
            (
                track, subject, title, "student-" + secrets.token_hex(5),
                "Blueprint description.", kind, duration, int(backtrack),
                int(free), int(published), now, now,
            ),
        )
        exam_id = cursor.lastrowid
        section_ids = {}
        if sectioned:
            for order, section_subject in enumerate(sectioned, 1):
                section_ids[order] = db.execute(
                    """INSERT INTO exam_sections
                       (exam_id,title,subject,section_order,duration_minutes,unscored_count)
                       VALUES (?,?,?,?,?,0)""",
                    (exam_id, f"Section {order}", section_subject, order, 10),
                ).lastrowid
        for index, question_id in enumerate(question_ids, 1):
            section_id = section_ids.get(index) if sectioned else None
            db.execute(
                """INSERT INTO exam_questions(exam_id,section_id,question_id,question_order,points)
                   VALUES (?,?,?,?,1)""",
                (exam_id, section_id, question_id, index),
            )
        db.commit()
        return exam_id


def _start(client, exam_id, mode="timed"):
    response = client.post(
        f"/student/exams/{exam_id}/start",
        data={"mode": mode, "acknowledged": "1"},
    )
    assert response.status_code == 302
    attempt_id = int(re.search(r"/student/attempts/(\d+)$", response.location).group(1))
    return attempt_id


def _save(client, attempt_id, question_id, answer, **extra):
    return client.post(
        f"/student/attempts/{attempt_id}/answer",
        json={"question_id": question_id, "answer": answer, **extra},
    )


def _attempt_row(app, attempt_id):
    with app.app_context():
        row = get_db().execute("SELECT * FROM exam_attempts WHERE id=?", (attempt_id,)).fetchone()
        return dict(row)


def test_track_isolation_switcher_paid_exam_gate_and_student_dashboard(app):
    client = app.test_client()
    user_id, token = _create_user(app, track="teas7")
    teas_question = _create_question(app, track="teas7", subject="Reading", stem="TEAS-only question")
    hesi_question = _create_question(app, track="hesi_a2", subject="Math", stem="HESI-only question")
    teas_exam = _create_exam(app, [teas_question], title="TEAS free exam")
    hesi_exam = _create_exam(app, [hesi_question], track="hesi_a2", subject="Math", title="HESI exam")
    _as_user(client, user_id, token)

    dashboard = client.get("/student")
    assert dashboard.status_code == 200
    assert "TEAS-only question" not in dashboard.get_data(as_text=True)
    assert "HESI-only question" not in dashboard.get_data(as_text=True)
    assert "portal-track-switcher" not in dashboard.get_data(as_text=True)
    assert client.get(f"/student/exams/{hesi_exam}").status_code == 403
    assert client.get(f"/student/exams/{teas_exam}").status_code == 200

    paid_exam = _create_exam(app, [teas_question], title="Paid TEAS exam", free=False)
    locked = client.get(f"/student/exams/{paid_exam}")
    assert locked.status_code == 302 and "pricing?track=teas7" in locked.location

    dual_client = app.test_client()
    dual_id, dual_token = _create_user(
        app, track="teas7", grants=["teas7", "hesi_a2"],
        hesi_selected_subjects=["Math"],
    )
    _as_user(dual_client, dual_id, dual_token)
    dual_dashboard = dual_client.get("/student").get_data(as_text=True)
    assert "portal-track-switcher" in dual_dashboard
    assert dual_client.post("/student/switch-track", data={"track": "hesi_a2"}).status_code == 302
    with dual_client.session_transaction() as browser_session:
        assert browser_session["active_student_track"] == "hesi_a2"
    assert dual_client.get(f"/student/exams/{hesi_exam}").status_code == 200

    instructions = client.get(f"/student/exams/{teas_exam}").get_data(as_text=True)
    assert 'class="mode-choice"' in instructions
    assert 'class="inline-choice"' in instructions


def test_portal_brand_uses_dark_sidebar_logo_and_current_favicons(app):
    client = app.test_client()
    user_id, token = _create_user(app)
    _as_user(client, user_id, token)

    response = client.get("/student")
    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert 'src="/static/img/logo-mark-dark.png" width="32" height="32"' in html
    assert 'href="/static/img/favicon-32x32.png?v=2"' in html
    assert 'href="/static/img/apple-touch-icon.png?v=2"' in html
    assert "favicon.svg" not in html


def test_in_progress_timed_player_has_no_answer_key_and_auto_saves_forensics(app):
    client = app.test_client()
    user_id, token = _create_user(app)
    question_id = _create_question(
        app, stem="<p>Stem H₂O x² — only in prompt</p>",
        correct=["A"], status="published",
    )
    exam_id = _create_exam(app, [question_id])
    _as_user(client, user_id, token)
    attempt_id = _start(client, exam_id, "timed")

    html = client.get(f"/student/attempts/{attempt_id}").get_data(as_text=True)
    assert "Stem H₂O x² — only in prompt" in html
    assert 'data-calc-key="Del" aria-label="Backspace">Del' in html
    assert "Rationale with Unicode" not in html
    assert "distractor rationale" not in html.lower()
    assert "correct_answer_json" not in html
    assert client.post(
        f"/student/attempts/{attempt_id}/check", json={"question_id": question_id}
    ).status_code == 403

    empty = _save(client, attempt_id, question_id, None)
    assert empty.status_code == 200
    first = _save(
        client, attempt_id, question_id, "A", time_delta_sec=5,
        is_eliminated=["B"], is_flagged=True, confidence_level="medium",
    )
    assert first.status_code == 200
    assert first.get_json()["changed"] is False
    _save(client, attempt_id, question_id, "B", time_delta_sec=8, is_eliminated=[])
    _save(client, attempt_id, question_id, "B", time_delta_sec=2)
    with app.app_context():
        answer = get_db().execute(
            "SELECT * FROM student_answers WHERE attempt_id=? AND question_id=?",
            (attempt_id, question_id),
        ).fetchone()
        assert json.loads(answer["first_selected_json"]) == "A"
        assert json.loads(answer["selected_answer_json"]) == "B"
        assert answer["answer_change_count"] == 1
        assert answer["time_spent_sec"] == 15
        assert json.loads(answer["is_eliminated_json"]) == []
        assert answer["is_flagged"] == 1
        assert answer["confidence_level"] == "medium"


def test_tutor_check_locked_sections_and_deadline_expiration(app):
    client = app.test_client()
    user_id, token = _create_user(app)
    q1 = _create_question(app, stem="First section", correct=["A"])
    q2 = _create_question(app, stem="Second section", correct=["B"])
    exam_id = _create_exam(
        app, [q1, q2], backtrack=False, sectioned=["Reading", "Science"],
        kind="full_simulation",
    )
    _as_user(client, user_id, token)
    tutor_id = _start(client, exam_id, "tutor")
    _save(client, tutor_id, q1, "A")
    check = client.post(f"/student/attempts/{tutor_id}/check", json={"question_id": q1})
    assert check.status_code == 200
    assert check.json["is_correct"] is True
    assert "Rationale" in check.json["rationale_steps"]
    assert client.post(f"/student/attempts/{tutor_id}/submit").status_code == 302

    timed_id = _start(client, exam_id, "simulation")
    assert client.post(
        f"/student/attempts/{timed_id}/proctor-event", json={"event": "tab_switch"}
    ).status_code == 200
    assert client.post(
        f"/student/attempts/{timed_id}/proctor-event", json={"event": "fullscreen_exit"}
    ).status_code == 200
    assert _save(client, timed_id, q2, "B").status_code == 409
    next_section = client.post(f"/student/attempts/{timed_id}/next-section", json={})
    assert next_section.status_code == 200
    assert next_section.json["section_order"] == 2
    assert _save(client, timed_id, q1, "A").status_code == 409
    assert _save(client, timed_id, q2, "B").status_code == 200
    assert client.post(f"/student/attempts/{timed_id}/check", json={"question_id": q2}).status_code == 403
    with app.app_context():
        telemetry = get_db().execute(
            "SELECT tab_switch_count,fullscreen_exit_count FROM exam_attempts WHERE id=?",
            (timed_id,),
        ).fetchone()
        assert telemetry["tab_switch_count"] == 1
        assert telemetry["fullscreen_exit_count"] == 1

    with app.app_context():
        expired_deadline = (datetime.now(timezone.utc) - timedelta(seconds=2)).isoformat()
        get_db().execute(
            "UPDATE exam_attempts SET server_deadline_at=?,section_deadlines_json=? WHERE id=?",
            (expired_deadline, json.dumps({"1": expired_deadline, "2": expired_deadline}), timed_id),
        )
        get_db().commit()
    late = _save(client, timed_id, q2, "A")
    assert late.status_code == 410
    assert _attempt_row(app, timed_id)["status"] == "expired"


def test_all_question_types_grade_unscored_exclusion_and_missed_queue(app):
    client = app.test_client()
    user_id, token = _create_user(app)
    questions = [
        _create_question(app, kind="mcq", stem="MCQ stem", correct=["A"]),
        _create_question(app, kind="sata", stem="SATA stem", correct=["A", "B"]),
        _create_question(app, kind="fill_blank", stem="Fill H₂O", correct=["H₂O"], accepted=["H₂O"]),
        _create_question(app, kind="ordered", stem="Order x²", correct=["B", "A"]),
        _create_question(
            app, kind="hotspot", stem="Hotspot √",
            correct=None, hotspot=[{"x": 20, "y": 20, "width": 30, "height": 30}],
        ),
        _create_question(
            app, kind="fill_blank", stem="Numeric answer within tolerance",
            correct=[], accepted={"answers": [], "numeric_value": 42, "numeric_tolerance": 0.1},
        ),
        _create_question(app, kind="mcq", stem="Unscored item", correct=["A"], unscored=True),
    ]
    exam_id = _create_exam(app, questions)
    _as_user(client, user_id, token)
    attempt_id = _start(client, exam_id)
    values = ["B", ["A", "B"], "H₂O", ["B", "A"], {"x": 25, "y": 25}, "42.05", "B"]
    for question_id, answer in zip(questions, values):
        assert _save(client, attempt_id, question_id, answer).status_code == 200
    assert client.post(f"/student/attempts/{attempt_id}/submit").status_code == 302
    attempt = _attempt_row(app, attempt_id)
    assert attempt["total_questions"] == 7
    assert attempt["scored_questions"] == 6
    assert attempt["max_score"] == 6
    assert attempt["correct_count"] == 5
    assert attempt["wrong_count"] == 1
    assert round(attempt["score_pct"], 2) == 83.33
    with app.app_context():
        missed = get_db().execute(
            "SELECT question_id,leitner_box,next_review_at FROM missed_queue WHERE user_id=?",
            (user_id,),
        ).fetchall()
        assert len(missed) == 1
        assert missed[0]["question_id"] == questions[0]
        assert missed[0]["leitner_box"] == 1 and missed[0]["next_review_at"]
        assert get_db().execute(
            "SELECT COUNT(*) FROM missed_queue WHERE question_id=?", (questions[6],)
        ).fetchone()[0] == 0
    assert "Concept ÷ × − √ H₂O x² —" in client.get(
        f"/student/attempts/{attempt_id}/result"
    ).get_data(as_text=True)


def test_flag_reporting_percentile_threshold_and_pending_review_moderation(app):
    client = app.test_client()
    user_id, token = _create_user(app)
    question_id = _create_question(app, stem="Reportable item", correct=["A"])
    exam_id = _create_exam(app, [question_id])
    _as_user(client, user_id, token)
    attempt_id = _start(client, exam_id)
    _save(client, attempt_id, question_id, "A")
    client.post(f"/student/attempts/{attempt_id}/submit")
    assert client.post(
        f"/student/questions/{question_id}/flag",
        data={"attempt_id": attempt_id, "reason": "typo", "student_note": "Check wording"},
    ).status_code == 302
    with app.app_context():
        flag = get_db().execute(
            "SELECT status,student_note FROM question_flags WHERE question_id=?",
            (question_id,),
        ).fetchone()
        assert flag["status"] == "open" and flag["student_note"] == "Check wording"
    html = client.get(f"/student/attempts/{attempt_id}/result").get_data(as_text=True)
    assert "Not enough platform attempts yet" in html
    with app.app_context():
        db = get_db()
        now = utcnow()
        for score in [20, 40, 60, 90, 95]:
            db.execute(
                """INSERT INTO users(email,role,primary_track,created_at)
                   VALUES (?,?,?,?)""",
                (f"{secrets.token_hex(6)}@example.test", "student", "teas7", now),
            )
            other_user = db.execute("SELECT last_insert_rowid()").fetchone()[0]
            db.execute(
                """INSERT INTO exam_attempts
                   (user_id,exam_id,track,mode,status,started_at,submitted_at,score_pct)
                   VALUES (?,?,'teas7','timed','submitted',?,?,?)""",
                (other_user, exam_id, now, now, score),
            )
        db.execute(
            "UPDATE exam_attempts SET score_pct=80 WHERE id=?", (attempt_id,)
        )
        db.commit()
    result_html = client.get(f"/student/attempts/{attempt_id}/result").get_data(as_text=True)
    assert "Platform practice percentile (not an official ATI/Elsevier percentile)" in result_html
    assert "60th percentile" in result_html
    assert client.post(
        "/student/reviews",
        data={"attempt_id": attempt_id, "display_name": "Casey", "rating": "5", "score_achieved": "85", "quote": "Helpful practice."},
    ).status_code == 302
    with app.app_context():
        review = get_db().execute(
            "SELECT status,approved_at FROM student_reviews WHERE user_id=?",
            (user_id,),
        ).fetchone()
        assert review["status"] == "pending" and review["approved_at"] is None
    public_reviews = client.get("/reviews")
    assert "Helpful practice." not in public_reviews.get_data(as_text=True)

    past_user, past_token = _create_user(
        app, target_exam_date=(datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat(),
    )
    with app.app_context():
        now = utcnow()
        past_attempt_id = get_db().execute(
            """INSERT INTO exam_attempts
               (user_id,exam_id,track,mode,status,started_at,submitted_at,score_pct)
               VALUES (?,?,'teas7','timed','submitted',?,?,50)""",
            (past_user, exam_id, now, now),
        ).lastrowid
        get_db().commit()
    past_client = app.test_client()
    _as_user(past_client, past_user, past_token)
    past_result = past_client.get(f"/student/attempts/{past_attempt_id}/result")
    assert "Share a pass story or study review" in past_result.get_data(as_text=True)
    assert past_client.post(
        "/student/reviews",
        data={"attempt_id": past_attempt_id, "display_name": "Jordan", "rating": "4", "quote": "I kept studying."},
    ).status_code == 302
    with app.app_context():
        pending_count = get_db().execute(
            "SELECT COUNT(*) FROM student_reviews WHERE status='pending'"
        ).fetchone()[0]
        assert pending_count == 2


def test_dashboard_study_nudges_weekly_plan_referrals_and_hesi_subject_filter(app):
    today = datetime.now(timezone.utc).date()
    client = app.test_client()
    user_id, token = _create_user(
        app, track="hesi_a2", hesi_selected_subjects=["Math", "Biology"],
        target_exam_date=(today + timedelta(days=8)).isoformat(),
        target_score_pct=85, referral_code="BUDDY-ABC",
    )
    math_question = _create_question(app, track="hesi_a2", subject="Math", stem="HESI Math ladder")
    biology_question = _create_question(app, track="hesi_a2", subject="Biology", stem="Biology ladder")
    vocab_question = _create_question(app, track="hesi_a2", subject="Vocabulary", stem="Vocabulary not prioritized")
    _create_exam(app, [math_question], track="hesi_a2", subject="Math", title="Math ladder")
    _create_exam(app, [biology_question], track="hesi_a2", subject="Biology", title="Biology ladder")
    _create_exam(app, [vocab_question], track="hesi_a2", subject="Vocabulary", title="Vocabulary ladder")
    with app.app_context():
        db = get_db()
        db.execute(
            """INSERT INTO missed_queue(user_id,question_id,track,subject,last_missed_at,next_review_at)
               VALUES (?,?, 'hesi_a2','Math',?,?)""",
            (user_id, math_question, utcnow(), utcnow()),
        )
        db.execute(
            """INSERT INTO announcements(track,title,body_html,is_active,created_at)
               VALUES ('all','Track welcome','<p>Study announcement</p>',1,?)""",
            (utcnow(),),
        )
        db.execute(
            """INSERT INTO announcements(track,title,body_html,is_active,created_at)
               VALUES ('teas7','Other track notice','Do not show',1,?)""",
            (utcnow(),),
        )
        db.execute(
            """INSERT INTO flashcards(track,subject,front_html,back_html,mnemonic,is_published,created_at)
               VALUES ('hesi_a2','Math','What is 2 + 2?','4','Count on',1,?)""",
            (utcnow(),),
        )
        db.execute(
            """INSERT INTO study_resources(track,subject,title,resource_type,file_path,is_free,is_published,created_at)
               VALUES ('hesi_a2','Math','Free formula sheet','PDF','/static/formulas.pdf',1,1,?)""",
            (utcnow(),),
        )
        db.execute(
            """INSERT INTO study_resources(track,subject,title,resource_type,file_path,is_free,is_published,created_at)
               VALUES ('hesi_a2','Math','Paid study guide','PDF','/static/guide.pdf',0,1,?)""",
            (utcnow(),),
        )
        db.commit()
        referred_id, _ = _create_user(app, track="teas7", full_name="Study Buddy")
        db.execute(
            """INSERT INTO referrals(referrer_user_id,referred_user_id,status,created_at)
               VALUES (?,?, 'pending',?)""",
            (user_id, referred_id, utcnow()),
        )
        db.commit()
    _as_user(client, user_id, token)

    dashboard = client.get("/student").get_data(as_text=True)
    assert "Study announcement" in dashboard
    assert "Other track notice" not in dashboard
    assert "missed question" in dashboard.lower()
    assert "Weekly study plan" in dashboard
    assert "8 days" in dashboard
    dismissed = client.post(
        f"/student/nudges/countdown-{(today + timedelta(days=8)).isoformat()}/dismiss",
        json={},
    )
    assert dismissed.status_code == 200 and dismissed.json["dismissed"]
    assert "Your exam is 8 days away" not in client.get("/student").get_data(as_text=True)
    practice = client.get("/student/practice").get_data(as_text=True)
    assert "Math ladder" in practice and "Biology ladder" in practice
    assert "Vocabulary ladder" not in practice
    assert "Show all 8 subjects" in practice
    all_subjects = client.get("/student/practice?show_all=1").get_data(as_text=True)
    assert "Vocabulary ladder" in all_subjects
    assert "What is 2 + 2?" in client.get("/student/flashcards?subject=Math").get_data(as_text=True)
    resources = client.get("/student/resources").get_data(as_text=True)
    assert "Free formula sheet" in resources and "Paid study guide" in resources
    with app.app_context():
        ids = {
            row["title"]: row["id"]
            for row in get_db().execute(
                "SELECT id,title FROM study_resources WHERE track='hesi_a2'"
            ).fetchall()
        }
    assert client.get(
        f"/student/resources/{ids['Free formula sheet']}/download"
    ).location.endswith("/static/formulas.pdf")
    locked_resource = client.get(
        f"/student/resources/{ids['Paid study guide']}/download"
    )
    assert locked_resource.status_code == 302 and "pricing?track=hesi_a2" in locked_resource.location
    referrals = client.get("/student/referrals").get_data(as_text=True)
    assert "/register?ref=BUDDY-ABC" in referrals
    assert "Study Buddy" in referrals
    assert client.post(
        "/student/settings",
        data={
            "target_exam_date": today.isoformat(), "target_score_pct": "90",
            "email_nudges_opt_in": "1", "hesi_subjects": ["Math", "Biology"],
        },
    ).status_code == 302
    with app.app_context():
        user = get_db().execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        assert user["target_score_pct"] == 90
        assert user["email_nudges_opt_in"] == 1
        assert json.loads(user["hesi_selected_subjects_json"]) == ["Math", "Biology"]


def test_study_plan_without_history_starts_with_an_account_diagnostic(app):
    client = app.test_client()
    user_id, token = _create_user(app, track="teas7")
    question_id = _create_question(app, track="teas7", subject="Reading")
    diagnostic_id = _create_exam(
        app, [question_id], track="teas7", subject="Reading",
        title="TEAS baseline diagnostic", kind="diagnostic",
    )
    _as_user(client, user_id, token)

    response = client.get("/student/study-plan")
    page = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "No account-based attempts yet" in page
    assert "Start your account-based diagnostic" in page
    assert f'href="/student/exams/{diagnostic_id}"' in page
    assert "Take a diagnostic before choosing your next areas to review." in page
    assert 'href="/student/study-plan"' in page and "Study Plan</a>" in page
    assert 'href="/student/study-plan">View study plan</a>' in client.get(
        "/student"
    ).get_data(as_text=True)


def test_study_plan_keeps_hesi_diagnostics_inside_selected_subjects(app):
    client = app.test_client()
    user_id, token = _create_user(
        app, track="hesi_a2", hesi_selected_subjects=["Math"]
    )
    math_question = _create_question(app, track="hesi_a2", subject="Math")
    vocabulary_question = _create_question(app, track="hesi_a2", subject="Vocabulary")
    math_exam = _create_exam(
        app, [math_question], track="hesi_a2", subject="Math",
        title="Selected HESI Math practice",
    )
    vocabulary_diagnostic = _create_exam(
        app, [vocabulary_question], track="hesi_a2", subject="Vocabulary",
        title="Unselected HESI vocabulary diagnostic", kind="diagnostic",
    )
    _as_user(client, user_id, token)

    page = client.get("/student/study-plan").get_data(as_text=True)
    assert "Start your next practice test" in page
    assert f'href="/student/exams/{math_exam}"' in page
    assert f'href="/student/exams/{vocabulary_diagnostic}"' not in page
    assert "Unselected HESI vocabulary diagnostic" not in page


def test_study_plan_prioritizes_weak_hesi_topics_due_reviews_and_selected_subject_tests(app):
    target_date = (datetime.now(timezone.utc).date() + timedelta(days=21)).isoformat()
    client = app.test_client()
    user_id, token = _create_user(
        app, track="hesi_a2", hesi_selected_subjects=["Math", "Biology"],
        target_exam_date=target_date,
    )
    math_question = _create_question(app, track="hesi_a2", subject="Math")
    biology_question = _create_question(app, track="hesi_a2", subject="Biology")
    vocabulary_question = _create_question(app, track="hesi_a2", subject="Vocabulary")
    math_exam = _create_exam(
        app, [math_question], track="hesi_a2", subject="Math",
        title="HESI Math focused practice",
    )
    biology_exam = _create_exam(
        app, [biology_question], track="hesi_a2", subject="Biology",
        title="HESI Biology focused practice",
    )
    vocabulary_exam = _create_exam(
        app, [vocabulary_question], track="hesi_a2", subject="Vocabulary",
        title="HESI Vocabulary practice",
    )
    with app.app_context():
        db = get_db()
        db.execute("UPDATE questions SET subtopic='Ratios' WHERE id=?", (math_question,))
        db.execute("UPDATE questions SET subtopic='Cells' WHERE id=?", (biology_question,))
        now = utcnow()
        for exam_id, question_id, is_correct in (
            (math_exam, math_question, 0),
            (biology_exam, biology_question, 1),
        ):
            attempt_id = db.execute(
                """INSERT INTO exam_attempts
                   (user_id,exam_id,track,mode,status,started_at,submitted_at,score_pct,
                    total_questions,scored_questions,correct_count,wrong_count)
                   VALUES (?,?,'hesi_a2','timed','submitted',?,?,?,1,1,?,?)""",
                (
                    user_id, exam_id, now, now, 100 if is_correct else 0,
                    is_correct, 1 - is_correct,
                ),
            ).lastrowid
            db.execute(
                """INSERT INTO student_answers
                   (attempt_id,question_id,selected_answer_json,is_correct,time_spent_sec)
                   VALUES (?,?,?,?,?)""",
                (
                    attempt_id, question_id,
                    json.dumps("A" if is_correct else "B"), is_correct, 90,
                ),
            )
        db.execute(
            """INSERT INTO missed_queue
               (user_id,question_id,track,subject,last_missed_at,next_review_at)
               VALUES (?,?,'hesi_a2','Math',?,?)""",
            (user_id, math_question, now, now),
        )
        db.commit()
    _as_user(client, user_id, token)

    response = client.get("/student/study-plan")
    page = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "21 days away" in page
    assert "1 missed question due" in page
    assert page.index("<strong>1. Math</strong>") < page.index("<strong>2. Biology</strong>")
    assert page.index("<strong>Math · Ratios</strong>") < page.index("<strong>Biology · Cells</strong>")
    assert f'href="/student/exams/{math_exam}"' in page
    assert f'href="/student/exams/{biology_exam}"' in page
    assert f'href="/student/exams/{vocabulary_exam}"' not in page
    assert "Vocabulary" not in page


def test_inactive_and_expired_track_grants_cannot_switch_and_paid_access_expires(app):
    client = app.test_client()
    user_id, token = _create_user(
        app, track="teas7",
        grants=[
            {"track": "teas7", "expires_at": (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()},
            {"track": "hesi_a2"},
        ],
    )
    _as_user(client, user_id, token)
    html = client.get("/student").get_data(as_text=True)
    assert "portal-track-switcher" not in html
    assert client.post("/student/switch-track", data={"track": "hesi_a2"}).status_code == 403

    paid_user, paid_token = _create_user(
        app, track="teas7", plan_tier="paid",
        access_expires_at=(datetime.now(timezone.utc) - timedelta(days=1)).isoformat(),
    )
    paid_client = app.test_client()
    _as_user(paid_client, paid_user, paid_token)
    question = _create_question(app, track="teas7", subject="Reading")
    paid_exam = _create_exam(app, [question], free=False)
    assert paid_client.get(f"/student/exams/{paid_exam}").status_code == 302


def test_timed_answer_time_accumulates_fractional_seconds_across_saves(app):
    client = app.test_client()
    user_id, token = _create_user(app)
    _as_user(client, user_id, token)
    question_id = _create_question(app)
    exam_id = _create_exam(app, [question_id])
    attempt_id = _start(client, exam_id, "timed")
    assert _save(client, attempt_id, question_id, "A", time_delta_sec=0.4).status_code == 200
    assert _save(client, attempt_id, question_id, "B", time_delta_sec=0.6).status_code == 200
    with app.app_context():
        seconds = get_db().execute(
            "SELECT time_spent_sec FROM student_answers WHERE attempt_id=? AND question_id=?",
            (attempt_id, question_id),
        ).fetchone()[0]
        assert seconds == pytest.approx(1.0)


def test_missed_questions_are_paginated_and_answers_start_collapsed(app):
    client = app.test_client()
    user_id, token = _create_user(app)
    _as_user(client, user_id, token)
    now = utcnow()
    passage_id = None
    for index in range(21):
        question_id = _create_question(app, stem=f"Missed item {index}", subject="Reading")
        with app.app_context():
            if index == 0:
                passage_id = get_db().execute(
                    """INSERT INTO passages(track,subject,title,body_html,created_at)
                       VALUES ('teas7','Reading','Missed reading passage',?,?)""",
                    ("Paragraph one.\n\nParagraph two.", now),
                ).lastrowid
                get_db().execute("UPDATE questions SET passage_id=? WHERE id=?", (passage_id, question_id))
            get_db().execute(
                """INSERT INTO missed_queue(user_id,question_id,track,subject,leitner_box,
                   last_missed_at,next_review_at) VALUES (?,?, 'teas7','Reading',1,?,?)""",
                (user_id, question_id, now, now),
            )
            get_db().commit()
    first = client.get("/student/missed?subject=Reading")
    second = client.get("/student/missed?subject=Reading&page=2")
    first_html, second_html = first.get_data(as_text=True), second.get_data(as_text=True)
    assert first.status_code == second.status_code == 200
    assert first_html.count("Show answer and rationale") == 20
    assert second_html.count("Show answer and rationale") == 1
    assert "Next review: " in first_html and "(EAT)" in first_html
    assert "Target:" not in first_html and "Skip and Return" not in first_html
    assert '<details class="missed-answer">' in first_html
    assert '<details class="missed-passage">' in first_html
    assert "Paragraph 1" in first_html and "Paragraph 2" in first_html
    assert 'subject=Reading' in second_html and "Page 2 of 2" in second_html


def test_empty_student_sections_are_not_promoted_on_dashboard_or_sidebar(app):
    client = app.test_client()
    user_id, token = _create_user(app)
    _as_user(client, user_id, token)
    html = client.get("/student").get_data(as_text=True)
    assert "Full simulations" not in html
    assert ">Flashcards</a>" not in html
    assert ">Study Resources</a>" not in html


def test_fresh_exam_mode_never_reopens_an_unfinished_attempt(app):
    client = app.test_client()
    user_id, token = _create_user(app)
    question_id = _create_question(app)
    exam_id = _create_exam(app, [question_id])
    _as_user(client, user_id, token)

    tutor_id = _start(client, exam_id, "tutor")
    assert _save(client, tutor_id, question_id, "A").status_code == 200
    instructions = client.get(f"/student/exams/{exam_id}").get_data(as_text=True)
    assert "Unfinished attempt" in instructions
    assert "Tutor mode" in instructions
    assert "1 of 1 answered" in instructions
    assert "Last activity:" in instructions
    assert f"Resume Tutor mode attempt" in instructions

    resumed = client.post(
        f"/student/exams/{exam_id}/start",
        data={"action": "resume", "attempt_id": str(tutor_id)},
    )
    assert resumed.status_code == 302
    assert resumed.location.endswith(f"/student/attempts/{tutor_id}")

    timed = client.post(
        f"/student/exams/{exam_id}/start",
        data={"action": "fresh", "acknowledged": "1", "mode": "timed"},
    )
    timed_id = int(re.search(r"/student/attempts/(\d+)$", timed.location).group(1))
    assert timed_id != tutor_id
    assert _attempt_row(app, timed_id)["mode"] == "timed"

    fresh = client.post(
        f"/student/exams/{exam_id}/start",
        data={"action": "fresh", "acknowledged": "1", "mode": "simulation"},
    )
    fresh_id = int(re.search(r"/student/attempts/(\d+)$", fresh.location).group(1))
    assert fresh_id not in {tutor_id, timed_id}
    assert _attempt_row(app, fresh_id)["mode"] == "simulation"
    assert _attempt_row(app, tutor_id)["status"] == "in_progress"
    with app.app_context():
        assert get_db().execute(
            "SELECT COUNT(*) FROM student_answers WHERE attempt_id=?", (fresh_id,)
        ).fetchone()[0] == 0


def test_interleaved_passage_questions_are_grouped_on_player_result_and_report(app):
    client = app.test_client()
    user_id, token = _create_user(app)
    _as_user(client, user_id, token)
    now = utcnow()
    with app.app_context():
        db = get_db()
        p1 = db.execute(
            """INSERT INTO passages(track,subject,title,body_html,created_at)
               VALUES ('teas7','Reading','Passage One','Passage one text.',?)""",
            (now,),
        ).lastrowid
        p2 = db.execute(
            """INSERT INTO passages(track,subject,title,body_html,created_at)
               VALUES ('teas7','Reading','Passage Two','Passage two text.',?)""",
            (now,),
        ).lastrowid
        db.commit()
    question_ids = [
        _create_question(app, stem=f"Grouped question {index}")
        for index in range(1, 6)
    ]
    passage_ids = [p1, p2, p1, None, p2]
    with app.app_context():
        db = get_db()
        for question_id, passage_id in zip(question_ids, passage_ids):
            db.execute(
                "UPDATE questions SET passage_id=? WHERE id=?",
                (passage_id, question_id),
            )
        db.commit()
    exam_id = _create_exam(app, question_ids)
    attempt_id = _start(client, exam_id)

    player_html = client.get(f"/student/attempts/{attempt_id}").get_data(as_text=True)
    expected_order = [question_ids[0], question_ids[2], question_ids[1], question_ids[4], question_ids[3]]
    player_cards = [
        int(value) for value in re.findall(
            r'<article class="exam-question"[^>]*data-question-id="(\d+)"',
            player_html,
        )
    ]
    assert player_cards == expected_order
    assert player_html.count(f'data-passage-template="{p1}"') == 1
    assert player_html.count(f'data-passage-template="{p2}"') == 1

    client.post(f"/student/attempts/{attempt_id}/submit")
    result_html = client.get(f"/student/attempts/{attempt_id}/result").get_data(as_text=True)
    result_cards = [
        int(value) for value in re.findall(
            r'<article class="result-question"[^>]*data-question-id="(\d+)"',
            result_html,
        )
    ]
    assert result_cards == expected_order
    assert result_html.count('<details class="result-passage">') == 2

    report_response = client.get(f"/student/attempts/{attempt_id}/report")
    report_html = report_response.get_data(as_text=True)
    report_cards = [
        int(value) for value in re.findall(
            r'<article class="result-question"[^>]*data-question-id="(\d+)"',
            report_html,
        )
    ]
    assert report_cards == expected_order
    assert report_html.count('<details class="result-passage">') == 2
    assert client.get(f"/student/attempts/{attempt_id}/report.pdf").status_code == 200


def test_section_jump_links_use_unique_question_anchors(app):
    client = app.test_client()
    user_id, token = _create_user(app)
    _as_user(client, user_id, token)
    question_ids = [_create_question(app, stem=f"Section question {index}") for index in range(4)]
    exam_id = _create_exam(app, [], sectioned=["Reading", "Reading"])
    with app.app_context():
        db = get_db()
        section_ids = [
            row["id"] for row in db.execute(
                "SELECT id FROM exam_sections WHERE exam_id=? ORDER BY section_order",
                (exam_id,),
            ).fetchall()
        ]
        for section_index, section_id in enumerate(section_ids):
            for question_order, question_id in enumerate(
                question_ids[section_index * 2:(section_index + 1) * 2], 1
            ):
                db.execute(
                    """INSERT INTO exam_questions(exam_id,section_id,question_id,question_order,points)
                       VALUES (?,?,?,?,1)""",
                    (exam_id, section_id, question_id, question_order),
                )
        db.commit()
    attempt_id = _start(client, exam_id)
    client.post(f"/student/attempts/{attempt_id}/submit")
    result_html = client.get(f"/student/attempts/{attempt_id}/result").get_data(as_text=True)

    all_ids = re.findall(r'\bid="([^"]+)"', result_html)
    assert len(all_ids) == len(set(all_ids))
    card_ids = re.findall(
        r'<article class="result-question" id="([^"]+)" data-question-id="',
        result_html,
    )
    jump_targets = re.findall(r'<a href="#(jump-q-[^"]+)" aria-label=', result_html)
    assert len(card_ids) == len(set(card_ids)) == len(question_ids)
    assert len(jump_targets) == len(question_ids)
    assert all(jump_targets.count(card_id) == 1 for card_id in card_ids)
    assert 'role="group" aria-label="Section 1"' in result_html
    assert 'role="group" aria-label="Section 2"' in result_html

    report_html = client.get(f"/student/attempts/{attempt_id}/report").get_data(as_text=True)
    report_ids = re.findall(r'\bid="([^"]+)"', report_html)
    assert len(report_ids) == len(set(report_ids))
    report_card_ids = re.findall(
        r'<article class="result-question" id="([^"]+)" data-question-id="',
        report_html,
    )
    assert len(report_card_ids) == len(set(report_card_ids)) == len(question_ids)
