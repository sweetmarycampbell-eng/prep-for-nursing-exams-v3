import html as html_lib
import json
import re

import pytest

from db import get_db, utcnow
from sample_questions import SAMPLE_PAGES, SAMPLE_PATH_PREFIX

SAMPLE_PATHS = [SAMPLE_PATH_PREFIX + slug for slug in ("science", "reading", "math", "english")]


def _jsonld(page):
    return json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', page, re.DOTALL).group(1))


def _title(page):
    return html_lib.unescape(re.search(r"<title>(.*?)</title>", page, re.DOTALL).group(1))


def _description(page):
    return html_lib.unescape(re.search(r'<meta name="description" content="(.*?)">', page).group(1))


@pytest.mark.parametrize("slug", ["science", "reading", "math", "english"])
def test_sample_page_renders_questions_and_quiz_schema(client, slug):
    sample = SAMPLE_PAGES[slug]
    response = client.get(SAMPLE_PATH_PREFIX + slug)
    assert response.status_code == 200
    page = response.get_data(as_text=True)
    assert _title(page) == sample["title"]
    assert len(sample["title"]) <= 60 and len(sample["description"]) <= 155
    assert page.count("<h1") == 1
    assert 'href="/register?track=teas7"' in page
    assert (
        "Take the full free {}-question {} practice test".format(
            sample["full_test_count"], sample["subject"]
        ) in page
        or "Start the free account-based {} test".format(sample["subject"]) in page
        or "Take the free {} test".format(sample["subject"]) in page
    )

    count = sum(len(group["questions"]) for group in sample["groups"])
    assert 8 <= count <= 10
    assert page.count("Correct answer:") == count
    schema = _jsonld(page)
    assert schema["@type"] == "Quiz"
    assert len(schema["hasPart"]) == count
    for question in schema["hasPart"]:
        assert question["@type"] == "Question"
        assert question["acceptedAnswer"]["text"]
        assert len(question["suggestedAnswer"]) == 3


def test_unknown_sample_page_is_404(client):
    assert client.get(SAMPLE_PATH_PREFIX + "history").status_code == 404


def test_sample_pages_in_sitemap_and_linked(client):
    sitemap = client.get("/sitemap.xml").get_data(as_text=True)
    for path in SAMPLE_PATHS:
        assert path + "</loc>" in sitemap
    for source in ("/", "/teas-7"):
        main = re.search(r"<main.*?</main>", client.get(source).get_data(as_text=True), re.DOTALL).group(0)
        for path in SAMPLE_PATHS:
            assert 'href="{}"'.format(path) in main
    footer = re.search(r"<footer.*?</footer>", client.get("/about").get_data(as_text=True), re.DOTALL).group(0)
    for path in SAMPLE_PATHS:
        assert 'href="{}"'.format(path) in footer


def test_faq_schema_matches_visible_questions(client):
    from routes.public import FAQS

    schema = _jsonld(client.get("/faq").get_data(as_text=True))
    assert schema["@type"] == "FAQPage"
    assert [item["name"] for item in schema["mainEntity"]] == [question for _, question, _ in FAQS]


@pytest.mark.parametrize("path", ["/", "/teas-7", "/hesi-a2", "/pricing", "/free-practice"])
def test_key_pages_have_keyword_metadata(client, path):
    page = client.get(path).get_data(as_text=True)
    heading = re.search(r"<h1>(.*?)</h1>", page, re.DOTALL).group(1)
    assert re.search("TEAS|HESI", heading)
    assert re.search("TEAS|HESI", _title(page))
    assert len(_title(page)) <= 60
    assert len(_description(page)) <= 155
    assert _jsonld(page)


def test_free_practice_card_details_and_links(app, client):
    with app.app_context():
        db = get_db()
        now = utcnow()
        exam_id = db.execute(
            """INSERT INTO exams (track,subject,slug,title,exam_kind,duration_minutes,is_free,is_published,created_at,updated_at)
               VALUES ('teas7','Mathematics','free-math','Free math sample','free_sample',57,1,1,?,?)""",
            (now, now),
        ).lastrowid
        for order in (1, 2):
            question_id = db.execute(
                """INSERT INTO questions (track,subject,question_type,stem_html,qa_status,created_at,updated_at)
                   VALUES ('teas7','Mathematics','mcq','Stem','published',?,?)""",
                (now, now),
            ).lastrowid
            db.execute("INSERT INTO exam_questions (exam_id,question_id,question_order) VALUES (?,?,?)",
                       (exam_id, question_id, order))
        db.commit()
    page = client.get("/free-practice").get_data(as_text=True)
    assert "2 questions · 57 minutes" in page
    assert 'href="/register?track=teas7&amp;next=/student/exams/{}">Start sample</a>'.format(exam_id) in page
    assert 'href="/login?track=teas7&amp;next=/student/exams/{}">Log in</a>'.format(exam_id) in page
    assert "Read free Math sample questions" in page
    hesi = client.get("/free-practice?track=hesi_a2").get_data(as_text=True)
    assert "Free samples are being prepared." in hesi
    assert "Browse free subject pages and available flashcard previews." in hesi
    assert "without an account" not in hesi
    assert "Read free TEAS 7 sample questions" not in hesi


def test_fonts_and_three_js_do_not_block(client):
    page = client.get("/").get_data(as_text=True)
    assert "fonts.googleapis.com/css2" in page and "display=swap" in page
    assert "Noto+Sans" not in page
    assert '<script src="https://cdn.jsdelivr.net/npm/three' not in page
    assert "@import" not in client.get("/static/css/tokens.css").get_data(as_text=True)
