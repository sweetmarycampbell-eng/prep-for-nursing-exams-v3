import json
import re
import xml.etree.ElementTree as ET
from urllib.parse import urlparse

from db import get_db, utcnow
from public_free_tests import subject_slug


def _exam(db, track, subject, suffix, *, free=True, published=True, duration=30):
    now = utcnow()
    return db.execute(
        """INSERT INTO exams
           (track,subject,title,slug,exam_kind,duration_minutes,is_free,is_published,created_at,updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (
            track, subject, "{} {}".format(subject, suffix),
            "{}-{}-{}".format(track, subject_slug(subject), suffix.lower().replace(" ", "-")),
            "free_sample", duration, int(free), int(published), now, now,
        ),
    ).lastrowid


def _question(db, exam_id, track, subject, order, *,
              question_type="mcq", answer="A", accepted=None, options=None,
              stem="Public question", subtopic=None, passage_id=None,
              qa_status="published", image_path=None, image_alt=None):
    now = utcnow()
    question_id = db.execute(
        """INSERT INTO questions
           (track,subject,subtopic,question_type,stem_html,passage_id,image_path,image_alt,
            correct_answer_json,accepted_text_answers_json,rationale_concept,rationale_steps,
            distractor_notes_json,mnemonic,qa_status,created_at,updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            track, subject, subtopic, question_type, stem, passage_id, image_path, image_alt,
            json.dumps(answer), json.dumps(accepted) if accepted is not None else None,
            "PRIVATE_CONCEPT_{}".format(order), "PRIVATE_RATIONALE_{}".format(order),
            json.dumps({"B": "PRIVATE_DISTRACTOR_{}".format(order)}),
            "PRIVATE_MEMORY_CUE_{}".format(order), qa_status, now, now,
        ),
    ).lastrowid
    for index, option in enumerate(options or []):
        key, text, is_correct = option[:3]
        distractor = option[3] if len(option) > 3 else None
        db.execute(
            """INSERT INTO options
               (question_id,option_key,text_html,is_correct,sort_order,distractor_rationale)
               VALUES (?,?,?,?,?,?)""",
            (question_id, key, text, int(is_correct), index, distractor),
        )
    db.execute(
        "INSERT INTO exam_questions (exam_id,question_id,question_order) VALUES (?,?,?)",
        (exam_id, question_id, order),
    )
    return question_id


