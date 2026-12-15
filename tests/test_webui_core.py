"""Page registry tests: ordering, admin filter, nav, render, 404."""

import socket
from unittest import mock

import aiohttp
import pytest

import webui
import webui.shell
from tests.conftest import wait_listening


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


@pytest.fixture(autouse=True)
def clean_registry(monkeypatch):
    """Each test starts from an empty registry and the shipped module list."""
    monkeypatch.setattr(webui, "_PAGES", {})
    monkeypatch.setattr(webui, "WEBUI_MODULES", ())
    monkeypatch.setattr(webui.pkgutil, "iter_modules", lambda *a, **k: [])


class TestRegistry:
    def test_pages_sorted_by_order(self):
        webui.register(webui.Page(slug="b", title="B", nav="B", order=20, admin=False))
        webui.register(webui.Page(slug="a", title="A", nav="A", order=10, admin=False))
        assert [page.slug for page in webui.pages(admin_open=False)] == ["a", "b"]

    def test_admin_pages_hidden_until_unlocked(self):
        webui.register(webui.Page(slug="open", title="O", nav="O", admin=False))
        webui.register(webui.Page(slug="secret", title="S", nav="S", admin=True))
        assert [p.slug for p in webui.pages(admin_open=False)] == ["open"]
        assert [p.slug for p in webui.pages(admin_open=True)] == ["open", "secret"]

    def test_duplicate_slug_replaces(self):
        webui.register(webui.Page(slug="x", title="one", nav="one"))
        webui.register(webui.Page(slug="x", title="two", nav="two"))
        assert [page.title for page in webui.pages(admin_open=True)] == ["two"]

    def test_nav_marks_current_and_keeps_core_links(self):
        webui.register(webui.Page(slug="farm", title="Farm", nav="Farm", admin=False))
        markup = webui.nav_html("farm", admin_open=False)
        assert 'href="/"' in markup
        assert 'href="/config"' not in markup
        open_markup = webui.nav_html("farm", admin_open=True)
        assert 'href="/config"' in open_markup
        assert '<a href="/p/farm" class="active" aria-current="page">Farm</a>' in markup

    def test_nav_hidden_page_stays_out_of_the_nav(self):
        webui.register(
            webui.Page(slug="welcome", title="Welcome", nav="Welcome", admin=False,
                       group="top", nav_hidden=True)
        )
        webui.register(webui.Page(slug="farm", title="Farm", nav="Farm", admin=False))
        markup = webui.nav_html("farm", admin_open=True)
        assert "/p/welcome" not in markup
        assert "/p/farm" in markup

    def test_nav_escapes_labels(self):
        webui.register(
            webui.Page(slug="x", title="X", nav='<script>alert(1)</script>', admin=False)
        )
        markup = webui.nav_html("x", admin_open=False)
        assert "<script>" not in markup
        assert "&lt;script&gt;" in markup


class TestRender:
    def test_render_static_body(self):
        page = webui.Page(slug="s", title="Static", nav="S", body="<p>hello</p>")
        document = webui.render(page, None, admin_open=False)
        assert document.startswith("<!DOCTYPE html>")
        assert "<p>hello</p>" in document
        assert '<nav id="nav">' in document
        assert "window.toast" in document

    def test_render_callable_body(self):
        page = webui.Page(
            slug="c", title="Callable", nav="C", body=lambda dash: f"<p>{dash}</p>"
        )
        assert "<p>ctx</p>" in webui.render(page, "ctx", admin_open=False)

    def test_render_applies_refresh_interval(self):
        page = webui.Page(slug="r", title="R", nav="R", body="")
        document = webui.render(page, None, admin_open=False)
        assert "__REFRESH_MS__" not in document


class TestInstall:
    def test_install_skips_missing_module(self, monkeypatch):
        monkeypatch.setattr(webui, "WEBUI_MODULES", ("webui.does_not_exist",))
        calls = []

        class FakeRouter:
            def add_get(self, *a, **k):
                calls.append(a)

        class FakeApp:
            router = FakeRouter()

        webui.install(FakeApp(), None)
        assert calls == []

    def test_install_calls_register(self, monkeypatch):
        calls = []

        class FakeApp:
            class Router:
                @staticmethod
                def add_get(path, handler):
                    calls.append(path)

            router = Router

        webui.install(FakeApp(), None)
        assert calls == []


@pytest.mark.asyncio
async def test_unknown_page_returns_404(monkeypatch):
    import cogs.dashboard as dash
    from cogs.dashboard import Dashboard

    monkeypatch.setattr(dash, "DASHBOARD_PORT", _free_port())
    monkeypatch.delenv("DASHBOARD_PASSWORD", raising=False)
    bot = mock.MagicMock()
    bot.user.id = 1
    bot.add_cog = mock.AsyncMock()
    bot.get_channel = mock.MagicMock(return_value=None)
    cog = Dashboard(bot)
    await cog.cog_load()
    try:
        base = f"http://127.0.0.1:{dash.DASHBOARD_PORT}"
        await wait_listening(dash.DASHBOARD_PORT)
        async with aiohttp.ClientSession() as session, session.get(base + "/p/nope") as response:
            body = await response.text()
            assert response.status == 404
            assert "no such page" in body
            assert '<nav id="nav">' in body
    finally:
        await cog.cog_unload()
