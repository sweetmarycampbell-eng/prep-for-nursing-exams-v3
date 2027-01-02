import html as html_lib
import json
import re

import pytest

from guides import GUIDES, published_guides

SAMPLE_PATHS = ["/teas-7-practice-questions/" + slug for slug in ("science", "reading", "math", "english")]
PUBLISHED_GUIDES = published_guides()


def _main(page):
    return re.search(r"<main.*?</main>", page, re.DOTALL).group(0)


@pytest.mark.parametrize("slug", list(PUBLISHED_GUIDES))
def test_guide_page(client, slug):
    guide = GUIDES[slug]
    response = client.get("/guides/" + slug)
    assert response.status_code == 200
    page = response.get_data(as_text=True)
    assert html_lib.unescape(re.search(r"<title>(.*?)</title>", page).group(1)) == guide["title"]
    assert len(guide["title"]) <= 60 and len(guide["description"]) <= 155
    assert page.count("<h1") == 1
    main = _main(page)
    assert 'aria-label="Breadcrumb"' in main
    for anchor, heading in guide["sections"]:
        assert 'href="#{}"'.format(anchor) in main
        assert '<h2 id="{}">{}</h2>'.format(anchor, heading) in main
    for path in SAMPLE_PATHS + [
        "/free-practice", "/teas-7", "/pricing",
        "/register?track=teas7", "/register?track=hesi_a2",
    ]:
        assert 'href="{}"'.format(path) in main
    for path in set(re.findall(r'href="(/[^"]*)"', main)):
        assert client.get(path).status_code == 200, path

    article, crumbs = json.loads(re.search(r'<script type="application/ld\+json">(.*?)<\/script>', page, re.DOTALL).group(1))
    assert article["@type"] == "Article"
    assert article["headline"] == guide["heading"]
    assert article["description"] == guide["description"]
    assert article["datePublished"] and article["dateModified"]
    assert article["publisher"]["name"] == "PrepForNursingExams"
    assert crumbs["@type"] == "BreadcrumbList"
    assert crumbs["itemListElement"][-1]["item"].endswith("/guides/" + slug)


def test_guides_index_sitemap_and_links(client):
    response = client.get("/guides")
    assert response.status_code == 200
    page = response.get_data(as_text=True)
    title = html_lib.unescape(re.search(r"<title>(.*?)</title>", page).group(1))
    description = html_lib.unescape(
        re.search(r'<meta name="description" content="(.*?)">', page).group(1)
    )
    assert "Study Guides" in title
    assert len(title) <= 60 and len(description) <= 155
    assert 'rel="canonical" href="https://www.prepfornursingexams.com/guides"' in page
    paths = ["/guides/" + slug for slug in PUBLISHED_GUIDES]
    main = _main(page)
    assert 'href="/register?track=teas7"' in main
    assert 'href="/register?track=hesi_a2"' in main
    teas = _main(client.get("/teas-7").get_data(as_text=True))
    hesi = _main(client.get("/hesi-a2").get_data(as_text=True))
    footer = re.search(r"<footer.*?</footer>", client.get("/about").get_data(as_text=True), re.DOTALL).group(0)
    sitemap = client.get("/sitemap.xml").get_data(as_text=True)
    for path in paths:
        assert 'href="{}"'.format(path) in _main(page)
    for path in ["/guides"] + paths:
        assert 'href="{}"'.format(path) in teas
        assert 'href="{}"'.format(path) in footer
        assert path + "</loc>" in sitemap
    assert 'href="/guides/teas-vs-hesi-a2"' in hesi
    for path in ["/guides/teas-7-score-requirements", "/guides/how-to-study-for-the-teas-7"]:
        assert path not in hesi


def test_guide_index_filters_by_track(client):
    teas = _main(client.get("/guides?track=teas7").get_data(as_text=True))
    hesi = _main(client.get("/guides?track=hesi_a2").get_data(as_text=True))
    assert "/guides/teas-7-score-requirements" in teas
    assert "/guides/how-to-study-for-the-teas-7" in teas
    assert "/guides/teas-7-score-requirements" not in hesi
    assert "/guides/teas-vs-hesi-a2" in hesi


def test_guide_draft_slots_are_private(client):
    drafts = [slug for slug, guide in GUIDES.items() if not guide["published"]]
    index = client.get("/guides").get_data(as_text=True)
    sitemap = client.get("/sitemap.xml").get_data(as_text=True)
    for slug in drafts:
        path = "/guides/" + slug
        assert client.get(path).status_code == 404
        assert path not in index
        assert path + "</loc>" not in sitemap


def test_new_guide_metadata_and_template_publish_to_index_and_sitemap(client, monkeypatch):
    slug = "test-guide-entry"
    guide = {
        "title": "Test Guide Entry",
        "short_title": "Test Guide",
        "heading": "Test Guide Entry",
        "description": "A test guide entry description.",
        "kicker": "Test",
        "summary": "A published guide used to test the metadata-driven framework.",
        "intro": "A short test introduction.",
        "published": "2027-01-02",
        "modified": "2027-01-03",
        "updated_label": "January 3, 2027",
        "sections": [["overview", "Overview"]],
        "sources": [],
        "tracks": ("hesi_a2",),
        "related_subjects": (
            {"track": "hesi_a2", "subject": "Math"},
        ),
        "related_free_tests": (
            {"track": "hesi_a2", "kind": "diagnostic"},
            {"track": "hesi_a2", "kind": "subject", "subject": "Reading"},
        ),
        "reviewer": "Test Reviewer",
        "template": "teas-7-score-requirements",
    }
    monkeypatch.setitem(GUIDES, slug, guide)
    test_catalog = {
        "track_label": "HESI A2",
        "diagnostic_url": "/free-practice/diagnostic/hesi-a2",
        "mixed_url": "/free-practice/hesi-a2",
        "subjects": [
            {"subject": "Reading", "url": "/free-practice/hesi-a2/reading"},
        ],
    }

    def fake_public_test_catalog(track=None):
        return (
            {"hesi_a2": test_catalog}
            if track in (None, "hesi_a2")
            else {}
        )

    monkeypatch.setattr("routes.public.public_test_catalog", fake_public_test_catalog)

    page = client.get("/guides/" + slug)
    assert page.status_code == 200
    content = page.get_data(as_text=True)
    article, _ = json.loads(
        re.search(r'<script type="application/ld\+json">(.*?)</script>', content, re.DOTALL).group(1)
    )
    assert article["dateModified"] == guide["modified"]
    assert article["reviewedBy"]["name"] == "Test Reviewer"
    assert "Reviewed by Test Reviewer" in content
    assert "/hesi-a2-practice-questions/math" in content
    assert "/free-practice/diagnostic/hesi-a2" in content
    assert "/free-practice/hesi-a2/reading" in content
    assert "/guides/" + slug in client.get("/guides").get_data(as_text=True)
    subject_page = client.get("/hesi-a2-practice-questions/math").get_data(as_text=True)
    assert "/guides/" + slug in subject_page
    assert "/guides/" + slug + "</loc>" in client.get("/sitemap.xml").get_data(as_text=True)

    guide["published"] = False
    assert client.get("/guides/" + slug).status_code == 404
    assert "/guides/" + slug not in client.get("/guides").get_data(as_text=True)
    assert "/guides/" + slug + "</loc>" not in client.get("/sitemap.xml").get_data(as_text=True)


def test_unknown_guide_is_404(client):
    assert client.get("/guides/index").status_code == 404
    assert client.get("/guides/nope").status_code == 404