def _seed_public_content(app):
    with app.app_context():
        db = get_db()
        teas_math = _exam(db, "teas7", "Mathematics", "Practice", duration=35)
        ids = {}
        ids["mcq"] = _question(
            db, teas_math, "teas7", "Mathematics", 1, answer="A",
            stem="MATH_PRIVATE_STEM", subtopic="Fractions",
            options=[("A", "Choice alpha", True), ("B", "Choice beta", False, "Option B distractor")],
        )
        ids["sata"] = _question(
            db, teas_math, "teas7", "Mathematics", 2, question_type="sata",
            answer=["A", "C"],
            options=[("A", "Select alpha", True), ("B", "Select beta", False), ("C", "Select gamma", True)],
        )
        ids["fill"] = _question(
            db, teas_math, "teas7", "Mathematics", 3, question_type="fill_blank",
            answer=None, accepted=["PRIVATE_ACCEPTED_VALUE"],
            stem="Enter the calculation result.", subtopic="Fractions",
        )
        ids["ordered"] = _question(
            db, teas_math, "teas7", "Mathematics", 4, question_type="ordered",
            answer=["B", "A"],
            options=[("A", "First step", False), ("B", "Second step", False)],
        )

        passage_id = db.execute(
            """INSERT INTO passages (track,subject,title,body_html,created_at)
               VALUES ('teas7','Reading','Reading passage',?,?)""",
            ("First numbered paragraph.\n\nSecond numbered paragraph.", utcnow()),
        ).lastrowid
        teas_reading = _exam(db, "teas7", "Reading", "Practice", duration=40)
        ids["reading_1"] = _question(
            db, teas_reading, "teas7", "Reading", 1, passage_id=passage_id,
            stem="Reading question one",
            options=[("A", "Reading alpha", True), ("B", "Reading beta", False)],
        )
        ids["reading_2"] = _question(
            db, teas_reading, "teas7", "Reading", 2, passage_id=passage_id,
            stem="Reading question two",
            options=[("A", "Reading alpha", True), ("B", "Reading beta", False)],
        )

        teas_science = _exam(db, "teas7", "Science", "Practice", duration=30)
        ids["science"] = _question(
            db, teas_science, "teas7", "Science", 1,
            options=[("A", "Science alpha", True), ("B", "Science beta", False)],
            subtopic="Cells",
        )

        hesi_math = _exam(db, "hesi_a2", "Math", "Practice", duration=25)
        ids["hesi_math"] = _question(
            db, hesi_math, "hesi_a2", "Math", 1,
            options=[("A", "HESI math alpha", True), ("B", "HESI math beta", False)],
            subtopic="Fractions",
        )
        hesi_biology = _exam(db, "hesi_a2", "Biology", "Practice", duration=25)
        ids["hesi_biology"] = _question(
            db, hesi_biology, "hesi_a2", "Biology", 1,
            options=[("A", "Biology alpha", True), ("B", "Biology beta", False)],
            subtopic="Cells",
        )

        teas_paid = _exam(db, "teas7", "Chemistry", "Paid", free=False)
        ids["paid"] = _question(
            db, teas_paid, "teas7", "Chemistry", 1,
            stem="PAID_QUESTION_MUST_NEVER_APPEAR",
            options=[("A", "Paid alpha", True), ("B", "Paid beta", False)],
        )
        _question(
            db, teas_math, "teas7", "Mathematics", 5, qa_status="draft",
            stem="DRAFT_QUESTION_MUST_NEVER_APPEAR",
            options=[("A", "Draft alpha", True), ("B", "Draft beta", False)],
        )
        hotspot = _exam(db, "teas7", "Anatomy", "Hotspot")
        ids["hotspot"] = _question(
            db, hotspot, "teas7", "Anatomy", 1, question_type="hotspot",
            answer={"x": 50, "y": 50}, image_path="hotspot.png", image_alt="Diagram",
        )
        db.commit()
    return ids


def _start(client, path, track_slug, test_kind, subject_slug_value=None, subjects=(), timed=True):
    data = {
        "track_slug": track_slug,
        "test_kind": test_kind,
        "timed": "1" if timed else "",
    }
    if subject_slug_value:
        data["subject_slug"] = subject_slug_value
    if subjects:
        data["subjects"] = list(subjects)
    return client.post(path, data=data, follow_redirects=True)


def _token(page):
    match = re.search(r'name="attempt_token" value="([^"]+)"', page)
    assert match
    return match.group(1)


