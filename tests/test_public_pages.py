import html as html_lib
import json
import re
import xml.etree.ElementTree as ET

import pytest

import config
from db import get_db, utcnow


PUBLIC_PAGES = [
    "/", "/teas-7", "/hesi-a2", "/free-practice", "/pricing",
    "/reviews", "/faq", "/about", "/contact", "/terms", "/privacy",
    "/refund-policy", "/copyright", "/login?track=teas7",
    "/register?track=hesi_a2",
]


@pytest.mark.parametrize("path", PUBLIC_PAGES)
def test_public_pages_have_unique_seo_and_no_placeholders(client, path):
    response = client.get(path)
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    title_match = re.search(r"<title>(.*?)</title>", html, re.IGNORECASE | re.DOTALL)
    assert title_match
    assert f'<meta property="og:image" content="' in html
    assert "og-share.png" in html
    for placeholder in ("[SUPPORT_EMAIL]", "[ADDRESS]", "[PHONE]", "[LEGAL_ENTITY]", "[LAST_UPDATED]", "[DOMAIN]"):
        assert placeholder not in html
    assert "draft terms" not in html.lower()
    assert "still being built" not in html.lower()


def test_public_page_titles_are_unique(client):
    titles = []
    for path in PUBLIC_PAGES:
        html = client.get(path).get_data(as_text=True)
        titles.append(re.search(r"<title>(.*?)</title>", html, re.IGNORECASE | re.DOTALL).group(1))
    assert len(titles) == len(set(titles))


def test_public_brand_marks_and_favicon_use_current_logo_assets(client):
    html = client.get("/").get_data(as_text=True)
    assert 'href="/static/img/favicon-32x32.png?v=2"' in html
    assert 'href="/static/img/apple-touch-icon.png?v=2"' in html
    assert 'class="brand-logo brand-logo--light" src="/static/img/logo-mark.png"' in html
    assert 'class="brand-logo brand-logo--dark" src="/static/img/logo-mark-dark.png"' in html
    assert "favicon.svg" not in html

    favicon = client.get("/favicon.ico")
    assert favicon.status_code == 302
    assert favicon.headers["Location"].endswith("/static/img/favicon-32x32.png")
    image = client.get(favicon.headers["Location"])
    assert image.status_code == 200
    assert image.mimetype == "image/png"
    assert image.data.startswith(b"\x89PNG\r\n\x1a\n")


def test_header_get_started_follows_track_context_without_neutral_default(client):
    hesi = client.get("/hesi-a2").get_data(as_text=True)
    assert '<a class="button button--small" href="/register?track=hesi_a2">Get Started</a>' in hesi
    assert 'class="button button--small" href="/register?track=teas7"' not in hesi

    teas_pages = [
        client.get("/teas-7").get_data(as_text=True),
        client.get("/teas-7-practice-questions/math").get_data(as_text=True),
    ]
    for page in teas_pages:
        assert '<a class="button button--small" href="/register?track=teas7">Get Started</a>' in page

    for path in ("/", "/pricing", "/faq", "/guides"):
        page = client.get(path).get_data(as_text=True)
        assert '<a class="button button--small" href="/register">Get Started</a>' in page
        assert 'class="button button--small" href="/register?track=teas7"' not in page

    assert '<a class="button button--small" href="/register?track=hesi_a2">Get Started</a>' in client.get(
        "/pricing?track=hesi_a2"
    ).get_data(as_text=True)
    assert '<a class="button button--small" href="/register?track=teas7">Get Started</a>' in client.get(
        "/pricing?track=teas7"
    ).get_data(as_text=True)
    filtered_hesi = client.get("/free-practice?track=hesi_a2").get_data(as_text=True)
    assert '<a class="button button--small" href="/register?track=hesi_a2">Get Started</a>' in filtered_hesi


