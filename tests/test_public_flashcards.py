import json
import re

import config
from db import get_db, utcnow


def _insert_flashcards(app, track, subject, count, published=True, label=""):
    with app.app_context():
        db = get_db()
        now = utcnow()
        for number in range(1, count + 1):
            prefix = (
                "{} {}".format(label, number)
                if label
                else "{} {} {}".format(track, subject, number)
            )
            db.execute(
                """INSERT INTO flashcards
                   (track,subject,subtopic,front_html,back_html,mnemonic,is_published,created_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (
                    track,
                    subject,
                    "Subtopic {}".format(number),
                    "<p>{} front</p>".format(prefix),
                    "<p>{} back</p>".format(prefix),
                    "<p>{} cue</p>".format(prefix),
                    int(published),
                    now,
                ),
            )
        db.commit()


def _jsonld_documents(page):
    return [
        json.loads(value)
        for value in re.findall(
            r'<script type="application/ld\+json">(.*?)</script>',
            page,
            re.DOTALL,
        )
    ]


def _meta(page):
    title = re.search(r"<title>(.*?)</title>", page, re.DOTALL).group(1)
    description = re.search(
        r'<meta name="description" content="(.*?)">', page
    ).group(1)
    canonical = re.search(
        r'<link rel="canonical" href="(.*?)">', page
    ).group(1)
    return title, description, canonical


def test_public_flashcard_pages_use_only_published_limited_cards(app, client):
    _insert_flashcards(app, "teas7", "Reading", 6, label="TEAS reading")
    _insert_flashcards(app, "teas7", "Science", 2, published=False, label="Hidden science")
    _insert_flashcards(app, "hesi_a2", "Biology", 2, label="HESI biology")
    _insert_flashcards(app, "hesi_a2", "Physics", 1, published=False, label="Hidden physics")

    index = client.get("/flashcards")
    teas_track = client.get("/flashcards/teas-7")
    teas_deck = client.get("/flashcards/teas-7/reading")
    hesi_track = client.get("/flashcards/hesi-a2")
    hesi_deck = client.get("/flashcards/hesi-a2/biology")
    responses = (index, teas_track, teas_deck, hesi_track, hesi_deck)
    assert all(response.status_code == 200 for response in responses)

    pages = [response.get_data(as_text=True) for response in responses]
    metas = [_meta(page) for page in pages]
    assert len({title for title, _, _ in metas}) == len(metas)
    assert len({description for _, description, _ in metas}) == len(metas)
    for title, description, canonical in metas:
        assert len(title) <= 60
        assert len(description) <= 155
        assert canonical.startswith("https://www.prepfornursingexams.com/flashcards")
    for page in pages:
        assert page.count("<h1") == 1
        schemas = _jsonld_documents(page)
        assert any(schema["@type"] == "CollectionPage" for schema in schemas)
        breadcrumb = next(schema for schema in schemas if schema["@type"] == "BreadcrumbList")
        assert breadcrumb["itemListElement"]

    index_page, teas_track_page, teas_deck_page, hesi_track_page, hesi_deck_page = pages
    assert "/flashcards/teas-7/reading" in index_page
    assert "/flashcards/hesi-a2/biology" in index_page
    assert "Hidden science" not in index_page + teas_track_page
    assert "Hidden physics" not in index_page + hesi_track_page
    assert "1 subject deck · 6 published cards" in index_page
    assert "1 subject deck · 2 published cards" in index_page
    assert "2 published cards" in hesi_track_page
    assert "Programs choose which HESI A2 subjects they require." in hesi_track_page

    for number in range(1, 6):
        assert "TEAS reading {} front".format(number) in teas_deck_page
        assert "TEAS reading {} back".format(number) in teas_deck_page
        assert "TEAS reading {} cue".format(number) in teas_deck_page
    assert "TEAS reading 6 front" not in teas_deck_page
    assert "1 additional published card is not included in this preview." in teas_deck_page
    assert 'href="/free-practice?track=teas7"' in teas_deck_page
    assert 'href="/pricing?track=teas7"' in teas_deck_page
    assert 'href="/register?track=teas7"' in teas_deck_page
    assert "HESI biology 2 front" in hesi_deck_page
    assert "Hidden physics" not in hesi_deck_page


def test_flashcard_pages_sitemap_and_site_links_follow_published_decks(app, client):
    _insert_flashcards(app, "teas7", "Reading", 1)
    _insert_flashcards(app, "hesi_a2", "Biology", 1)
    _insert_flashcards(app, "hesi_a2", "Physics", 1, published=False, label="Hidden")

    sitemap = client.get("/sitemap.xml").get_data(as_text=True)
    assert "/flashcards</loc>" in sitemap
    assert "/flashcards/teas-7</loc>" in sitemap
    assert "/flashcards/teas-7/reading</loc>" in sitemap
    assert "/flashcards/hesi-a2</loc>" in sitemap
    assert "/flashcards/hesi-a2/biology</loc>" in sitemap
    assert "/flashcards/hesi-a2/physics</loc>" not in sitemap
    assert client.get("/flashcards/hesi-a2/physics").status_code == 404

    for path in ("/", "/teas-7", "/hesi-a2"):
        page = client.get(path).get_data(as_text=True)
        assert 'href="/flashcards"' in page
    teas_subject = client.get("/teas-7-practice-questions/reading").get_data(as_text=True)
    assert 'href="/flashcards/teas-7/reading"' in teas_subject
    hesi_subject = client.get("/hesi-a2-practice-questions/biology").get_data(as_text=True)
    assert 'href="/flashcards/hesi-a2/biology"' in hesi_subject


def test_flashcard_decks_are_discovered_and_colliding_slugs_remain_unique(app, client):
    _insert_flashcards(app, "teas7", "A/B", 1)
    _insert_flashcards(app, "teas7", "A B", 1)
    page = client.get("/flashcards/teas-7").get_data(as_text=True)
    paths = re.findall(r'href="(/flashcards/teas-7/[^"]+)"', page)
    deck_paths = sorted({path for path in paths if path.count("/") == 3})
    assert len(deck_paths) == 2
    assert deck_paths[0] != deck_paths[1]
    assert all(client.get(path).status_code == 200 for path in deck_paths)


def test_flashcard_html_uses_safe_display_filter(app, client):
    _insert_flashcards(app, "teas7", "Mathematics", 1, label="<script>alert(1)</script>")
    response = client.get("/flashcards/teas-7/mathematics")
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "<script>alert(1)</script>" not in body
    assert "&lt;script&gt;" in body


def test_flashcard_preview_limit_uses_config(app, client, monkeypatch):
    _insert_flashcards(app, "teas7", "Science", 3)
    monkeypatch.setattr(config, "PUBLIC_FLASHCARD_PREVIEW_COUNT", 2)
    page = client.get("/flashcards/teas-7/science").get_data(as_text=True)
    assert "teas7 Science 1 front" in page
    assert "teas7 Science 2 front" in page
    assert "teas7 Science 3 front" not in page
    assert "1 additional published card is not included in this preview." in page


def test_long_subjects_keep_metadata_within_limits_and_distinct(app, client):
    common = "Very long subject name " + "x" * 70
    subjects = (common + "alpha", common + "beta")
    for subject in subjects:
        _insert_flashcards(app, "teas7", subject, 1)
    track_page = client.get("/flashcards/teas-7").get_data(as_text=True)
    paths = re.findall(
        r'<h2><a href="(/flashcards/teas-7/[^"]+)"',
        track_page,
    )
    metadata = [_meta(client.get(path).get_data(as_text=True)) for path in paths]
    titles = [item[0] for item in metadata]
    descriptions = [item[1] for item in metadata]
    assert len(set(titles)) == len(subjects)
    assert len(set(descriptions)) == len(subjects)
    assert all(len(title) <= 60 for title in titles)
    assert all(len(description) <= 155 for description in descriptions)