def test_public_subject_test_hides_answer_data_until_submit_and_scores_all_formats(app, client):
    ids = _seed_public_content(app)
    setup = client.get("/free-practice/teas-7/mathematics")
    assert setup.status_code == 200
    assert '<link rel="canonical" href="https://www.prepfornursingexams.com/free-practice/teas-7/mathematics">' in setup.get_data(as_text=True)

    player_response = _start(
        client, "/free-practice/start", "teas-7", "subject",
        subject_slug("Mathematics"), timed=False,
    )
    assert player_response.status_code == 200
    player = player_response.get_data(as_text=True)
    assert "MATH_PRIVATE_STEM" in player
    for secret in (
        "PRIVATE_CONCEPT_", "PRIVATE_RATIONALE_", "PRIVATE_DISTRACTOR_",
        "PRIVATE_MEMORY_CUE_", "PRIVATE_ACCEPTED_VALUE",
        "PAID_QUESTION_MUST_NEVER_APPEAR", "DRAFT_QUESTION_MUST_NEVER_APPEAR",
    ):
        assert secret not in player
    assert 'data-correct' not in player
    assert "PRIVATE_ACCEPTED_VALUE" not in setup.get_data(as_text=True)
    assert client.get(
        "/free-practice/question-image/{}/paid.png".format(ids["paid"])
    ).status_code == 404
    assert client.get(
        "/free-practice/question-image/{}/hotspot.png".format(ids["hotspot"])
    ).status_code == 404

    token = _token(player)
    saved = client.post(
        "/free-practice/save-answer",
        json={"attempt_token": token, "question_id": ids["mcq"], "answer": "B"},
    )
    assert saved.status_code == 200
    with app.app_context():
        saved_answers = json.loads(
            get_db().execute("SELECT answers_json FROM public_free_test_attempts").fetchone()[0]
        )
        assert saved_answers[str(ids["mcq"])] == "B"
    player = client.get("/free-practice/test").get_data(as_text=True)
    assert re.search(
        r'name="answer_{}" value="B"[^>]*checked'.format(ids["mcq"]),
        player,
    )
    assert "PRIVATE_RATIONALE_1" not in player

    from werkzeug.datastructures import MultiDict
    submission = MultiDict([
        ("attempt_token", token),
        ("answer_{}".format(ids["mcq"]), "A"),
        ("answer_{}".format(ids["sata"]), "A"),
        ("answer_{}".format(ids["sata"]), "C"),
        ("answer_{}".format(ids["fill"]), "PRIVATE_ACCEPTED_VALUE"),
        ("answer_{}_0".format(ids["ordered"]), "B"),
        ("answer_{}_1".format(ids["ordered"]), "A"),
    ])
    results = client.post("/free-practice/submit", data=submission, follow_redirects=True)
    assert results.status_code == 200
    page = results.get_data(as_text=True)
    assert "100%" in page
    assert "PRIVATE_RATIONALE_1" in page
    assert "PRIVATE_DISTRACTOR_1" in page
    assert "PRIVATE_MEMORY_CUE_1" in page
    assert "PRIVATE_ACCEPTED_VALUE" in page
    assert "Correct answer" in page
    assert "Create a free account" in page

    with app.app_context():
        db = get_db()
        assert db.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM exam_attempts").fetchone()[0] == 0
        attempt = db.execute("SELECT * FROM public_free_test_attempts").fetchone()
        assert attempt["status"] == "submitted"
        assert json.loads(attempt["answers_json"])[str(ids["ordered"])] == ["B", "A"]


def test_public_tests_never_list_paid_draft_or_hotspot_content(app, client):
    _seed_public_content(app)
    free_page = client.get("/free-practice").get_data(as_text=True)
    assert "Take a mixed test" in free_page
    assert "Mathematics test" in free_page
    assert "Chemistry test" not in free_page
    assert "Anatomy test" not in free_page
    assert "PAID_QUESTION_MUST_NEVER_APPEAR" not in free_page

    paid_only = client.get("/free-practice/teas-7/chemistry")
    assert paid_only.status_code == 404
    player = _start(
        client, "/free-practice/start", "teas-7", "mixed", timed=False,
    ).get_data(as_text=True)
    assert "PAID_QUESTION_MUST_NEVER_APPEAR" not in player
    assert "DRAFT_QUESTION_MUST_NEVER_APPEAR" not in player
    assert "Hotspot" not in player