def test_home_free_cta_falls_back_to_public_sample_and_keeps_track_navigation(client):
    from sample_questions import SAMPLE_PAGES, SAMPLE_PATH_PREFIX

    page = client.get("/").get_data(as_text=True)
    sample_slug = next(iter(SAMPLE_PAGES))
    assert 'href="{}{}"'.format(SAMPLE_PATH_PREFIX, sample_slug) in page
    assert config.HOME_FREE_PRACTICE_CTA_LABEL in page
    assert "<h1>TEAS 7 and HESI A2<br> <span>practice tests.</span></h1>" in page
    assert "hero-canvas" in page
    assert "hero3d.js" in page
    assert "${}".format(
        min(plan["amount_minor"] for plan in config.PLAN_CATALOG.values()) / 100
    ).rstrip("0").rstrip(".") in page

    from subject_pages import SUBJECT_PAGE_REGISTRY

    for subject_page in SUBJECT_PAGE_REGISTRY["hesi_a2"]:
        assert 'href="{}"'.format(subject_page["path"]) in page
    footer = re.search(r"<footer.*?</footer>", page, re.DOTALL).group(0)
    for subject_page in SUBJECT_PAGE_REGISTRY["hesi_a2"]:
        assert 'href="{}"'.format(subject_page["path"]) in footer


def test_home_primary_free_cta_uses_available_no_account_diagnostic(app, client):
    with app.app_context():
        db = get_db()
        now = utcnow()
        exam_id = db.execute(
            """INSERT INTO exams
               (track,subject,slug,title,exam_kind,duration_minutes,is_free,is_published,created_at,updated_at)
               VALUES ('hesi_a2','Math','hesi-home-free','HESI Home Free','free_sample',50,1,1,?,?)""",
            (now, now),
        ).lastrowid
        question_id = db.execute(
            """INSERT INTO questions
               (track,subject,question_type,stem_html,qa_status,created_at,updated_at)
               VALUES ('hesi_a2','Math','mcq','Private question stem','published',?,?)""",
            (now, now),
        ).lastrowid
        db.execute(
            "INSERT INTO exam_questions (exam_id,question_id,question_order) VALUES (?,?,1)",
            (exam_id, question_id),
        )
        db.execute(
            """INSERT INTO flashcards
               (track,subject,front_html,back_html,is_published,created_at)
               VALUES ('hesi_a2','Math','Front','Back',1,?)""",
            (now,),
        )
        db.commit()
    page = client.get("/").get_data(as_text=True)
    hero = re.search(r'<section class="hero container".*?</section>', page, re.DOTALL).group(0)
    assert 'href="/free-practice/diagnostic/hesi-a2"' in hero
    assert 'href="/flashcards/hesi-a2"' in page
    assert "Private question stem" not in page


def test_free_practice_hub_has_track_filtered_no_account_and_account_resources(app, client):
    with app.app_context():
        db = get_db()
        now = utcnow()
        free_exam_id = db.execute(
            """INSERT INTO exams
               (track,subject,slug,title,exam_kind,duration_minutes,is_free,is_published,created_at,updated_at)
               VALUES ('hesi_a2','Math','hesi-hub-free','HESI Hub Free Exam','free_sample',50,1,1,?,?)""",
            (now, now),
        ).lastrowid
        free_question_id = db.execute(
            """INSERT INTO questions
               (track,subject,question_type,stem_html,qa_status,created_at,updated_at)
               VALUES ('hesi_a2','Math','mcq','Private free question stem','published',?,?)""",
            (now, now),
        ).lastrowid
        db.execute(
            "INSERT INTO exam_questions (exam_id,question_id,question_order) VALUES (?,?,1)",
            (free_exam_id, free_question_id),
        )
        account_exam_id = db.execute(
            """INSERT INTO exams
               (track,subject,slug,title,exam_kind,duration_minutes,is_free,is_published,created_at,updated_at)
               VALUES ('hesi_a2','Reading','hesi-hub-account','HESI Account Exam','free_sample',60,1,1,?,?)""",
            (now, now),
        ).lastrowid
        db.execute(
            """INSERT INTO flashcards
               (track,subject,front_html,back_html,is_published,created_at)
               VALUES ('hesi_a2','Math','Front','Back',1,?)""",
            (now,),
        )
        db.commit()

    page = client.get("/free-practice").get_data(as_text=True)
    assert "No account required" in page
    assert 'href="/free-practice/hesi-a2/math"' in page
    assert 'href="/free-practice/diagnostic/hesi-a2"' in page
    assert "Private free question stem" not in page
    assert 'href="/flashcards/hesi-a2"' in page
    assert 'href="/register?track=hesi_a2&amp;next=/student/exams/{}"'.format(
        account_exam_id
    ) in page
    assert 'href="/hesi-a2-practice-questions/math"' in page
    assert 'href="/teas-7-practice-questions/reading"' in page
    assert page.index("no-account-practice-title") < page.index("subject-page-directory") < page.index(
        "free-practice-flashcards-title"
    ) < page.index("account-based-free-exams-title")

    hesi_page = client.get("/free-practice?track=hesi_a2").get_data(as_text=True)
    assert "HESI Hub Free Exam" in hesi_page
    assert "HESI Account Exam" in hesi_page
    assert 'href="/flashcards/hesi-a2"' in hesi_page
    assert "Take published free practice for HESI A2 without an account." in hesi_page
    hesi_main = re.search(r"<main.*?</main>", hesi_page, re.DOTALL).group(0)
    assert 'href="/teas-7-practice-questions/reading"' not in hesi_main
    assert 'href="/free-practice/teas-7"' not in hesi_page

    teas_page = client.get("/free-practice?track=teas7").get_data(as_text=True)
    assert 'href="/free-practice/hesi-a2/math"' not in teas_page
    assert 'href="/flashcards/hesi-a2"' not in teas_page


