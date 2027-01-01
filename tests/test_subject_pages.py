import html
import json
import re
import xml.etree.ElementTree as ET

from config import SITE_CONFIG
from db import get_db, utcnow
from subject_pages import SUBJECT_PAGE_REGISTRY


def _schemas(page):
    return [
        json.loads(value)
        for value in re.findall(
            r'<script type="application/ld\+json">(.*?)</script>',
            page,
            re.DOTALL,
        )
    ]


def _seed_free_question(
    app, track, subject, exam_suffix, order, *,
    stem="Free sample question", subtopic="Sample topic", passage_id=None,
    qa_status="published", free=True, options=None,
):
    with app.app_context():
        db = get_db()
        now = utcnow()
        slug = "{}-{}-{}".format(track, subject.lower().replace(" ", "-"), exam_suffix)
        exam_id = db.execute(
            """INSERT INTO exams
               (track,subject,title,slug,exam_kind,duration_minutes,is_free,
                is_published,created_at,updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (
                track, subject, "{} {}".format(subject, exam_suffix), slug,
                "free_sample", 25, int(free), 1, now, now,
            ),
        ).lastrowid
        question_id = db.execute(
            """INSERT INTO questions
               (track,subject,subtopic,question_type,stem_html,passage_id,
                correct_answer_json,rationale_concept,rationale_steps,
                distractor_notes_json,mnemonic,qa_status,created_at,updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                track, subject, subtopic, "mcq", stem, passage_id,
                json.dumps("A"), "A safe concept", "A safe explanation",
                json.dumps({"B": "A safe distractor note"}), "A safe cue",
                qa_status, now, now,
            ),
        ).lastrowid
        option_rows = options or [
            ("A", "Correct choice", 1),
            ("B", "Incorrect choice", 0),
        ]
        for index, (key, text, correct) in enumerate(option_rows):
            db.execute(
                """INSERT INTO options
                   (question_id,option_key,text_html,is_correct,sort_order)
                   VALUES (?,?,?,?,?)""",
                (question_id, key, text, correct, index),
            )
        db.execute(
            "INSERT INTO exam_questions (exam_id,question_id,question_order) VALUES (?,?,?)",
            (exam_id, question_id, order),
        )
        db.commit()
    return question_id


def test_all_subject_pages_have_unique_seo_and_faq_breadcrumb_schema(client):
    all_pages = [
        page for pages in SUBJECT_PAGE_REGISTRY.values() for page in pages
    ]
    assert len(all_pages) == 12
    titles = set()
    descriptions = set()
    for page_info in all_pages:
        response = client.get(page_info["path"])
        assert response.status_code == 200, page_info["path"]
        page = response.get_data(as_text=True)
        title = html.unescape(re.search(r"<title>(.*?)</title>", page).group(1))
        description = html.unescape(
            re.search(r'<meta name="description" content="(.*?)">', page).group(1)
        )
        assert len(title) <= 60
        assert len(description) <= 155
        assert title not in titles
        assert description not in descriptions
        titles.add(title)
        descriptions.add(description)
        assert page.count("<h1") == 1
        assert '<link rel="canonical" href="{}{}">'.format(
            SITE_CONFIG["canonical_base_url"].rstrip("/"), page_info["path"]
        ) in page
        decoded_page = html.unescape(page)
        schemas = _schemas(page)
        faq = next(schema for schema in schemas if schema.get("@type") == "FAQPage")
        breadcrumbs = next(
            schema for schema in schemas if schema.get("@type") == "BreadcrumbList"
        )
        assert 3 <= len(faq["mainEntity"]) <= 6
        for item in faq["mainEntity"]:
            assert item["name"] in decoded_page
            assert item["acceptedAnswer"]["text"] in decoded_page
        assert 'aria-label="Breadcrumb"' in page
        assert breadcrumbs["itemListElement"][-1]["item"].endswith(page_info["path"])
        assert str(page_info["question_count"]) in page
        assert "{} minutes".format(page_info["minutes"]) in page


