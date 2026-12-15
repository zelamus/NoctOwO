"""webui/analytics.py — summary route, clamping, degraded path, page body.

Every handler is called directly with a fake request.  No server and no sleep.
"""

import json

import pytest
from aiohttp.test_utils import make_mocked_request

import webui.analytics as page
from cogs import analytics

SEVEN_KEYS = {
    "totals", "cash", "commands", "captcha", "quests", "gambling", "daily",
}


def _request(path):
    """Build a GET request whose query string is parsed from ``path``."""
    return make_mocked_request("GET", path)


def test_clamp_account_handles_all_and_bad_values():
    assert page.clamp_account("all") is None
    assert page.clamp_account("") is None
    assert page.clamp_account(None) is None
    assert page.clamp_account("Alpha") == "alpha"
    assert page.clamp_account("bad slug!") is None
    assert page.clamp_account("../../etc") is None


def _patch_analytics(monkeypatch, calls):
    """Patch every analytics read with a cheap stub.  Record the window."""
    monkeypatch.setattr(analytics, "schema_version", lambda: 1)
    monkeypatch.setattr(
        analytics, "totals", lambda account=None: {"commands": 7}
    )
    monkeypatch.setattr(
        analytics,
        "cash_series",
        lambda hours, account=None: calls.append(hours) or [],
    )
    monkeypatch.setattr(
        analytics, "command_stats", lambda hours, account=None: []
    )
    monkeypatch.setattr(
        analytics, "command_buckets", lambda hours, account=None: []
    )
    monkeypatch.setattr(
        analytics, "captcha_stats", lambda hours, account=None: []
    )
    monkeypatch.setattr(
        analytics, "quest_stats", lambda hours, account=None: []
    )
    monkeypatch.setattr(
        analytics, "gamble_stats", lambda hours, account=None: []
    )
    monkeypatch.setattr(
        analytics, "daily_totals", lambda days, account=None: []
    )
    monkeypatch.setattr(analytics, "account_stats", lambda hours: [])
    monkeypatch.setattr(analytics, "known_accounts", lambda: ["main"])


@pytest.mark.asyncio
async def test_summary_happy_path_returns_seven_keys(monkeypatch):
    calls = []
    _patch_analytics(monkeypatch, calls)

    response = await page.handle_summary(
        _request("/api/analytics/summary?hours=6"), None
    )
    data = json.loads(response.text)

    assert response.status == 200
    assert set(data) >= SEVEN_KEYS
    assert data["degraded"] is False
    assert data["totals"] == {"commands": 7}
    assert calls == [6]


@pytest.mark.asyncio
async def test_summary_clamps_hours_to_720(monkeypatch):
    calls = []
    _patch_analytics(monkeypatch, calls)

    response = await page.handle_summary(
        _request("/api/analytics/summary?hours=9999"), None
    )

    assert response.status == 200
    assert calls == [720]


@pytest.mark.asyncio
async def test_summary_clamps_hours_to_1(monkeypatch):
    calls = []
    _patch_analytics(monkeypatch, calls)

    await page.handle_summary(_request("/api/analytics/summary?hours=0"), None)

    assert calls == [1]


@pytest.mark.asyncio
async def test_summary_bad_hours_falls_back_to_24(monkeypatch):
    calls = []
    _patch_analytics(monkeypatch, calls)

    await page.handle_summary(
        _request("/api/analytics/summary?hours=abc"), None
    )

    assert calls == [24]


@pytest.mark.asyncio
async def test_summary_degrades_when_totals_raises(monkeypatch):
    def boom(account=None):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(analytics, "schema_version", lambda: 1)
    monkeypatch.setattr(analytics, "totals", boom)

    response = await page.handle_summary(
        _request("/api/analytics/summary?hours=24"), None
    )
    data = json.loads(response.text)

    assert response.status == 200
    assert data["degraded"] is True
    assert "database is locked" in data["error"]


@pytest.mark.asyncio
async def test_summary_degrades_when_schema_check_raises(monkeypatch):
    def boom():
        raise RuntimeError("no schema")

    monkeypatch.setattr(analytics, "schema_version", boom)

    response = await page.handle_summary(_request("/api/analytics/summary"), None)
    data = json.loads(response.text)

    assert response.status == 200
    assert data == {"degraded": True, "error": "no schema"}


@pytest.mark.asyncio
async def test_summary_marks_a_zero_schema_as_degraded(monkeypatch):
    calls = []
    _patch_analytics(monkeypatch, calls)
    monkeypatch.setattr(analytics, "schema_version", lambda: 0)

    response = await page.handle_summary(_request("/api/analytics/summary"), None)
    data = json.loads(response.text)

    assert response.status == 200
    assert data["degraded"] is True
    assert set(data) >= SEVEN_KEYS


@pytest.mark.asyncio
async def test_flush_route_calls_flush(monkeypatch):
    called = []
    monkeypatch.setattr(analytics, "flush", lambda: called.append(True))

    response = await page.handle_flush(
        make_mocked_request("POST", "/api/analytics/flush"), None
    )

    assert response.status == 200
    assert json.loads(response.text) == {"ok": True}
    assert called == [True]


def test_page_body_has_kpi_labels():
    body = page._BODY.lower()
    for label in (
        "total commands",
        "success rate",
        "cash now",
        "captcha solved",
        "quests done",
        "gambling net",
    ):
        assert label in body


def test_page_body_has_the_tables_and_the_canvas():
    assert 'id="an-cash"' in page._BODY
    assert 'id="an-commands"' in page._BODY
    assert 'id="an-captcha"' in page._BODY
    assert 'id="an-quests"' in page._BODY
    assert 'id="an-hours"' in page._BODY


def test_page_script_polls_15s_and_uses_text_content():
    assert "15000" in page._SCRIPT
    assert "document.hidden" in page._SCRIPT
    assert "textContent" in page._SCRIPT
    assert "innerHTML" not in page._SCRIPT


def test_script_has_no_dead_account_select():
    assert "getElementById('an-account')" not in page._SCRIPT
    assert "accountSel" not in page._SCRIPT
    assert "syncAccountSelect" not in page._SCRIPT


def test_script_resets_cash_figures_every_render():
    assert "badge.hidden = true" in page._SCRIPT
    assert "setText('an-cash-low', DASH)" in page._SCRIPT
    assert "setText('an-cash-high', DASH)" in page._SCRIPT
    assert "hasCashNow" in page._SCRIPT


def test_script_formats_bucket_labels_in_local_time():
    assert "toLocaleTimeString" in page._SCRIPT
    assert "toLocaleDateString" in page._SCRIPT
    assert "slice(11, 16)" not in page._SCRIPT
    assert "local time" in page._BODY
    assert "lifetime latest balance" in page._BODY


def test_script_restores_rail_focus_by_account():
    assert "focusedAccount" in page._SCRIPT
    assert "dataset.account" in page._SCRIPT
    assert "requestAnimationFrame" in page._SCRIPT


def test_clamp_hours_handles_a_missing_value():
    assert page.clamp_hours(None) == 24
    assert page.clamp_hours("720") == 720
    assert page.clamp_hours(721) == 720
    assert page.clamp_hours(-5) == 1