def test_teas_landing_order_counts_links_and_schemas(app, client):
    response = client.get("/teas-7")
    assert response.status_code == 200
    page = response.get_data(as_text=True)
    main = re.search(r"<main.*?</main>", page, re.DOTALL).group(0)

    expected_order = [
        'id="teas-hero"',
        'id="teas-blueprint"',
        'id="teas-free-practice"',
        'id="teas-whats-inside"',
        'id="feature-showcase-title"',
        'id="landing-pricing-title"',
        'id="teas-study-guides"',
        'id="teas-faq"',
        'id="teas-closing-cta"',
    ]
    positions = [main.index(marker) for marker in expected_order]
    assert positions == sorted(positions)

    assert '<a class="button button--teas" href="/free-practice?track=teas7">' in main
    assert config.TEAS7_LANDING_COPY["hero_primary_cta"] in main
    with app.app_context():
        flashcard_count = get_db().execute(
            "SELECT COUNT(*) FROM flashcards WHERE track='teas7' AND is_published=1"
        ).fetchone()[0]
    assert ('href="/flashcards"' in main) == bool(flashcard_count)
    assert 'href="/pricing?track=teas7"' in main
    for plan in config.PLAN_CATALOG.values():
        assert plan["name"] in main
    assert "Most Popular" in main

    blueprint = config.TRACK_SUBJECT_PRESETS["teas7"]
    question_total = sum(questions for questions, _ in blueprint.values())
    minutes_total = sum(minutes for _, minutes in blueprint.values())
    assert "{} ({} scored + {} unscored)".format(
        question_total,
        question_total - config.TEAS7_BLUEPRINT_UNSCORED_QUESTIONS,
        config.TEAS7_BLUEPRINT_UNSCORED_QUESTIONS,
    ) in main
    assert "{} minutes".format(minutes_total) in main
    for subject, (questions, minutes) in blueprint.items():
        assert html_lib.escape(subject) in main
        assert "<strong>{}</strong> questions".format(questions) in main
        assert "{} minutes in the exam blueprint".format(minutes) in main

    title = html_lib.unescape(re.search(r"<title>(.*?)</title>", page).group(1))
    description = html_lib.unescape(
        re.search(r'<meta name="description" content="(.*?)">', page).group(1)
    )
    assert "TEAS" in title and len(title) <= 60
    assert "TEAS" in re.search(r"<h1>(.*?)</h1>", main, re.DOTALL).group(1)
    assert len(description) <= 155
    canonical = config.SITE_CONFIG["canonical_base_url"].rstrip("/") + "/teas-7"
    assert '<link rel="canonical" href="{}">'.format(canonical) in page

    documents = [
        json.loads(value)
        for value in re.findall(
            r'<script type="application/ld\+json">(.*?)</script>', page, re.DOTALL
        )
    ]
    schemas = {schema["@type"]: schema for schema in documents}
    assert {"Course", "FAQPage", "BreadcrumbList"} <= schemas.keys()
    faq_section = re.search(
        r'<section id="teas-faq".*?</section>', main, re.DOTALL
    ).group(0)
    visible_questions = [
        html_lib.unescape(question)
        for question in re.findall(r"<summary>(.*?)</summary>", faq_section)
    ]
    visible_faqs = [
        (html_lib.unescape(question).strip(), html_lib.unescape(answer).strip())
        for question, answer in re.findall(
            r"<summary>(.*?)</summary>\s*<p>(.*?)</p>", faq_section, re.DOTALL
        )
    ]
    schema_faqs = [
        (item["name"], item["acceptedAnswer"]["text"])
        for item in schemas["FAQPage"]["mainEntity"]
    ]
    assert [question for question, _ in schema_faqs] == visible_questions
    assert schema_faqs == visible_faqs
    assert len(schema_faqs) == 9


