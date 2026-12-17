"""Tests for the Captcha page and its API."""

import json
import sys
import types

import pytest
from aiohttp import web

import webui
import webui.captcha as page
from core import config


class FakeRequest:
    """Minimal aiohttp request for a direct handler call."""

    def __init__(self, payload=None, query=None):
        self.payload = {} if payload is None else payload
        self.query = {} if query is None else query
        self.remote = "127.0.0.1"

    async def json(self):
        return self.payload


class Dashboard:
    """Dashboard stand-in with a guard pass-through."""

    def __init__(self, bot=None, admin=True):
        self.bot = bot
        self._admin = admin

    def guard(self, handler):
        return handler

    def access_open(self, request):
        return self._admin

    def _require_admin(self, request):
        if self._admin:
            return None
        return web.json_response({"error": "not allowed"}, status=403)


@pytest.fixture
def settings(monkeypatch):
    """Patch config.get with an in-memory map."""
    values = {
        "captcha.letterword_enabled": True,
        "captcha.hcaptcha_enabled": True,
        "captcha.hcaptcha_retries": 2,
        "captcha.hcaptcha_min_balance": 30,
        "captcha.passthrough_enabled": True,
        "captcha.alerts_enabled": True,
        "captcha.desktop_alerts": False,
        "captcha.alert_ping_user_id": "12345",
        "captcha.kill_after_secs": 590,
        "captcha.remind_secs": 600,
        "captcha.panel_enabled": True,
        "captcha.model_path": "models/definitely-missing-captcha-model.onnx",
    }

    def fake_get(path, default=None):
        return values.get(path, default)

    monkeypatch.setattr(config, "get", fake_get)
    return values


@pytest.fixture
def fake_main(monkeypatch):
    """Install a fake main module with no captcha methods."""
    module = types.ModuleType("main")
    monkeypatch.setitem(sys.modules, "main", module)
    return module


@pytest.fixture
def analytics_stubs(monkeypatch):
    """Stub the captcha analytics functions."""
    monkeypatch.setattr(
        page.analytics,
        "captcha_totals",
        lambda hours, account=None: {
            "total": 4,
            "solved": 3,
            "by_kind": [{"kind": "letterword", "count": 4, "solved": 3}],
            "by_solver": [{"solver": "manual", "count": 4, "solved": 3}],
        },
    )
    monkeypatch.setattr(
        page.analytics,
        "captcha_account_stats",
        lambda hours: [
            {
                "account": "main",
                "count": 4,
                "solved": 3,
                "avg_confidence": 0.9,
            }
        ],
    )
    monkeypatch.setattr(
        page.analytics,
        "captcha_recent",
        lambda limit=20, account=None, hours=None: [
            {
                "ts": 1700000000000,
                "kind": "letterword",
                "solver": "manual",
                "result": "solved",
                "confidence": 0.9,
                "account": "main",
            }
        ],
    )
    monkeypatch.setattr(
        page.analytics,
        "captcha_hourly",
        lambda hours, account=None: [
            {"hour": 1700000000000, "count": 2, "solved": 1}
        ],
    )
    monkeypatch.setattr(
        page.analytics,
        "captcha_stats",
        lambda hours, account=None: [
            {
                "kind": "letterword",
                "solver": "manual",
                "count": 4,
                "solved": 3,
                "avg_confidence": 0.9,
            }
        ],
    )


@pytest.fixture
def secret_stubs(monkeypatch):
    """Stub secrets.status with the dict form."""

    def fake_status():
        return {"YESCAPTCHA_API_KEY": "set", "CAPTCHA_WEBHOOK_URL": "unset"}

    monkeypatch.setattr(page.secrets, "status", fake_status)