def test_subject_pages_use_published_free_samples_and_respect_limit(app, client):
    _seed_free_question(
        app, "hesi_a2", "Chemistry", "free-one", 1,
        stem="HESI_FREE_SAMPLE_1", subtopic="Chemical reactions",
    )
    _seed_free_question(
        app, "hesi_a2", "Chemistry", "free-two", 2,
        stem="HESI_FREE_SAMPLE_2", subtopic="Solutions",
    )
    _seed_free_question(
        app, "hesi_a2", "Chemistry", "paid", 1,
        stem="PAID_SAMPLE_MUST_NOT_APPEAR", free=False,
    )
    _seed_free_question(
        app, "hesi_a2", "Chemistry", "draft", 1,
        stem="DRAFT_SAMPLE_MUST_NOT_APPEAR", qa_status="draft",
    )
    app.config["PUBLIC_SUBJECT_PAGE_QUESTION_LIMIT"] = 1

    response = client.get("/hesi-a2-practice-questions/chemistry")
    page = response.get_data(as_text=True)
    assert response.status_code == 200
    assert page.count('class="card sample-question"') == 1
    assert "HESI_FREE_SAMPLE_1" in page
    assert "HESI_FREE_SAMPLE_2" not in page
    assert "PAID_SAMPLE_MUST_NOT_APPEAR" not in page
    assert "DRAFT_SAMPLE_MUST_NOT_APPEAR" not in page
    assert "Chemical reactions" in page
    assert "Correct choice" in page
    assert "A safe explanation" in page
    assert 'href="/free-practice/hesi-a2/chemistry"' in page


def test_subject_page_keeps_a_passage_with_its_questions(app, client):
    with app.app_context():
        db = get_db()
        passage_id = db.execute(
            """INSERT INTO passages (track,subject,title,body_html,created_at)
               VALUES ('hesi_a2','Reading','HESI sample passage',?,?)""",
            ("First passage paragraph.\n\nSecond passage paragraph.", utcnow()),
        ).lastrowid
        db.commit()
    _seed_free_question(
        app, "hesi_a2", "Reading", "reading-one", 1,
        stem="PASSAGE_QUESTION_ONE", passage_id=passage_id,
    )
    _seed_free_question(
        app, "hesi_a2", "Reading", "reading-two", 2,
        stem="PASSAGE_QUESTION_TWO", passage_id=passage_id,
    )
    page = client.get("/hesi-a2-practice-questions/reading").get_data(as_text=True)
    assert page.count('class="card sample-passage"') == 1
    assert page.count("HESI sample passage") == 1
    assert page.index("First passage paragraph") < page.index("PASSAGE_QUESTION_ONE")
    assert page.index("PASSAGE_QUESTION_ONE") < page.index("PASSAGE_QUESTION_TWO")
    assert 'class="passage-paragraph-number"' in page
    assert "Paragraph 1" in page and "Paragraph 2" in page


def test_subject_page_links_and_sitemap_include_all_tracks(client):
    all_pages = [
        page for pages in SUBJECT_PAGE_REGISTRY.values() for page in pages
    ]
    teas = client.get("/teas-7").get_data(as_text=True)
    hesi = client.get("/hesi-a2").get_data(as_text=True)
    free_practice = client.get("/free-practice").get_data(as_text=True)
    hesi_filtered = client.get("/free-practice?track=hesi_a2").get_data(as_text=True)
    footer = client.get("/about").get_data(as_text=True)
    sitemap = client.get("/sitemap.xml").get_data(as_text=True)
    root = ET.fromstring(sitemap)
    locations = [
        element.text for element in root.iter()
        if element.tag.endswith("loc")
    ]

    for page in SUBJECT_PAGE_REGISTRY["teas7"]:
        assert page["path"] in teas
        assert page["path"] in free_practice
        assert page["path"] in footer
    for page in SUBJECT_PAGE_REGISTRY["hesi_a2"]:
        assert page["path"] in hesi
        assert page["path"] in free_practice
        assert page["path"] in hesi_filtered
        assert page["path"] in footer
    for page in all_pages:
        assert SITE_CONFIG["canonical_base_url"].rstrip("/") + page["path"] in locations

    for slug in ("science", "reading", "math", "english"):
        assert client.get("/teas-7-practice-questions/" + slug).status_code == 200