def test_reading_passage_is_grouped_and_numbered_in_player_and_results(app, client):
    ids = _seed_public_content(app)
    player = _start(
        client, "/free-practice/start", "teas-7", "subject",
        subject_slug("Reading"), timed=False,
    )
    page = player.get_data(as_text=True)
    assert page.count('class="card public-test-passage"') == 1
    assert page.count('class="passage-paragraph-number"') == 2
    assert page.index("First numbered paragraph") < page.index("Reading question one")
    assert page.index("Reading question one") < page.index("Reading question two")

    token = _token(page)
    from werkzeug.datastructures import MultiDict
    response = client.post(
        "/free-practice/submit",
        data=MultiDict([
            ("attempt_token", token),
            ("answer_{}".format(ids["reading_1"]), "A"),
            ("answer_{}".format(ids["reading_2"]), "A"),
        ]),
        follow_redirects=True,
    )
    result = response.get_data(as_text=True)
    assert result.count('class="card public-test-passage"') == 1
    assert result.count('class="passage-paragraph-number"') == 2
    assert result.index("First numbered paragraph") < result.index("Reading question one")
    assert result.index("Reading question one") < result.index("Reading question two")


def test_mixed_hesi_subject_selection_and_diagnostics_show_subject_results(app, client):
    _seed_public_content(app)
    app.config["PUBLIC_DIAGNOSTIC_QUESTION_COUNT"] = 5
    hesi_landing = client.get("/free-practice/hesi-a2")
    html = hesi_landing.get_data(as_text=True)
    assert hesi_landing.status_code == 200
    assert 'name="subjects" value="Math" checked' in html
    assert 'name="subjects" value="Biology" checked' in html

    mixed = _start(
        client, "/free-practice/start", "hesi-a2", "mixed",
        subjects=("Biology",), timed=False,
    ).get_data(as_text=True)
    assert "Biology alpha" in mixed
    assert "HESI math alpha" not in mixed

    for track_slug, subjects in (
        ("teas-7", ("Mathematics", "Reading", "Science")),
        ("hesi-a2", ("Math", "Biology")),
    ):
        diagnostic = _start(
            client, "/free-practice/start", track_slug, "diagnostic", timed=False,
        )
        page = diagnostic.get_data(as_text=True)
        track = "teas7" if track_slug == "teas-7" else "hesi_a2"
        with app.app_context():
            available_count = get_db().execute(
                """SELECT COUNT(DISTINCT q.id)
                   FROM exams e JOIN exam_questions eq ON eq.exam_id=e.id
                   JOIN questions q ON q.id=eq.question_id
                   WHERE e.track=? AND e.is_free=1 AND e.is_published=1
                     AND q.qa_status='published'
                     AND q.question_type IN ('mcq','sata','fill_blank','ordered')""",
                (track,),
            ).fetchone()[0]
        expected_count = min(5, available_count)
        assert page.count('class="card public-test-question"') == expected_count
        assert expected_count >= len(subjects)
        token = _token(page)
        response = client.post(
            "/free-practice/submit",
            data={"attempt_token": token},
            follow_redirects=True,
        )
        result = response.get_data(as_text=True)
        assert "Results by subject" in result
        for subject in subjects:
            assert subject in result
        assert "Choose what to review next" in result
        assert 'href="/register?track={}"'.format(
            "teas7" if track_slug == "teas-7" else "hesi_a2"
        ) in result


def test_public_test_catalog_and_sitemap_follow_new_free_content(app, client):
    _seed_public_content(app)
    with app.app_context():
        db = get_db()
        exam_id = _exam(db, "hesi_a2", "Chemistry", "New free subject", duration=20)
        _question(
            db, exam_id, "hesi_a2", "Chemistry", 1,
            options=[("A", "New chemistry option", True), ("B", "Other option", False)],
        )
        db.commit()
    page = client.get("/free-practice/hesi-a2/chemistry")
    assert page.status_code == 200
    sitemap = client.get("/sitemap.xml").get_data(as_text=True)
    root = ET.fromstring(sitemap)
    locations = [node.text for node in root.iter() if node.tag.endswith("loc")]
    assert "https://www.prepfornursingexams.com/free-practice/hesi-a2/chemistry" in locations