def test_teas_landing_faq_section_and_schema_hide_when_empty(client, monkeypatch):
    monkeypatch.setattr(config, "TEAS7_LANDING_COPY", {
        **config.TEAS7_LANDING_COPY,
        "faqs": [],
    })
    page = client.get("/teas-7").get_data(as_text=True)
    assert 'id="teas-faq"' not in page
    documents = [
        json.loads(value)
        for value in re.findall(
            r'<script type="application/ld\+json">(.*?)</script>', page, re.DOTALL
        )
    ]
    assert "Course" in {schema["@type"] for schema in documents}
    assert "FAQPage" not in {schema["@type"] for schema in documents}


def test_hesi_landing_sections_blueprint_links_and_schemas(client):
    response = client.get("/hesi-a2")
    assert response.status_code == 200
    page = response.get_data(as_text=True)
    main = re.search(r"<main.*?</main>", page, re.DOTALL).group(0)

    expected_order = [
        'id="hesi-hero"',
        'id="hesi-blueprint"',
        'id="hesi-free-practice"',
        'id="hesi-whats-inside"',
        'id="feature-showcase-title"',
        'id="landing-pricing-title"',
        'id="hesi-guides"',
        'id="hesi-faq"',
        'id="hesi-closing-cta"',
    ]
    positions = [main.index(marker) for marker in expected_order]
    assert positions == sorted(positions)

    blueprint = config.TRACK_SUBJECT_PRESETS["hesi_a2"]
    for subject, (question_count, minutes) in blueprint.items():
        row = (
            "<th scope=\"row\">{}</th><td>{}</td><td>{} minutes</td>"
        ).format(html_lib.escape(subject), question_count, minutes)
        assert row in main
    assert config.HESI_A2_BLUEPRINT_SOURCE[0] in main
    assert config.HESI_A2_BLUEPRINT_SOURCE[1] in main
    assert "Question counts and times below are planning references" in main

    from subject_pages import SUBJECT_PAGE_REGISTRY

    for subject_page in SUBJECT_PAGE_REGISTRY["hesi_a2"]:
        assert 'href="{}"'.format(subject_page["path"]) in main
    assert 'href="/guides/teas-vs-hesi-a2"' in main
    assert 'href="/teas-7"' in main
    assert '<a class="button button--hesi" href="/free-practice?track=hesi_a2">' in main

    hrefs = re.findall(r'href="([^"]+)"', page)
    assert not any("track=teas7" in href for href in hrefs)
    assert '<a class="button button--small" href="/register?track=hesi_a2">Get Started</a>' in page
    assert 'href="/pricing?track=hesi_a2"' in main
    assert "trust-pricing-copy" not in main
    assert "reviews-block" not in main
    for plan in config.PLAN_CATALOG.values():
        assert plan["name"] in main
    assert "Most Popular" in main

    title = html_lib.unescape(re.search(r"<title>(.*?)</title>", page).group(1))
    description = html_lib.unescape(
        re.search(r'<meta name="description" content="(.*?)">', page).group(1)
    )
    assert "HESI" in title and len(title) <= 60
    assert "HESI" in re.search(r"<h1>(.*?)</h1>", main, re.DOTALL).group(1)
    assert len(description) <= 155
    canonical = config.SITE_CONFIG["canonical_base_url"].rstrip("/") + "/hesi-a2"
    assert '<link rel="canonical" href="{}">'.format(canonical) in page

    documents = [
        json.loads(value)
        for value in re.findall(
            r'<script type="application/ld\+json">(.*?)</script>', page, re.DOTALL
        )
    ]
    schemas = {schema["@type"]: schema for schema in documents}
    assert {"Course", "FAQPage", "BreadcrumbList"} <= schemas.keys()
    faq_section = re.search(
        r'<section id="hesi-faq".*?</section>', main, re.DOTALL
    ).group(0)
    visible_faqs = [
        (html_lib.unescape(question).strip(), html_lib.unescape(answer).strip())
        for question, answer in re.findall(
            r"<summary>(.*?)</summary>\s*<p>(.*?)</p>", faq_section, re.DOTALL
        )
    ]
    schema_faqs = [
        (item["name"], item["acceptedAnswer"]["text"])
        for item in schemas["FAQPage"]["mainEntity"]
    ]
    assert schema_faqs == visible_faqs
    assert len(schema_faqs) == 8


