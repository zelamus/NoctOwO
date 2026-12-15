"""Dashboard themes: stock default, per-theme overrides, Settings picker."""

import webui
import webui.shell


def test_default_tokens_are_t3_stock_blue():
    import cogs.dashboard as d

    root = d.PAGE_CSS.split("*/", 1)[-1]
    assert "--accent:      #366FFB;" in d.PAGE_CSS
    assert "--canvas:      #0A0A0A;" in d.PAGE_CSS
    assert "--surface:     #111111;" in d.PAGE_CSS
    assert root.count("#366FFB") >= 1


def test_every_theme_has_an_override_block():
    import cogs.dashboard as d

    for slug in ("current", "t3plum", "electric", "ocean", "ember"):
        assert f'html[data-theme="{slug}"]' in d.PAGE_CSS, slug
    assert "--brand-grad" in d.PAGE_CSS
    assert "--btn-ink" in d.PAGE_CSS
    assert "var(--brand-grad)" in d.PAGE_CSS
    assert "var(--btn-ink)" in d.PAGE_CSS
    assert "var(--glow)" in d.PAGE_CSS


def test_old_indigo_tints_route_through_variables():
    import cogs.dashboard as d

    assert d.PAGE_CSS.count("rgba(124,134,255") == 1
    assert "color-mix(in srgb, var(--accent)" in d.PAGE_CSS
    assert "color-mix(in srgb, var(--amber)" in d.PAGE_CSS


def test_settings_themes_tab_shows_palettes():
    import cogs.dashboard as d

    page = d.CONFIG_PAGE
    assert 'id="config-themes"' in page
    for slug in ("t3stock", "current", "t3plum", "electric", "ocean", "ember"):
        assert f'data-theme-card="{slug}"' in page, slug
        assert f'data-theme-apply="{slug}"' in page, slug
    assert "#366FFB" in page
    assert "#7178FF" in page
    assert "#DB2777" in page
    assert "Apply theme" not in page
    assert "#366FFB accent" not in page
    assert page.count('class="theme-row"') == 6
    assert "sections:['General','Dashboard','Themes']" in page
    assert "grid-template-columns:repeat(3,1fr)" in page
    assert "data-lucide=\"palette\"" in page
    assert "function applyTheme" in page
    assert "showSection('Themes')" in page or 'showSection("Themes")' in page


def test_head_snippet_applies_saved_theme_everywhere():
    import cogs.dashboard as d

    snippet = "document.documentElement.dataset.theme=t"
    assert snippet in d.HTML_PAGE
    assert snippet in d.CONFIG_PAGE
    doc = webui.shell.page_doc("T", "", "<p>x</p>")
    assert snippet in doc
    assert "'owo-theme'" in doc
    assert doc.count("/assets/lucide.min.js") == 1
