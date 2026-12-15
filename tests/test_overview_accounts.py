"""Overview multi-account routes and page markers in cogs/dashboard.py."""

import json
from unittest import mock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import cogs.dashboard as dash
from core import shared_state


def _owner_cog():
    cog = dash.Dashboard.__new__(dash.Dashboard)
    cog.bot = mock.MagicMock()
    cog.bot.user.id = 1
    cog._overview_cache = None
    cog._overview_cache_at = 0.0
    cog._runner = None
    cog._site = None
    cog._task = None
    cog._admin_until = {}
    cog._unlock_failures = {}
    cog._password_mark = None
    cog._channel = None
    return cog


@pytest.fixture(autouse=True)
def _reset_state():
    shared_state._state = shared_state.BotStatus()
    yield
    shared_state._state = shared_state.BotStatus()


def test_gem_count_shows_required_slots_not_out_of_seven():
    html = dash.HTML_PAGE
    assert "gem-count" in html
    assert " / 7 active" not in html
    assert "required gems" in html


def test_overview_page_has_rail_and_expand_controls():
    html = dash.HTML_PAGE
    for marker in (
        "acct-rail",
        "acct-list",
        "view-all",
        "inv-toggle",
        "gem-toggle",
        "gem-stock",
    ):
        assert marker in html, marker


@pytest.mark.asyncio
async def test_overview_accounts_endpoint_with_one_account(tmp_path, monkeypatch):
    monkeypatch.setattr(dash.account, "load", lambda *a, **k: [])
    cog = _owner_cog()
    app = web.Application()
    app.router.add_get("/api/overview/accounts", cog.handle_overview_accounts)
    app.router.add_get("/api/overview/accounts/{name}", cog.handle_overview_account)
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        resp = await client.get("/api/overview/accounts")
        assert resp.status == 200
        data = await resp.json()
        assert data["accounts"]
        assert data["accounts"][0]["is_self"] is True
        assert data["summary"]["accounts_online"] == 1
        assert "token" not in json.dumps(data).lower()
    finally:
        await client.close()