def test_hesi_landing_uses_free_test_when_available_and_live_subject_test_counts(app, client):
    with app.app_context():
        db = get_db()
        now = utcnow()
        exam_id = db.execute(
            """INSERT INTO exams
               (track,subject,slug,title,exam_kind,duration_minutes,is_free,is_published,created_at,updated_at)
               VALUES ('hesi_a2','Math','hesi-math-free','HESI Math Free Test','free_sample',50,1,1,?,?)""",
            (now, now),
        ).lastrowid
        for order in (1, 2):
            question_id = db.execute(
                """INSERT INTO questions
                   (track,subject,question_type,stem_html,qa_status,created_at,updated_at)
                   VALUES ('hesi_a2','Math','mcq','Private test stem','published',?,?)""",
                (now, now),
            ).lastrowid
            db.execute(
                "INSERT INTO exam_questions (exam_id,question_id,question_order) VALUES (?,?,?)",
                (exam_id, question_id, order),
            )
        db.execute(
            """INSERT INTO exams
               (track,subject,slug,title,exam_kind,is_published,created_at,updated_at)
               VALUES ('hesi_a2','Math','hesi-math-paid','HESI Math Published Test','practice_ladder',1,?,?)""",
            (now, now),
        )
        db.commit()

    page = client.get("/hesi-a2").get_data(as_text=True)
    assert 'href="/free-practice/diagnostic/hesi-a2"' in page
    assert 'href="/free-practice/hesi-a2/math"' in page
    assert "Take free Math test (2 questions)" in page
    assert "HESI Math Free Test" not in page
    assert "HESI Math Published Test" not in page
    assert re.search(r"<strong>2</strong> published tests", page)


def test_hesi_landing_faq_section_and_schema_hide_when_empty(client, monkeypatch):
    monkeypatch.setattr(config, "HESI_A2_LANDING_COPY", {
        **config.HESI_A2_LANDING_COPY,
        "faqs": [],
    })
    page = client.get("/hesi-a2").get_data(as_text=True)
    assert 'id="hesi-faq"' not in page
    documents = [
        json.loads(value)
        for value in re.findall(
            r'<script type="application/ld\+json">(.*?)</script>', page, re.DOTALL
        )
    ]
    assert "Course" in {schema["@type"] for schema in documents}
    assert "FAQPage" not in {schema["@type"] for schema in documents}


def test_register_requires_track_choice_when_track_is_not_given(client):
    page = client.get("/register").get_data(as_text=True)
    assert 'name="track" value="teas7" required' in page
    assert 'name="track" value="teas7" required checked' not in page
    assert 'name="track" value="hesi_a2" checked' not in page
    assert 'name="track" value="teas7" required checked' not in client.get(
        "/register?track=invalid"
    ).get_data(as_text=True)
    assert 'name="track" value="hesi_a2" checked' in client.get(
        "/register?track=hesi_a2"
    ).get_data(as_text=True)
    assert 'name="track" value="teas7" required checked' in client.get(
        "/register?track=teas7"
    ).get_data(as_text=True)

    response = client.post(
        "/register",
        data={
            "email": "track-choice@example.test",
            "password": "test-password-123",
            "password_confirm": "test-password-123",
        },
    )
    assert response.status_code == 200
    assert "Choose an exam track." in response.get_data(as_text=True)


def test_free_practice_only_lists_published_free_exams(app, client):
    with app.app_context():
        db = get_db()
        common = ("teas7", "Reading", "free-public", "Published free sample", "free_sample", 1, 1)
        db.execute(
            """INSERT INTO exams (track,subject,slug,title,exam_kind,is_free,is_published,created_at,updated_at)
               VALUES (?,?,?,?,?,?,?, ?, ?)""",
            common + (utcnow(), utcnow()),
        )
        db.execute(
            """INSERT INTO exams (track,subject,slug,title,exam_kind,is_free,is_published,created_at,updated_at)
               VALUES (?,?,?,?,?,?,?, ?, ?)""",
            ("teas7", "Reading", "free-draft", "Draft exam must remain hidden", "free_sample", 1, 0, utcnow(), utcnow()),
        )
        db.execute(
            """INSERT INTO exams (track,subject,slug,title,exam_kind,is_free,is_published,created_at,updated_at)
               VALUES (?,?,?,?,?,?,?, ?, ?)""",
            ("teas7", "Reading", "paid-published", "Paid exam must remain hidden", "practice_ladder", 0, 1, utcnow(), utcnow()),
        )
        db.commit()
    html = client.get("/free-practice?track=teas7").get_data(as_text=True)
    assert "Published free sample" in html
    assert "Draft exam must remain hidden" not in html
    assert "Paid exam must remain hidden" not in html