@pytest.fixture
def live_state(monkeypatch):
    """Stub the sync shared state with one pending captcha."""
    state = types.SimpleNamespace(
        account_name="main",
        captcha_detected=True,
        captcha_kind="letterword",
        captcha_image_url="https://example.invalid/cap.png",
        captcha_letter_count=5,
        captcha_answers_tried=1,
        captcha_wrong_answers=1,
        captcha_detected_at=1700000000.0,
        captcha_last_reminder_at=None,
        captcha_balance=120,
        captcha_solves_left=4,
        captcha_balance_checked_at=1700000100.0,
        captcha_solver_used="manual",
        captcha_hcaptcha_sitekey="sitekey-1",
        captcha_panel_enabled=True,
        captcha_resume_at=1700003600.0,
    )
    monkeypatch.setattr(
        page.shared_state, "get_state_sync", lambda: state
    )
    return state


def _body(resp):
    return json.loads(resp.body.decode())


def test_register_adds_captcha_page_and_guarded_routes(monkeypatch):
    monkeypatch.setattr(webui, "_PAGES", {})
    routes = []

    class Router:
        def add_get(self, path, handler):
            routes.append(("GET", path))

        def add_post(self, path, handler):
            routes.append(("POST", path))

    class FakeApp:
        router = Router()

    page.register(FakeApp(), Dashboard(bot=types.SimpleNamespace()))

    registered = webui.pages(admin_open=True)
    assert [item.slug for item in registered] == ["captcha"]
    assert registered[0].title == "Captcha"
    assert registered[0].nav == "Captcha"
    assert registered[0].group == "top"
    assert registered[0].order == 21
    assert registered[0].admin is True
    assert registered[0].needs_bot is True
    assert ("GET", "/api/captcha/state") in routes
    assert ("POST", "/api/captcha/hcaptcha-token") in routes
    assert ("POST", "/api/captcha/balance-refresh") in routes


def test_page_markup_and_script_contracts():
    for marker in (
        'id="cap-img"',
        'id="cap-answer"',
        'id="hcaptcha-widget"',
        'id="cap-token"',
        'id="cap-resume"',
        'id="cap-balance-refresh"',
        'data-hours="24"',
        'data-hours="168"',
        'data-hours="720"',
        'href="/p/accounts"',
        'id="cap-hourly-chart"',
        'id="cap-kind-chart"',
        'id="cap-account-chart"',
        'id="cap-solver-status"',
        'id="cap-account-legend"',
        'href="/config?section=Captcha"',
    ):
        assert marker in page._BODY
    for marker in (
        "/api/captcha/state?hours=",
        "/api/captcha/answer",
        "/api/captcha/hcaptcha-token",
        "/api/captcha/resume",
        "/api/captcha/balance-refresh",
        "chart.donut",
        "chart.bars",
        "hcaptchaOnLoad",
        "https://js.hcaptcha.com/1/api.js?render=explicit",
        'hcaptcha.render("hcaptcha-widget-box"',
        "callback:submitToken",
        "confirmDialog",
        "Resume only if OwO has verified you",
        "visibilitychange",
        "setInterval(refresh, 5000)",
    ):
        assert marker in page._SCRIPT
    assert "innerHTML" not in page._SCRIPT


