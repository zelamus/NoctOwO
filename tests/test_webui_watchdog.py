"""webui/watchdog.py — state route, coroutine snapshot and check.

Every handler is called directly with a fake request.  No server and no sleep.
"""

import json

import pytest
from aiohttp.test_utils import make_mocked_request

import webui.watchdog as page
from core import shared_state


class _Dashboard:
    """Stub dashboard: an optional watchdog object and the gate passthrough."""

    def __init__(self, watchdog=None):
        self.watchdog = watchdog

    def guard(self, handler):
        return handler


class _FakeWatchdog:
    """Stub watchdog with an async check and a fixed history."""

    def __init__(self, entries=None):
        self.calls = 0
        self.entries = list(entries or [])

    async def check_once(self):
        self.calls += 1
        return "ok"

    def history(self):
        return list(self.entries)


@pytest.mark.asyncio
async def test_state_tolerates_snapshot_without_watchdog_keys(monkeypatch):
    monkeypatch.setattr(shared_state, "get_snapshot", lambda: {"cycle": 3})

    response = await page.handle_state(
        make_mocked_request("GET", "/api/watchdog"), _Dashboard()
    )
    data = json.loads(response.text)

    assert response.status == 200
    assert data["state"] == "disabled"
    assert data["last_check"] == 0.0
    assert data["stall_secs"] == 0
    assert data["restarts"] == 0
    assert data["reason"] == ""
    assert data["history"] == []
    assert set(data["settings"]) == {
        "enabled", "stall_minutes", "check_secs",
        "max_restarts_per_hour", "grace_secs",
    }


@pytest.mark.asyncio
async def test_state_tolerates_a_coroutine_snapshot(monkeypatch):
    async def snapshot():
        return {
            "watchdog_state": "ok",
            "watchdog_last_check": 100.0,
            "watchdog_stall_secs": 5,
            "watchdog_restarts": 2,
            "watchdog_reason": "fresh",
        }

    monkeypatch.setattr(shared_state, "get_snapshot", snapshot)

    response = await page.handle_state(
        make_mocked_request("GET", "/api/watchdog"), _Dashboard()
    )
    data = json.loads(response.text)

    assert response.status == 200
    assert data["state"] == "ok"
    assert data["last_check"] == 100.0
    assert data["stall_secs"] == 5
    assert data["restarts"] == 2
    assert data["reason"] == "fresh"


@pytest.mark.asyncio
async def test_state_survives_a_failing_snapshot(monkeypatch):
    def boom():
        raise RuntimeError("state is down")

    monkeypatch.setattr(shared_state, "get_snapshot", boom)

    response = await page.handle_state(
        make_mocked_request("GET", "/api/watchdog"), _Dashboard()
    )
    data = json.loads(response.text)

    assert response.status == 200
    assert data["state"] == "disabled"


@pytest.mark.asyncio
async def test_state_reads_the_watchdog_history(monkeypatch):
    monkeypatch.setattr(shared_state, "get_snapshot", lambda: {})
    watchdog = _FakeWatchdog([{"ts": 10.0, "reason": "stalled"}])

    response = await page.handle_state(
        make_mocked_request("GET", "/api/watchdog"), _Dashboard(watchdog)
    )
    data = json.loads(response.text)

    assert data["history"] == [
        {"time": 10.0, "reason": "stalled", "action": "restart"}
    ]


@pytest.mark.asyncio
async def test_state_ignores_a_broken_history(monkeypatch):
    class Broken:
        def history(self):
            raise RuntimeError("history is down")

    monkeypatch.setattr(shared_state, "get_snapshot", lambda: {})

    response = await page.handle_state(
        make_mocked_request("GET", "/api/watchdog"), _Dashboard(Broken())
    )

    assert response.status == 200
    assert json.loads(response.text)["history"] == []


@pytest.mark.asyncio
async def test_check_reports_not_loaded():
    response = await page.handle_check(
        make_mocked_request("POST", "/api/watchdog/check"), _Dashboard()
    )

    assert response.status == 503
    data = json.loads(response.text)
    assert data["ok"] is False
    assert "not loaded" in data["error"]


@pytest.mark.asyncio
async def test_check_runs_the_watchdog():
    watchdog = _FakeWatchdog()

    response = await page.handle_check(
        make_mocked_request("POST", "/api/watchdog/check"),
        _Dashboard(watchdog),
    )
    data = json.loads(response.text)

    assert response.status == 200
    assert data == {"ok": True, "action": "ok"}
    assert watchdog.calls == 1


@pytest.mark.asyncio
async def test_check_returns_500_on_exception():
    class Broken:
        async def check_once(self):
            raise RuntimeError("check is down")

    response = await page.handle_check(
        make_mocked_request("POST", "/api/watchdog/check"),
        _Dashboard(Broken()),
    )
    data = json.loads(response.text)

    assert response.status == 500
    assert data["ok"] is False
    assert data["error"]


def test_check_script_branches_on_ok_and_action():
    assert "data.ok" in page._SCRIPT
    assert "'wait'" in page._SCRIPT
    assert "'restart'" in page._SCRIPT
    assert "'warn'" in page._SCRIPT
    assert "'error'" in page._SCRIPT


@pytest.mark.asyncio
async def test_check_falls_back_to_the_bot_watchdog():
    class Bot:
        def __init__(self, watchdog):
            self.watchdog = watchdog

    class BotDashboard:
        def __init__(self, watchdog):
            self.watchdog = None
            self.bot = Bot(watchdog)

        def guard(self, handler):
            return handler

    watchdog = _FakeWatchdog()

    response = await page.handle_check(
        make_mocked_request("POST", "/api/watchdog/check"),
        BotDashboard(watchdog),
    )
    data = json.loads(response.text)

    assert data == {"ok": True, "action": "ok"}
    assert watchdog.calls == 1


def test_page_links_to_settings_and_omits_the_toggle(monkeypatch):
    """Settings live on the config page. The settings display stays."""
    monkeypatch.setattr(page.webui, "_PAGES", {})
    routes = []

    class Router:
        def add_get(self, path, handler):
            routes.append(("GET", path))

        def add_post(self, path, handler):
            routes.append(("POST", path))

    class FakeApp:
        router = Router()

    page.register(FakeApp(), _Dashboard())

    assert 'href="/config?section=Watchdog"' in page._BODY
    assert 'id="wd-enabled"' not in page._BODY
    assert "wd-enabled" not in page._SCRIPT
    assert 'id="wd-settings"' in page._BODY
    assert not hasattr(page, "handle_toggle")
    assert ("GET", "/api/watchdog") in routes
    assert ("POST", "/api/watchdog/check") in routes
    assert ("POST", "/api/watchdog/toggle") not in routes


def test_page_body_has_the_badge():
    assert 'id="wd-badge"' in page._BODY
    assert 'id="wd-check"' in page._BODY
    assert 'id="wd-history"' in page._BODY
    assert 'id="wd-settings"' in page._BODY


def test_page_script_polls_5s_and_uses_text_content():
    assert "5000" in page._SCRIPT
    assert "document.hidden" in page._SCRIPT
    assert "textContent" in page._SCRIPT
    assert "innerHTML" not in page._SCRIPT