def test_reviews_only_show_approved_and_nav_link_is_conditional(app, client):
    with app.app_context():
        db = get_db()
        db.execute(
            "INSERT INTO users (email, full_name, role, created_at) VALUES (?,?,?,?)",
            ("reviewer@example.com", "Reviewer", "student", utcnow()),
        )
        user_id = db.execute("SELECT id FROM users WHERE email=?", ("reviewer@example.com",)).fetchone()["id"]
        for status, quote in [
            ("pending", "Pending private review"),
            ("rejected", "Rejected private review"),
        ]:
            db.execute(
                """INSERT INTO student_reviews
                   (user_id,track,display_name,rating,quote,source_context,status,created_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (user_id, "teas7", "Student", 5, quote, "manual", status, utcnow()),
            )
        db.commit()
    no_reviews = client.get("/")
    nav_links = re.search(rb'<div class="nav-links">(.*?)</div>', no_reviews.data, re.DOTALL).group(1)
    assert b'href="/reviews">Reviews</a>' not in nav_links
    assert "reviews-block" not in client.get("/teas-7").get_data(as_text=True)
    assert "reviews-block" not in client.get("/hesi-a2").get_data(as_text=True)
    reviews_html = client.get("/reviews").get_data(as_text=True)
    assert "Pending private review" not in reviews_html
    assert "Rejected private review" not in reviews_html
    with app.app_context():
        db = get_db()
        db.execute(
            """INSERT INTO student_reviews
               (user_id,track,display_name,rating,quote,source_context,status,created_at,approved_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (user_id, "teas7", "Approved student", 4, "Approved public feedback", "manual", "approved", utcnow(), utcnow()),
        )
        db.commit()
    nav_links = re.search(rb'<div class="nav-links">(.*?)</div>', client.get("/").data, re.DOTALL).group(1)
    assert b'href="/reviews">Reviews</a>' in nav_links
    assert "Approved public feedback" in client.get("/reviews").get_data(as_text=True)


def test_landing_review_previews_are_track_filtered_limited_and_escaped(app, client, monkeypatch):
    monkeypatch.setattr(config, "PUBLIC_REVIEW_PREVIEW_COUNT", 1)
    with app.app_context():
        db = get_db()
        db.execute(
            "INSERT INTO users (email, full_name, role, created_at) VALUES (?,?,?,?)",
            ("landing-reviewer@example.com", "Reviewer", "student", utcnow()),
        )
        user_id = db.execute(
            "SELECT id FROM users WHERE email=?",
            ("landing-reviewer@example.com",),
        ).fetchone()["id"]
        reviews = [
            ("teas7", "approved", "Second approved TEAS review"),
            ("teas7", "approved", '<script>alert("x")</script> TEAS & feedback'),
            ("teas7", "pending", "Pending TEAS review"),
            ("hesi_a2", "approved", "Approved HESI review"),
            ("hesi_a2", "rejected", "Rejected HESI review"),
        ]
        for track, status, quote in reviews:
            db.execute(
                """INSERT INTO student_reviews
                   (user_id,track,display_name,rating,quote,source_context,status,created_at,approved_at)
                   VALUES (?,?,?,?,?,'manual',?,?,?)""",
                (user_id, track, "Student", 5, quote, status, utcnow(), utcnow()),
            )
        db.commit()

    teas_html = client.get("/teas-7").get_data(as_text=True)
    assert "TEAS &amp; feedback" in teas_html
    assert "&lt;script&gt;alert(&#34;x&#34;)&lt;/script&gt;" in teas_html
    assert "<script>alert(" not in teas_html
    assert "Second approved TEAS review" not in teas_html
    assert "Pending TEAS review" not in teas_html
    assert "Approved HESI review" not in teas_html
    assert 'href="/reviews?track=teas7"' in teas_html

    hesi_html = client.get("/hesi-a2").get_data(as_text=True)
    assert "Approved HESI review" in hesi_html
    assert "TEAS &amp; feedback" not in hesi_html
    assert "Rejected HESI review" not in hesi_html

    all_reviews = client.get("/reviews").get_data(as_text=True)
    assert "Second approved TEAS review" in all_reviews
    assert "Approved HESI review" in all_reviews
    assert "Pending TEAS review" not in all_reviews
    hesi_reviews = client.get("/reviews?track=hesi_a2").get_data(as_text=True)
    assert "Approved HESI review" in hesi_reviews
    assert "TEAS &amp; feedback" not in hesi_reviews


def test_trust_copy_sections_are_hidden_until_configured_and_escaped(client, monkeypatch):
    monkeypatch.setattr(config, "QUESTION_REVIEW_TEXT", "")
    monkeypatch.setattr(config, "GUARANTEE_TEXT", "")
    monkeypatch.setattr(config, "REFUND_SUMMARY", "")
    for path in ("/about", "/teas-7", "/hesi-a2", "/pricing"):
        html = client.get(path).get_data(as_text=True)
        assert "trust-pricing-copy" not in html
        assert "How our questions are written and reviewed." not in html

    monkeypatch.setattr(config, "QUESTION_REVIEW_TEXT", "Owner-approved <em>process</em> copy.")
    monkeypatch.setattr(config, "GUARANTEE_TEXT", "Owner-approved guarantee wording.")
    monkeypatch.setattr(config, "REFUND_SUMMARY", "Owner-approved refund summary.")
    about_html = client.get("/about").get_data(as_text=True)
    assert "How our questions are written and reviewed." in about_html
    assert "Owner-approved &lt;em&gt;process&lt;/em&gt; copy." in about_html

    for path in ("/teas-7", "/hesi-a2", "/pricing"):
        html = client.get(path).get_data(as_text=True)
        assert "Owner-approved guarantee wording." in html
        assert "Owner-approved refund summary." in html
        assert 'href="/refund-policy"' in html


def test_feature_showcases_render_text_cards_without_unconfigured_images(client):
    for path in ("/teas-7", "/hesi-a2"):
        html = client.get(path).get_data(as_text=True)
        assert "Five question formats" in html
        assert "Five-part rationale review" in html
        assert "Read patterns in your practice" in html
        assert "Return to missed questions" in html
        assert 'class="feature-showcase-figure"' not in html
        assert "feature-depth-grid" not in html


def test_feature_showcase_image_requires_a_local_file_and_alt_text(client, monkeypatch):
    screenshot_config = {
        track: {
            key: {"path": "", "alt": ""}
            for key in ("question_formats", "rationales", "analytics", "missed_review")
        }
        for track in ("teas7", "hesi_a2")
    }
    screenshot_config["teas7"]["question_formats"] = {
        "path": "img/logo-mark.png",
        "alt": "PrepForNursingExams brand mark",
    }
    monkeypatch.setattr(config, "FEATURE_SHOWCASE_SCREENSHOTS", screenshot_config)
    html = client.get("/teas-7").get_data(as_text=True)
    assert 'src="/static/img/logo-mark.png"' in html
    assert 'alt="PrepForNursingExams brand mark"' in html
    assert 'width="1280" height="800"' in html
    assert 'loading="lazy"' in html


def test_feature_depth_counts_only_published_content_per_track(app, client):
    with app.app_context():
        db = get_db()
        now = utcnow()
        exams = [
            ("teas7", "Published TEAS test", "published-teas-test", 1),
            ("teas7", "Draft TEAS test", "draft-teas-test", 0),
            ("hesi_a2", "Published HESI test", "published-hesi-test", 1),
        ]
        for track, title, slug, published in exams:
            db.execute(
                """INSERT INTO exams
                   (track,title,slug,exam_kind,is_published,created_at,updated_at)
                   VALUES (?,?,?,'practice_ladder',?,?,?)""",
                (track, title, slug, published, now, now),
            )
        questions = [
            ("teas7", "Published TEAS question", "published"),
            ("teas7", "Another published TEAS question", "published"),
            ("teas7", "Draft TEAS question", "draft"),
            ("hesi_a2", "Published HESI question", "published"),
        ]
        for track, stem, qa_status in questions:
            db.execute(
                """INSERT INTO questions
                   (track,subject,question_type,stem_html,qa_status,created_at,updated_at)
                   VALUES (?,?,'mcq',?,?,?,?)""",
                (track, "Reading", stem, qa_status, now, now),
            )
        db.execute(
            """INSERT INTO flashcards
               (track,front_html,back_html,is_published,created_at)
               VALUES ('teas7','Front','Back',1,?)""",
            (now,),
        )
        db.execute(
            """INSERT INTO flashcards
               (track,front_html,back_html,is_published,created_at)
               VALUES ('teas7','Unpublished front','Unpublished back',0,?)""",
            (now,),
        )
        db.commit()

    teas_html = client.get("/teas-7").get_data(as_text=True)
    assert re.search(r"<dt>Published tests</dt>\s*<dd>1</dd>", teas_html)
    assert re.search(r"<dt>Published questions</dt>\s*<dd>2</dd>", teas_html)
    assert re.search(r"<dt>Published flashcards</dt>\s*<dd>1</dd>", teas_html)
    assert "Published TEAS question" not in teas_html
    assert "Draft TEAS question" not in teas_html
    hesi_html = client.get("/hesi-a2").get_data(as_text=True)
    assert re.search(r"<dt>Published tests</dt>\s*<dd>1</dd>", hesi_html)
    assert re.search(r"<dt>Published questions</dt>\s*<dd>1</dd>", hesi_html)
    assert "Published flashcards" not in hesi_html


@pytest.mark.parametrize("honeypot, expected", [("", 0), ("bot-filled", 1)])
def test_contact_saves_message_and_spam_flag(app, client, honeypot, expected):
    response = client.post("/contact", data={
        "name": "A Student",
        "email": "student@example.com",
        "track": "teas7",
        "subject": "Question",
        "message": "Please help with my study plan.",
        "website": honeypot,
    })
    assert response.status_code == 200
    assert b"Message received" in response.data
    with app.app_context():
        message = get_db().execute(
            "SELECT name,email,message,honeypot_triggered FROM support_messages ORDER BY id DESC LIMIT 1"
        ).fetchone()
    assert message["name"] == "A Student"
    assert message["email"] == "student@example.com"
    assert message["message"] == "Please help with my study plan."
    assert message["honeypot_triggered"] == expected


def test_three_js_is_loaded_only_on_home(client):
    assert b"three@0.160.0" in client.get("/").data
    for path in PUBLIC_PAGES[1:]:
        assert b"three@0.160.0" not in client.get(path).data


def test_branded_404_and_sitemap_robots(client):
    missing = client.get("/not-a-real-page")
    assert missing.status_code == 404
    assert b"404" in missing.data
    assert b"PrepForNursingExams" in missing.data

    sitemap = client.get("/sitemap.xml")
    assert sitemap.status_code == 200
    assert sitemap.mimetype == "application/xml"
    root = ET.fromstring(sitemap.data)
    assert root.tag.endswith("urlset")
    assert len(root.findall("{http://www.sitemaps.org/schemas/sitemap/0.9}url")) >= 13

    robots = client.get("/robots.txt").get_data(as_text=True)
    for prefix in ("/admin", "/examiner", "/student", "/api", "/webhooks", "/billing"):
        assert f"Disallow: {prefix}" in robots


def test_contact_rejects_missing_csrf_token(tmp_path, monkeypatch):
    monkeypatch.setenv("FLASK_ENV", "development")
    from app import create_app

    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "csrf-test-secret-key-at-least-32-characters",
        "DATABASE": str(tmp_path / "csrf.db"),
        "FLASK_ENV": "development",
        "RATELIMIT_ENABLED": False,
        "WTF_CSRF_ENABLED": True,
    })
    response = app.test_client().post("/contact", data={
        "name": "Student",
        "email": "student@example.com",
        "message": "Test message",
    })
    assert response.status_code == 400
    with app.app_context():
        count = get_db().execute("SELECT COUNT(*) AS count FROM support_messages").fetchone()["count"]
    assert count == 0


def test_branded_forbidden_and_internal_error_pages(app, client):
    from flask import abort

    app.add_url_rule("/__test_forbidden", "test_forbidden", lambda: abort(403))
    app.add_url_rule("/__test_internal_error", "test_internal_error", lambda: 1 / 0)
    app.config["PROPAGATE_EXCEPTIONS"] = False

    forbidden = client.get("/__test_forbidden")
    assert forbidden.status_code == 403
    assert b"403" in forbidden.data
    assert b"PrepForNursingExams" in forbidden.data

    failed = client.get("/__test_internal_error")
    assert failed.status_code == 500
    assert b"500" in failed.data
    assert b"Traceback" not in failed.data