@pytest.mark.asyncio
async def test_state_shape_with_stubs(
    settings, analytics_stubs, secret_stubs, live_state, fake_main
):
    resp = await page.handle_state(
        FakeRequest(query={"hours": "168"}),
        Dashboard(bot=types.SimpleNamespace(), admin=True),
    )
    data = _body(resp)

    assert resp.status == 200
    assert data["ok"] is True
    assert data["account_name"] == "main"
    assert data["pending"] == {
        "detected": True,
        "kind": "letterword",
        "letter_count": 5,
        "answers_tried": 1,
        "wrong_answers": 1,
        "detected_at": 1700000000.0,
        "last_reminder_at": None,
        "solver_used": "manual",
        "image_url": "https://example.invalid/cap.png",
        "hcaptcha_sitekey": "sitekey-1",
        "panel_enabled": True,
        "panel_expires_at": 1700003600.0,
    }
    assert data["balance"] == {
        "points": 120,
        "solves_left": 4,
        "checked_at": 1700000100.0,
        "key_set": True,
    }
    assert data["solvers"]["letterword_enabled"] is True
    assert data["solvers"]["hcaptcha_enabled"] is True
    assert data["solvers"]["hcaptcha_retries"] == 2
    assert data["solvers"]["hcaptcha_min_balance"] == 30
    assert data["solvers"]["passthrough_enabled"] is True
    assert data["solvers"]["model_path"] == (
        "models/definitely-missing-captcha-model.onnx"
    )
    assert data["solvers"]["model_present"] is False
    assert data["alerts"] == {
        "enabled": True,
        "webhook_set": False,
        "ping_user_id": "12345",
        "desktop_alerts": False,
        "remind_secs": 600,
        "kill_after_secs": 590,
    }
    assert data["totals"]["total"] == 4
    assert data["totals"]["solved"] == 3
    assert data["totals"]["by_kind"][0]["kind"] == "letterword"
    assert data["totals"]["by_solver"][0]["solver"] == "manual"
    assert data["by_account"][0]["account"] == "main"
    assert data["recent"][0]["result"] == "solved"
    assert data["hourly"][0]["count"] == 2
    assert data["settings"]["letterword_enabled"] is True
    assert data["settings"]["hcaptcha_enabled"] is True
    assert data["settings"]["alert_ping_user_id"] == "12345"
    assert data["settings"]["model_path"] == (
        "models/definitely-missing-captcha-model.onnx"
    )


@pytest.mark.asyncio
async def test_state_omits_image_for_non_admin(
    settings, analytics_stubs, secret_stubs, live_state, fake_main
):
    resp = await page.handle_state(
        FakeRequest(query={"hours": "168"}),
        Dashboard(bot=types.SimpleNamespace(), admin=False),
    )
    data = _body(resp)

    assert resp.status == 200
    assert data["pending"]["image_url"] == ""
    assert data["pending"]["kind"] == "letterword"
    assert data["pending"]["hcaptcha_sitekey"] == "sitekey-1"


@pytest.mark.asyncio
async def test_model_present_false_for_missing_file(
    settings, analytics_stubs, secret_stubs, live_state, fake_main
):
    settings["captcha.model_path"] = "models/no-such-model-file-xyz.onnx"

    resp = await page.handle_state(
        FakeRequest(), Dashboard(bot=types.SimpleNamespace(), admin=True)
    )
    data = _body(resp)

    assert data["solvers"]["model_present"] is False


@pytest.mark.asyncio
async def test_state_tolerates_analytics_failure(
    settings, secret_stubs, live_state, fake_main, monkeypatch
):
    def raising_totals(hours, account=None):
        raise RuntimeError("database is down")

    monkeypatch.setattr(page.analytics, "captcha_totals", raising_totals)
    monkeypatch.setattr(
        page.analytics, "captcha_account_stats", lambda hours: []
    )
    monkeypatch.setattr(
        page.analytics, "captcha_recent", lambda limit=20, account=None, hours=None: []
    )
    monkeypatch.setattr(
        page.analytics, "captcha_hourly", lambda hours, account=None: []
    )
    monkeypatch.setattr(
        page.analytics, "captcha_stats", lambda hours, account=None: []
    )

    resp = await page.handle_state(
        FakeRequest(), Dashboard(bot=types.SimpleNamespace(), admin=True)
    )
    data = _body(resp)

    assert resp.status == 200
    assert data["ok"] is True
    assert data["totals"] == {
        "total": 0,
        "solved": 0,
        "by_kind": [],
        "by_solver": [],
    }


@pytest.mark.asyncio
async def test_hcaptcha_token_empty_returns_400(settings, fake_main):
    async def fake_submit(token):
        return {"ok": True}

    bot = types.SimpleNamespace(submit_captcha_hcaptcha_token=fake_submit)
    resp = await page.handle_hcaptcha_token(
        FakeRequest(payload={"token": "  "}), Dashboard(bot=bot)
    )

    assert resp.status == 400
    assert _body(resp)["error"]


@pytest.mark.asyncio
async def test_hcaptcha_token_missing_method_returns_503(
    settings, fake_main
):
    bot = types.SimpleNamespace()
    resp = await page.handle_hcaptcha_token(
        FakeRequest(payload={"token": "token-1"}), Dashboard(bot=bot)
    )

    assert resp.status == 503
    assert _body(resp)["error"]


