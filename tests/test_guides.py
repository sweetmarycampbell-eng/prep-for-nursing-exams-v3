import html as html_lib
import json
import re

import pytest

from guides import GUIDES

SAMPLE_PATHS = ["/teas-7-practice-questions/" + slug for slug in ("science", "reading", "math", "english")]


def _main(page):
    return re.search(r"<main.*?</main>", page, re.DOTALL).group(0)


@pytest.mark.parametrize("slug", list(GUIDES))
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
    assert "Study Guides" in re.search(r"<title>(.*?)</title>", page).group(1)
    paths = ["/guides/" + slug for slug in GUIDES]
    main = _main(page)
    assert 'href="/register?track=teas7"' in main
    assert 'href="/register?track=hesi_a2"' in main
    teas = _main(client.get("/teas-7").get_data(as_text=True))
    footer = re.search(r"<footer.*?</footer>", client.get("/about").get_data(as_text=True), re.DOTALL).group(0)
    sitemap = client.get("/sitemap.xml").get_data(as_text=True)
    for path in paths:
        assert 'href="{}"'.format(path) in _main(page)
    for path in ["/guides"] + paths:
        assert 'href="{}"'.format(path) in teas
        assert 'href="{}"'.format(path) in footer
        assert path + "</loc>" in sitemap


def test_unknown_guide_is_404(client):
    assert client.get("/guides/index").status_code == 404
    assert client.get("/guides/nope").status_code == 404
