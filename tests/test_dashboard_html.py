"""Verify the dashboard HTML page renders correctly."""

import cogs.dashboard as d


class TestDashboardHTML:
    def test_html_doctype(self):
        assert "<!DOCTYPE html>" in d.HTML_PAGE

    def test_html_closing_tag(self):
        assert d.HTML_PAGE.strip().endswith("</html>")

    def test_has_header(self):
        assert "<header" in d.HTML_PAGE

    def test_has_kpi(self):
        assert "kpi-cash" in d.HTML_PAGE

    def test_has_timeline(self):
        assert "timeline-list" in d.HTML_PAGE

    def test_timeline_chips_cover_every_event_kind(self):
        """No event kind may hide behind a filter that has no chip."""
        import re

        from core import shared_state

        match = re.search(r"const KIND_ORDER = \[(.*?)\];", d.HTML_PAGE)
        assert match
        chips = re.findall(r"'([a-z]+)'", match.group(1))
        assert chips[0] == "all"
        assert set(chips[1:]) == {kind.value for kind in shared_state.EventKind}

    def test_has_sparkline_function(self):
        assert "spark(" in d.HTML_PAGE

    def test_has_inline_js_iife(self):
        assert "function()" in d.HTML_PAGE

    def test_has_glass_utility(self):
        assert ".glass" in d.HTML_PAGE

    def test_has_card_marker(self):
        assert "card" in d.HTML_PAGE

    def test_has_api_polling(self):
        assert "/api/status" in d.HTML_PAGE

    def test_first_run_sends_the_client_to_the_walkthrough(self):
        """A fresh install must reach the setup page from the status page."""
        assert "/api/welcome" in d.HTML_PAGE
        assert "location.replace('/welcome')" in d.HTML_PAGE
        assert "data.first_run" in d.HTML_PAGE

    def test_has_etag_support(self):
        import os
        path = os.path.join(os.path.dirname(__file__) or ".", "..", "cogs", "dashboard.py")
        with open(os.path.normpath(path), encoding="utf-8") as f:
            src = f.read()
        assert "If-None-Match" in src

    def test_esc_encodes_quotes(self):
        """A value placed inside an attribute must not break out of it."""
        assert "&quot;" in d.HTML_PAGE
        assert "&#39;" in d.HTML_PAGE

    def test_no_remote_assets(self):
        """The page must work on a LAN with no internet."""
        for url in ("rsms.me", "inter.css", "cdn.", "googleapis"):
            assert url not in d.HTML_PAGE

    def test_html_size_reasonable(self):
        assert 5000 < len(d.HTML_PAGE) < 115000

    def test_boss_denominator_follows_config(self, monkeypatch):
        """The ticket total comes from boss.tickets, not a fixed 3."""
        from core import config

        real_get = config.get

        def fake_get(path, default=None):
            if path == "boss.tickets":
                return 7
            return real_get(path, default)

        monkeypatch.setattr(config, "get", fake_get)
        page = d._render_page(d.HTML_PAGE)
        assert "/ 7" in page
        assert "const BOSS_TICKETS = 7;" in page

    def test_config_banner_states_the_rules(self):
        """The banner states scope, restart marking and the secrets rule."""
        assert "All bot behaviour settings in one place" in d.CONFIG_PAGE
        assert "config/settings.json" not in d.CONFIG_PAGE
        assert "Tokens and account keys live in" in d.CONFIG_PAGE
        assert 'href="/p/accounts"' in d.CONFIG_PAGE

    def test_inline_scripts_parse(self):
        """A stray character in a script must fail here, not in the browser."""
        import os
        import re
        import shutil
        import subprocess
        import tempfile

        scripts = re.findall(
            r"<script>(.*?)</script>", d._render_page(d.HTML_PAGE), re.DOTALL
        )
        assert scripts
        for script in scripts:
            stray = r"(^|\n)\s*<\s*(const|let|var|function|if|for|while|return|await)\b"
            assert not re.search(stray, script)
        node = shutil.which("node")
        if node is None:
            return
        for script in scripts:
            with tempfile.NamedTemporaryFile(
                "w", suffix=".js", delete=False, encoding="utf-8"
            ) as handle:
                handle.write(script)
                path = handle.name
            try:
                result = subprocess.run(
                    [node, "--check", path],
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                assert result.returncode == 0, result.stderr
            finally:
                os.unlink(path)

    def test_poll_skips_hidden_tabs_and_overlaps(self):
        """One poll at a time. A hidden tab sends no poll. One admin refresh."""
        start = d.HTML_PAGE.index("async function poll(forceRail){")
        end = d.HTML_PAGE.index("DOMContentLoaded", start)
        poll_src = d.HTML_PAGE[start:end]
        assert "document.hidden" in poll_src
        assert "pollInFlight" in poll_src
        assert poll_src.count("adminRefresh();") == 1

    def test_pulse_heart_click_does_not_navigate(self):
        """The first combo click must not follow the home link."""
        start = d.HTML_PAGE.index("function registerCombo(){")
        end = d.HTML_PAGE.index("let adminUnlocked", start)
        combo_src = d.HTML_PAGE[start:end]
        assert "pulse-heart" in combo_src
        assert ".preventDefault()" in combo_src

    def test_brand_mark_uses_logo_image(self):
        """The header mark shows the owl logo, not the heart art."""
        from webui.shell import _HEADER

        assert 'src="/brand.png"' in _HEADER
        assert 'src="/brand.png"' in d.HTML_PAGE
        assert 'src="/brand.png"' in d.CONFIG_PAGE
        assert 'id="pulse-heart"' in _HEADER
        assert "M12 20.2S5 15.9" not in d.HTML_PAGE
        assert "M12 20.2S5 15.9" not in _HEADER
        import inspect

        from webui import auth as webui_auth

        assert '"/brand.png"' in inspect.getsource(webui_auth._middleware)

    def test_poll_renders_do_not_steal_focus(self):
        """A poll render must skip a container that holds keyboard focus."""
        assert "host.contains(document.activeElement)" in d.HTML_PAGE
        assert "filters.contains(document.activeElement)" in d.HTML_PAGE
        assert "renderTimeline(lastSnapshot || d, true)" in d.HTML_PAGE
        assert "renderRail(data, sel, forceRail)" in d.HTML_PAGE
        assert "poll(true)" in d.HTML_PAGE

    def test_timeline_priority_and_wcl_counters_are_escaped(self):
        """Values in a class or in HTML must go through esc first."""
        assert "esc(ev.priority" in d.HTML_PAGE
        assert "esc(lbFound)" in d.HTML_PAGE
        assert "esc(lbTotal)" in d.HTML_PAGE
        assert "esc(crFound)" in d.HTML_PAGE
        assert "esc(crTotal)" in d.HTML_PAGE

    def test_config_save_sends_only_changed_fields(self):
        """A save must not resend the whole schema."""
        assert "function sameValue(" in d.CONFIG_PAGE
        assert "if(!sameValue(next, valueAt(f.path))) patch[f.path]=next;" in (
            d.CONFIG_PAGE
        )

    def test_overview_renders_checklist_quests_and_timeline(self):
        page = d._render_page(d.HTML_PAGE)
        assert 'id="wcl-items"' in page
        assert 'id="ov-ah-return"' in page
        assert "ahReturnText" in page
        assert "quest_rows" in page
        assert "checklist_items" in page
        assert "no cash checks yet" in page
        assert '<article class="card col-8" id="card-timeline">' in page
        assert "bottleneck_secs" in page
        assert "slot_numbers" in page
        start = page.index("const invList")
        end = page.index("// Quests", start)
        inv_render = page[start:end]
        assert "const items = allItems;" in inv_render
        assert ".sort(" not in inv_render