@pytest.mark.asyncio
async def test_hcaptcha_token_calls_bot(settings, fake_main):
    seen = {}

    async def fake_submit(token):
        seen["token"] = token
        return {"ok": True, "detail": "done"}

    bot = types.SimpleNamespace(submit_captcha_hcaptcha_token=fake_submit)
    resp = await page.handle_hcaptcha_token(
        FakeRequest(payload={"token": "token-1"}), Dashboard(bot=bot)
    )
    data = _body(resp)

    assert resp.status == 200
    assert seen["token"] == "token-1"
    assert data["ok"] is True
    assert data["detail"] == "done"


@pytest.mark.asyncio
async def test_hcaptcha_token_non_admin_is_denied(settings, fake_main):
    async def fake_submit(token):
        return {"ok": True}

    bot = types.SimpleNamespace(submit_captcha_hcaptcha_token=fake_submit)
    resp = await page.handle_hcaptcha_token(
        FakeRequest(payload={"token": "token-1"}),
        Dashboard(bot=bot, admin=False),
    )

    assert resp.status == 403


@pytest.mark.asyncio
async def test_balance_refresh_missing_method_returns_503(
    settings, fake_main
):
    bot = types.SimpleNamespace()
    resp = await page.handle_balance_refresh(
        FakeRequest(payload={}), Dashboard(bot=bot)
    )

    assert resp.status == 503
    assert _body(resp)["error"]


@pytest.mark.asyncio
async def test_balance_refresh_calls_bot(settings, fake_main):
    async def fake_refresh():
        return {"ok": True, "points": 90}

    bot = types.SimpleNamespace(refresh_captcha_balance=fake_refresh)
    resp = await page.handle_balance_refresh(
        FakeRequest(payload={}), Dashboard(bot=bot)
    )
    data = _body(resp)

    assert resp.status == 200
    assert data["points"] == 90


def test_pending_card_and_topgg_block_markup():
    assert 'id="captcha-pending-card"' in page._BODY
    assert 'id="topgg-pending"' in page._BODY


@pytest.mark.asyncio
async def test_state_carries_topgg_captcha_pending_fields(
    settings, analytics_stubs, secret_stubs, live_state, fake_main
):
    live_state.captcha_detected = False
    live_state.topgg_captcha_pending = True
    live_state.topgg_captcha_provider = "hcaptcha"
    live_state.topgg_captcha_detected_at = 111.0
    live_state.topgg_captcha_sitekey = "key-1"

    resp = await page.handle_state(
        FakeRequest(), Dashboard(bot=types.SimpleNamespace(), admin=True)
    )
    data = _body(resp)

    assert resp.status == 200
    assert data["topgg_captcha_pending"] is True
    assert data["topgg_captcha_provider"] == "hcaptcha"
    assert data["topgg_captcha_detected_at"] == 111.0
    assert data["topgg_captcha_sitekey"] == "key-1"
    assert data["pending_any"] is True


def test_captcha_nav_link_hidden_at_rest_and_shown_when_pending(monkeypatch):
    from core import shared_state

    monkeypatch.setattr(webui, "_PAGES", {})
    webui.register(
        webui.Page(
            slug="captcha",
            title="Captcha",
            nav="Captcha",
            order=21,
            admin=True,
            group="top",
        )
    )
    pending_state = types.SimpleNamespace(
        captcha_detected=False, topgg_captcha_pending=False
    )
    monkeypatch.setattr(
        shared_state, "get_state_sync", lambda: pending_state
    )

    at_rest = webui.nav_html("captcha", admin_open=True)
    assert 'data-captcha-nav="1"' in at_rest
    assert 'data-captcha-nav="1" style="display:none"' in at_rest

    pending_state.topgg_captcha_pending = True
    shown = webui.nav_html("captcha", admin_open=True)
    assert 'data-captcha-nav="1"' in shown
    assert 'data-captcha-nav="1" style="display:none"' not in shown
    assert 'data-captcha-nav="1">' in shown