def test_diagnostic_email_capture_is_disabled_by_default_and_requires_consent(app, client):
    _seed_public_content(app)
    page = _start(
        client, "/free-practice/start", "hesi-a2", "diagnostic", timed=False,
    ).get_data(as_text=True)
    token = _token(page)
    results = client.post(
        "/free-practice/submit",
        data={"attempt_token": token},
        follow_redirects=True,
    )
    assert "Optional email follow-up" not in results.get_data(as_text=True)
    assert client.post(
        "/free-practice/diagnostic/email",
        data={"attempt_token": token, "email": "student@example.test", "consent": "1"},
    ).status_code == 404
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM public_diagnostic_leads").fetchone()[0] == 0

    app.config["PUBLIC_DIAGNOSTIC_EMAIL_CAPTURE_ENABLED"] = True
    enabled = client.get("/free-practice/results").get_data(as_text=True)
    assert "public_diagnostic_leads" in enabled
    assert "I consent" in enabled
    no_consent = client.post(
        "/free-practice/diagnostic/email",
        data={"attempt_token": token, "email": "student@example.test"},
    )
    assert no_consent.status_code == 400
    consented = client.post(
        "/free-practice/diagnostic/email",
        data={"attempt_token": token, "email": "student@example.test", "consent": "1"},
        follow_redirects=True,
    )
    assert "Your email was saved with your consent." in consented.get_data(as_text=True)
    with app.app_context():
        lead = get_db().execute("SELECT email,track FROM public_diagnostic_leads").fetchone()
        assert tuple(lead) == ("student@example.test", "hesi_a2")


def test_public_test_post_requires_csrf_when_csrf_is_enabled(tmp_path, monkeypatch):
    monkeypatch.setenv("FLASK_ENV", "development")
    from app import create_app

    application = create_app({
        "TESTING": True,
        "SECRET_KEY": "csrf-public-test-secret-key-with-more-than-32-bytes",
        "DATABASE": str(tmp_path / "csrf-public-test.db"),
        "UPLOAD_DIR": str(tmp_path / "uploads"),
        "FLASK_ENV": "development",
        "RATELIMIT_ENABLED": False,
        "WTF_CSRF_ENABLED": True,
    })
    ids = _seed_public_content(application)
    client = application.test_client()
    landing = client.get("/free-practice/teas-7/mathematics").get_data(as_text=True)
    csrf_token = re.search(r'name="csrf_token" value="([^"]+)"', landing).group(1)
    started = client.post(
        "/free-practice/start",
        data={
            "csrf_token": csrf_token,
            "track_slug": "teas-7",
            "test_kind": "subject",
            "subject_slug": "mathematics",
        },
        follow_redirects=True,
    )
    assert started.status_code == 200
    token = _token(started.get_data(as_text=True))
    response = client.post(
        "/free-practice/save-answer",
        json={"attempt_token": token, "question_id": ids["mcq"], "answer": "A"},
    )
    assert response.status_code == 400


def test_public_test_pages_have_unique_seo_and_track_pages_link_to_tests(app, client):
    _seed_public_content(app)
    titles = []
    for path in (
        "/free-practice/teas-7/mathematics",
        "/free-practice/hesi-a2/biology",
        "/free-practice/diagnostic/teas-7",
        "/free-practice/diagnostic/hesi-a2",
    ):
        response = client.get(path)
        html = response.get_data(as_text=True)
        assert response.status_code == 200
        title = re.search(r"<title>(.*?)</title>", html).group(1)
        titles.append(title)
        description = re.search(r'<meta name="description" content="(.*?)">', html).group(1)
        assert len(title) <= 60
        assert len(description) <= 155
        assert re.search(r'<link rel="canonical" href="https://www\.prepfornursingexams\.com', html)
    assert len(titles) == len(set(titles))
    assert "/free-practice/teas-7/mathematics" in client.get("/teas-7").get_data(as_text=True)
    assert "/free-practice/hesi-a2/biology" in client.get("/hesi-a2").get_data(as_text=True)
    assert urlparse("/free-practice/test").path == "/free-practice/test"
