import re

import config


def _price_text(amount_minor):
    dollars, cents = divmod(amount_minor, 100)
    return "{}.{:02d}".format(dollars, cents) if cents else str(dollars)


def test_track_landing_pages_show_catalog_pricing_and_track_links(client):
    for path, track in (("/teas-7", "teas7"), ("/hesi-a2", "hesi_a2")):
        page = client.get(path).get_data(as_text=True)
        assert config.PRICING_MESSAGE in page
        assert 'href="/refund-policy"' in page
        assert "pricing-card--featured" in page
        assert "Most Popular" in page
        for key, plan in config.PLAN_CATALOG.items():
            assert plan["name"] in page
            assert (
                '<span class="currency">$</span>{}'.format(
                    _price_text(plan["amount_minor"])
                )
                in page
            )
            assert "{} days of access".format(plan["access_days"]) in page
            assert 'href="/pricing?track={}#plan-{}"'.format(track, key) in page


def test_catalog_price_changes_update_every_price_summary(app, client, monkeypatch):
    monkeypatch.setitem(config.PLAN_CATALOG["days_30"], "amount_minor", 7150)
    for path in ("/", "/teas-7", "/hesi-a2", "/pricing", "/faq"):
        page = client.get(path).get_data(as_text=True)
        visible_text = re.sub(r"<[^>]+>", "", page)
        assert "$71.50" in visible_text
        assert "$59" not in visible_text


def test_pricing_message_is_hidden_when_configured_empty(app, client, monkeypatch):
    monkeypatch.setattr(config, "PRICING_MESSAGE", "")
    for path in ("/teas-7", "/hesi-a2", "/pricing"):
        page = client.get(path).get_data(as_text=True)
        assert "One-time payment. No subscription and no auto-renewal." not in page
        assert 'class="pricing-message"' not in page


def test_pricing_page_uses_shared_tiers_and_keeps_role_actions(app, client):
    page = client.get("/pricing?track=hesi_a2").get_data(as_text=True)
    assert 'data-track-choice="hesi_a2"' in page
    assert 'href="/refund-policy"' in page
    assert "Both exams" not in page
    for key in config.PLAN_CATALOG:
        assert 'id="plan-{}"'.format(key) in page

