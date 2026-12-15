"""Lucide icons: vendored asset, no CDN, and nav and shell wiring."""

import re
from pathlib import Path

import pytest

import webui
import webui.shell


@pytest.fixture(autouse=True)
def clean_registry(monkeypatch):
    """Each test starts from an empty registry and the shipped module list."""
    monkeypatch.setattr(webui, "_PAGES", {})
    monkeypatch.setattr(webui, "WEBUI_MODULES", ())
    monkeypatch.setattr(webui.pkgutil, "iter_modules", lambda *a, **k: [])


def test_vendored_lucide_asset_exists():
    path = Path(__file__).parent.parent / "webui" / "assets" / "lucide.min.js"
    assert path.exists()
    assert path.stat().st_size > 100000
    text = path.read_text(encoding="utf-8", errors="ignore")
    assert "createIcons" in text
    assert "@license lucide" in text


def test_no_cdn_anywhere():
    import cogs.dashboard as d

    assert "cdn." not in d.HTML_PAGE
    assert "cdn." not in d.CONFIG_PAGE
    assert "cdn." not in webui.shell.HELPERS_JS
    assert "unpkg" not in d.HTML_PAGE
    assert "unpkg" not in d.CONFIG_PAGE


def test_overview_has_icons():
    import cogs.dashboard as d

    assert "data-lucide" in d.HTML_PAGE
    assert "/assets/lucide.min.js" in d.HTML_PAGE
    assert "refreshIcons" in d.HTML_PAGE
    assert "KIND_ICONS" in d.HTML_PAGE
    assert 'data-lucide="banknote"' in d.HTML_PAGE


def _css_rule(css, selector):
    match = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", css)
    assert match, selector
    return match.group(1)


def test_overview_card_icons_align_with_text():
    import cogs.dashboard as d

    css = d.PAGE_CSS
    for selector in (".card-label", ".kpi-label", ".acct-rail-head"):
        rule = _css_rule(css, selector)
        assert "display:flex" in rule, selector
        assert "align-items:center" in rule, selector
        assert "gap:" in rule, selector
    for selector in (".timeline-kind", ".timeline-filters .chip"):
        rule = _css_rule(css, selector)
        assert "display:inline-flex" in rule, selector
        assert "align-items:center" in rule, selector
        assert "gap:" in rule, selector
    assert "align-self:center" in _css_rule(css, ".timeline-kind")
    gems = _css_rule(css, "#card-gems .card-label")
    assert "align-items:center" in gems
    assert "baseline" not in gems
    for selector in (
        ".card-label .lucide",
        ".kpi-label .lucide",
        ".timeline-kind .lucide",
        ".chip .lucide",
        ".acct-rail-head .lucide",
    ):
        rule = _css_rule(css, selector)
        assert "margin-right" not in rule, selector
        assert "vertical-align" not in rule, selector


def test_config_has_icons():
    import cogs.dashboard as d

    assert "/assets/lucide.min.js" in d.CONFIG_PAGE
    assert "SECTION_ICONS" in d.CONFIG_PAGE
    assert 'data-lucide="search"' in d.CONFIG_PAGE


def test_nav_has_icons():
    webui.register(webui.Page(slug="giveaway", title="Giveaways", nav="Giveaway", admin=False))
    webui.register(webui.Page(slug="gambling", title="Gambling", nav="Gambling", admin=False))
    webui.register(webui.Page(slug="maintenance", title="Maintenance", nav="Maintenance", admin=False))
    markup = webui.nav_html("giveaway", admin_open=False)
    assert 'data-lucide="gift"' in markup
    assert 'data-lucide="dices"' in markup
    assert 'data-lucide="refresh-ccw"' in markup
    assert 'data-lucide="bot"' in markup
    assert 'data-lucide="chevron-down"' in markup
    assert 'data-lucide="layout-dashboard"' in markup
    assert '<a href="/p/giveaway" class="active" aria-current="page">' in markup


def test_shell_loads_lucide_once():
    doc = webui.render(
        webui.Page(slug="s", title="S", nav="S", body="<p>x</p>"),
        None,
        admin_open=False,
    )
    assert doc.count("/assets/lucide.min.js") == 1
    assert "window.refreshIcons" in doc
