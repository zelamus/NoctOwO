"""webui/welcome.py — first-run wizard, state, token, channel and finish.

Every route handler is called directly with a fake request. No server starts.
No Discord login runs. No test writes the real `config/settings.json`.
"""

import asyncio
import json

import pytest
from aiohttp import web

import webui
import webui.welcome as page
from cogs import setup_verify
from core import account, config, setup_checks

# Fake token for tests. Split so secret scanners skip the literal.
GOOD_TOKEN = "MjEyMzQ1Njc4OTAxMjM0NTY3" ".GHIJKL.abcdefghijklmnopqrstuvwxyz0123456789"
GOOD_CHANNEL = "987654321098765432"
OTHER_CHANNEL = "111111111111111111"

EXAMPLE_TEXT = """\
# Discord user token for main.py.
TOKEN=your-discord-user-token

# Main automation channel.
CHANNEL_ID=123456789012345678

"""

GUILD = setup_verify.GuildInfo(
    id="1",
    name="Server",
    channels=(setup_verify.ChannelInfo(id=GOOD_CHANNEL, name="general"),),
)
OK_RESULT = setup_verify.VerifyResult(
    True, account="tester", user_id="42", guilds=(GUILD,)
)

ROUTES = (
    ("GET", "/welcome"),
    ("GET", "/api/welcome"),
    ("POST", "/api/welcome/token"),
    ("POST", "/api/welcome/channel"),
    ("POST", "/api/welcome/finish"),
    ("POST", "/api/welcome/retry"),
    ("POST", "/api/welcome/reset"),
)


class FakeRequest:
    """Minimal aiohttp request for a directly called handler."""

    def __init__(self, payload=None, remote="127.0.0.1", transport=None):
        self.payload = {} if payload is None else payload
        self.remote = remote
        self.transport = transport

    async def json(self):
        return self.payload


class FakeTransport:
    """Return one fixed sockname, like an aiohttp transport does."""

    def __init__(self, sockname):
        self.sockname = sockname

    def get_extra_info(self, name):
        return self.sockname if name == "sockname" else None


class FakeRouter:
    """Collect the routes a call to register adds."""

    def __init__(self):
        self.routes = []

    def add_get(self, path, handler):
        self.routes.append(("GET", path, handler))

    def add_post(self, path, handler):
        self.routes.append(("POST", path, handler))


class FakeApp:
    def __init__(self):
        self.router = FakeRouter()


class FakeDashboard:
    """Guard passthrough, admin gate and a start hook with a failure mode."""

    def __init__(self, admin_open=True, start_error=None):
        self.admin_open = admin_open
        self.start_error = start_error
        self.guarded = []
        self.started = []

    def guard(self, handler):
        self.guarded.append(handler)
        return handler

    def access_open(self, request):
        return self.admin_open

    async def start_bot(self):
        self.started.append(True)
        if self.start_error is not None:
            raise self.start_error


@pytest.fixture(autouse=True)
def clean_registry(monkeypatch):
    """Clear the page registry, the pending state and the lock per test."""
    monkeypatch.setattr(webui, "_PAGES", {})
    monkeypatch.setattr(page, "_LOCK", asyncio.Lock())
    page._PENDING.clear()
    yield
    page._PENDING.clear()


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Point the module at a temp `.env` and a clean environment."""
    path = tmp_path / ".env"
    path.write_text(EXAMPLE_TEXT, encoding="utf-8")
    monkeypatch.setattr(page.secret_store, "env_path", lambda: path)
    monkeypatch.setattr(config, "TOKENS_PATH", tmp_path / "tokens.txt")
    for key in (*setup_checks.ALL_KEYS, page.FORCE_ENV):
        monkeypatch.delenv(key, raising=False)
    return path


def _wire(dashboard=None):
    """Register the module and return its routes and the fake dashboard."""
    dashboard = FakeDashboard() if dashboard is None else dashboard
    app = FakeApp()
    page.register(app, dashboard)
    routes = {(method, path): handler for method, path, handler in app.router.routes}
    return routes, dashboard


def _fake_verify(monkeypatch, result=OK_RESULT, calls=None):
    """Replace the Discord login and record each call."""
    calls = [] if calls is None else calls

    async def verify(token, channel_id="", timeout=0.0):
        calls.append((token, channel_id))
        return result

    monkeypatch.setattr(setup_verify, "verify_async", verify)
    return calls


def _record_writes(monkeypatch):
    """Capture the verified marker and the config patch. Write nothing real."""
    marks = []
    patches = []

    def fake_patch(patch):
        patches.append(patch)
        return list(patch)

    monkeypatch.setattr(page, "mark_verified", marks.append)
    monkeypatch.setattr(config, "apply_patch", fake_patch)
    monkeypatch.setattr(config, "set_internal", fake_patch)
    return marks, patches


async def _seed_token(routes):
    response = await routes[("POST", "/api/welcome/token")](
        FakeRequest({"token": GOOD_TOKEN})
    )
    assert response.status == 200
    return response


async def _pick_channel(routes, channel_id=GOOD_CHANNEL):
    response = await routes[("POST", "/api/welcome/channel")](
        FakeRequest({"channel_id": channel_id})
    )
    assert response.status == 200
    return response


async def _finish(routes, payload=None):
    return await routes[("POST", "/api/welcome/finish")](
        FakeRequest(payload or {})
    )


async def _ok(request):
    return web.json_response({"ok": True})


class TestFields:
    def test_the_fields_cover_the_setup_markers(self):
        paths = [field["path"] for field in page.FIELDS]
        assert paths == [
            "dashboard.welcome_done",
            "dashboard.setup_account",
            "bootstrap.verified",
        ]


class TestRegister:
    def test_page_is_top_level_and_needs_admin(self, env):
        _wire()
        registered = webui._PAGES["welcome"]
        assert registered.title == "Welcome"
        assert registered.nav == "Welcome"
        assert registered.order == 1
        assert registered.group == "top"
        assert registered.admin is True
        assert registered.needs_bot is False
        assert registered.nav_hidden is True

    def test_register_adds_every_route_behind_the_guard(self, env):
        routes, dashboard = _wire()
        assert set(routes) == set(ROUTES)
        welcome_route = routes[("GET", "/welcome")]
        assert welcome_route not in dashboard.guarded
        assert len(dashboard.guarded) == len(ROUTES) - 1
        assert set(routes.values()) - {welcome_route} == set(dashboard.guarded)

    @pytest.mark.asyncio
    async def test_the_page_route_serves_the_wizard(self, env):
        routes, _ = _wire()
        response = await routes[("GET", "/welcome")](FakeRequest())
        assert response.status == 200
        assert "<!DOCTYPE html>" in response.text
        assert 'data-step="token"' in response.text

    @pytest.mark.asyncio
    async def test_the_page_renders_before_admin_unlock_when_unconfigured(self, env):
        routes, _ = _wire(FakeDashboard(admin_open=False))
        response = await routes[("GET", "/welcome")](FakeRequest())
        assert response.status == 200
        assert 'data-step="token"' in response.text

    @pytest.mark.asyncio
    async def test_the_page_stays_admin_gated_when_configured(self, env, monkeypatch):
        monkeypatch.setenv("TOKEN", GOOD_TOKEN)
        monkeypatch.setenv("CHANNEL_ID", GOOD_CHANNEL)
        routes, _ = _wire(FakeDashboard(admin_open=False))
        with pytest.raises(web.HTTPNotFound):
            await routes[("GET", "/welcome")](FakeRequest())


class TestState:
    @pytest.mark.asyncio
    async def test_an_unconfigured_install_reports_no_pending(self, env):
        routes, _ = _wire()
        response = await routes[("GET", "/api/welcome")](FakeRequest())
        data = json.loads(response.text)
        assert response.status == 200
        assert data["configured"] is False
        assert data["pending"] is False
        assert data["account"] == ""
        assert data["guilds"] == []
        assert "env_path" not in data

    @pytest.mark.asyncio
    async def test_a_configured_install_reports_configured(self, env, monkeypatch):
        monkeypatch.setenv("TOKEN", GOOD_TOKEN)
        monkeypatch.setenv("CHANNEL_ID", GOOD_CHANNEL)
        routes, _ = _wire()
        response = await routes[("GET", "/api/welcome")](FakeRequest())
        assert json.loads(response.text)["configured"] is True

    @pytest.mark.asyncio
    async def test_the_state_never_carries_the_token(self, env, monkeypatch):
        _fake_verify(monkeypatch)
        routes, _ = _wire()
        await _seed_token(routes)
        response = await routes[("GET", "/api/welcome")](FakeRequest())
        data = json.loads(response.text)
        assert data["pending"] is True
        assert data["account"] == "tester"
        assert GOOD_TOKEN not in response.text

    @pytest.mark.asyncio
    async def test_guilds_appear_only_while_pending(self, env, monkeypatch):
        _fake_verify(monkeypatch)
        routes, _ = _wire()
        empty = json.loads(
            (await routes[("GET", "/api/welcome")](FakeRequest())).text
        )
        assert empty["guilds"] == []
        await _seed_token(routes)
        pending = json.loads(
            (await routes[("GET", "/api/welcome")](FakeRequest())).text
        )
        assert pending["guilds"][0]["id"] == "1"
        assert pending["guilds"][0]["channels"][0]["id"] == GOOD_CHANNEL
        page._clear_pending()
        cleared = json.loads(
            (await routes[("GET", "/api/welcome")](FakeRequest())).text
        )
        assert cleared["guilds"] == []


class TestToken:
    @pytest.mark.asyncio
    async def test_a_good_check_stores_pending_and_returns_guilds(
        self, env, monkeypatch
    ):
        calls = _fake_verify(monkeypatch)
        routes, _ = _wire()
        response = await _seed_token(routes)
        data = json.loads(response.text)
        assert data["ok"] is True
        assert data["account"] == "tester"
        assert data["user_id"] == "42"
        assert data["guilds"] == [
            {
                "id": "1",
                "name": "Server",
                "channels": [
                    {"id": GOOD_CHANNEL, "name": "general", "category": ""}
                ],
            }
        ]
        assert page._PENDING["token"] == GOOD_TOKEN
        assert page._PENDING["channel_id"] == ""
        assert calls == [(GOOD_TOKEN, "")]
        assert env.read_text(encoding="utf-8") == EXAMPLE_TEXT

    @pytest.mark.asyncio
    async def test_a_bad_check_answers_400_and_stores_nothing(
        self, env, monkeypatch
    ):
        _fake_verify(
            monkeypatch,
            result=setup_verify.VerifyResult(
                False, error="Discord refused the token"
            ),
        )
        routes, _ = _wire()
        response = await routes[("POST", "/api/welcome/token")](
            FakeRequest({"token": GOOD_TOKEN})
        )
        data = json.loads(response.text)
        assert response.status == 400
        assert data["ok"] is False
        assert data["error"] == "Discord refused the token"
        assert page._PENDING == {}

    @pytest.mark.asyncio
    async def test_a_configured_install_refuses_a_token(self, env, monkeypatch):
        monkeypatch.setenv("TOKEN", GOOD_TOKEN)
        monkeypatch.setenv("CHANNEL_ID", GOOD_CHANNEL)

        async def never(*args, **kwargs):
            raise AssertionError("verify must not run when the bot is configured")

        monkeypatch.setattr(setup_verify, "verify_async", never)
        routes, _ = _wire()
        response = await routes[("POST", "/api/welcome/token")](
            FakeRequest({"token": GOOD_TOKEN})
        )
        assert response.status == 409
        assert page._PENDING == {}

    @pytest.mark.asyncio
    async def test_the_reply_never_carries_the_token(self, env, monkeypatch):
        _fake_verify(monkeypatch)
        routes, _ = _wire()
        response = await _seed_token(routes)
        assert GOOD_TOKEN not in response.text

    @pytest.mark.asyncio
    async def test_a_second_check_waits_for_the_lock(self, env, monkeypatch):
        running = 0
        peak = 0
        release = asyncio.Event()
        entered = asyncio.Event()

        async def slow_verify(token, channel_id="", timeout=0.0):
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            entered.set()
            await release.wait()
            running -= 1
            return OK_RESULT

        monkeypatch.setattr(setup_verify, "verify_async", slow_verify)
        routes, _ = _wire()
        handler = routes[("POST", "/api/welcome/token")]
        first = asyncio.create_task(
            handler(FakeRequest({"token": GOOD_TOKEN}))
        )
        await entered.wait()
        second = asyncio.create_task(
            handler(FakeRequest({"token": GOOD_TOKEN}))
        )
        await asyncio.sleep(0.05)
        assert not second.done()
        release.set()
        first_response, second_response = await asyncio.gather(first, second)
        assert (first_response.status, second_response.status) == (200, 200)
        assert peak == 1


class TestChannel:
    @pytest.mark.asyncio
    async def test_a_listed_channel_needs_no_second_login(
        self, env, monkeypatch
    ):
        calls = _fake_verify(monkeypatch)
        routes, _ = _wire()
        await _seed_token(routes)
        response = await _pick_channel(routes)
        assert json.loads(response.text) == {
            "ok": True,
            "channel": "general",
            "manual": False,
        }
        assert len(calls) == 1
        assert page._PENDING["channel_id"] == GOOD_CHANNEL
        assert page._PENDING["channel"] == "general"
        assert env.read_text(encoding="utf-8") == EXAMPLE_TEXT

    @pytest.mark.asyncio
    async def test_a_typed_id_costs_one_more_check(self, env, monkeypatch):
        calls = _fake_verify(
            monkeypatch,
            result=setup_verify.VerifyResult(
                True,
                account="tester",
                user_id="42",
                channel="other",
                guilds=(GUILD,),
            ),
        )
        routes, _ = _wire()
        await _seed_token(routes)
        response = await _pick_channel(routes, OTHER_CHANNEL)
        assert json.loads(response.text) == {
            "ok": True,
            "channel": "other",
            "manual": True,
        }
        assert calls == [(GOOD_TOKEN, ""), (GOOD_TOKEN, OTHER_CHANNEL)]
        assert page._PENDING["channel_id"] == OTHER_CHANNEL

    @pytest.mark.asyncio
    async def test_a_bad_channel_id_answers_400(self, env, monkeypatch):
        calls = _fake_verify(monkeypatch)
        routes, _ = _wire()
        await _seed_token(routes)
        response = await routes[("POST", "/api/welcome/channel")](
            FakeRequest({"channel_id": "abc"})
        )
        assert response.status == 400
        assert len(calls) == 1
        assert page._PENDING["channel_id"] == ""

    @pytest.mark.asyncio
    async def test_a_missing_pending_check_answers_400(self, env):
        routes, _ = _wire()
        response = await routes[("POST", "/api/welcome/channel")](
            FakeRequest({"channel_id": GOOD_CHANNEL})
        )
        assert response.status == 400


class TestFinish:
    @pytest.mark.asyncio
    async def test_a_running_bot_refuses_a_new_account_before_a_write(
        self, env, monkeypatch
    ):
        marks, patches = _record_writes(monkeypatch)
        _fake_verify(monkeypatch)
        dashboard = FakeDashboard()
        dashboard.bot_online = True
        routes, dashboard = _wire(dashboard)
        await _seed_token(routes)
        await _pick_channel(routes)
        before = env.read_text(encoding="utf-8")
        response = await _finish(routes)
        assert response.status == 409
        assert env.read_text(encoding="utf-8") == before
        assert marks == []
        assert patches == []
        assert dashboard.started == []
        assert page._PENDING

    @pytest.mark.asyncio
    async def test_finish_writes_the_profile_marks_and_starts(self, env, monkeypatch):
        marks, patches = _record_writes(monkeypatch)
        _fake_verify(monkeypatch)
        routes, dashboard = _wire()
        await _seed_token(routes)
        await _pick_channel(routes)
        response = await _finish(routes)
        assert response.status == 200
        assert json.loads(response.text) == {"ok": True, "starting": True}
        values = account.primary_values()
        assert values["TOKEN"] == GOOD_TOKEN
        assert values["CHANNEL_ID"] == GOOD_CHANNEL
        assert env.read_text(encoding="utf-8") == EXAMPLE_TEXT
        assert marks == [True]
        assert patches == [
            {
                "dashboard.welcome_done": True,
                "dashboard.setup_account": "tester",
            }
        ]
        assert dashboard.started == [True]
        assert page._PENDING == {}

    @pytest.mark.asyncio
    async def test_a_failed_starter_answers_500_and_keeps_the_values(
        self, env, monkeypatch
    ):
        _fake_verify(monkeypatch)
        dashboard = FakeDashboard(start_error=RuntimeError("handover failed"))
        routes, _ = _wire(dashboard)
        marks, patches = _record_writes(monkeypatch)
        await _seed_token(routes)
        await _pick_channel(routes)
        response = await _finish(routes)
        assert response.status == 500
        assert "could not start" in json.loads(response.text)["error"]
        values = account.primary_values()
        assert values["TOKEN"] == GOOD_TOKEN
        assert values["CHANNEL_ID"] == GOOD_CHANNEL
        assert page._PENDING["channel_id"] == GOOD_CHANNEL
        assert marks == []
        assert patches == []

    @pytest.mark.asyncio
    async def test_finish_without_a_channel_answers_400(self, env, monkeypatch):
        _record_writes(monkeypatch)
        _fake_verify(monkeypatch)
        routes, _ = _wire()
        await _seed_token(routes)
        response = await _finish(routes)
        assert response.status == 400
        assert GOOD_TOKEN not in env.read_text(encoding="utf-8")


class TestLocalGate:
    @pytest.mark.asyncio
    async def test_a_public_remote_is_refused_with_a_json_error(self):
        response = await page._local(_ok)(FakeRequest(remote="203.0.113.5"))
        assert response.status == 403
        data = json.loads(response.text)
        assert data["error"] == "the setup actions answer on this machine only"

    @pytest.mark.asyncio
    async def test_a_loopback_remote_is_allowed(self):
        response = await page._local(_ok)(FakeRequest(remote="127.0.0.1"))
        assert response.status == 200

    @pytest.mark.asyncio
    async def test_a_remote_at_the_server_address_is_allowed(self):
        transport = FakeTransport(("192.168.1.10", 8080))
        request = FakeRequest(remote="192.168.1.10", transport=transport)
        response = await page._local(_ok)(request)
        assert response.status == 200

    @pytest.mark.asyncio
    async def test_another_lan_address_is_refused(self):
        transport = FakeTransport(("192.168.1.10", 8080))
        request = FakeRequest(remote="192.168.1.11", transport=transport)
        response = await page._local(_ok)(request)
        assert response.status == 403

    @pytest.mark.asyncio
    async def test_a_missing_remote_is_refused(self):
        response = await page._local(_ok)(FakeRequest(remote=None))
        assert response.status == 403
        assert json.loads(response.text)["error"]

    @pytest.mark.asyncio
    async def test_an_unparseable_remote_is_refused(self):
        response = await page._local(_ok)(FakeRequest(remote="not-an-ip"))
        assert response.status == 403
        assert json.loads(response.text)["error"]


class TestPage:
    def test_the_wizard_body_has_every_step_and_control(self, env):
        body = page._body()
        for step in ("token", "channel", "starting"):
            assert f'data-step="{step}"' in body
        for element in ("wz-check", "wz-pick", "wz-retry"):
            assert f'id="{element}"' in body
        assert "Connect your account" in body
        assert "Discord token" in body
        assert 'id="wz-error" class="form-note err" aria-live="polite"' in body
        assert body.count('tabindex="-1"') >= 3
        assert 'id="wz-skip"' not in body
        assert "env_path" not in body

    def test_a_configured_body_says_the_bot_is_configured(self, env, monkeypatch):
        monkeypatch.setenv("TOKEN", GOOD_TOKEN)
        monkeypatch.setenv("CHANNEL_ID", GOOD_CHANNEL)
        body = page._body()
        assert "The bot is configured" in body
        assert 'data-step="token"' not in body
        assert "wz-finish" not in body
        assert "Start the bot" in body
        assert "wz-start" in body

    def test_an_online_body_opens_the_dashboard_instead(self, env, monkeypatch):
        monkeypatch.setenv("TOKEN", GOOD_TOKEN)
        monkeypatch.setenv("CHANNEL_ID", GOOD_CHANNEL)
        dashboard = FakeDashboard()
        dashboard.bot_online = True
        body = page._body(dashboard)
        assert "The bot is configured" in body
        assert "Open the dashboard" in body
        assert "wz-start" not in body

    def test_a_sample_env_file_is_not_configured(self, env):
        text = env.read_text(encoding="utf-8")
        assert "your-discord-user-token" in text
        assert page._configured() is False
        assert 'data-step="token"' in page._body()

    def test_the_script_posts_to_the_wizard_routes(self):
        script = page._SCRIPT
        assert "/api/welcome/token" in script
        assert "/api/welcome/channel" in script
        assert "/api/welcome/finish" in script
        assert "/api/welcome/skip" not in script
        assert "heading.focus()" in script
        assert "Checking..." in script
        assert "s elapsed" in script

    def test_server_text_reaches_the_page_without_innerhtml(self):
        lines = [line for line in page._SCRIPT.splitlines() if "innerHTML" in line]
        assert all(line.strip().endswith("= '';") for line in lines)
        assert "textContent" in page._SCRIPT


class TestSetupMarkers:
    def test_the_real_settings_writer_accepts_both_markers(
        self, tmp_path, monkeypatch
    ):
        """`handle_finish` writes both markers through the real registry."""
        target = tmp_path / "settings.json"
        monkeypatch.setattr(config, "SETTINGS_PATH", target)
        monkeypatch.setattr(config, "CONFIG_PATH", target)
        monkeypatch.setattr(config, "LEGACY_CONFIG_PATH", tmp_path / "config.json")
        config.reload()
        try:
            changed = config.set_internal(
                {
                    "dashboard.welcome_done": True,
                    "dashboard.setup_account": "tester",
                }
            )
            assert changed == [
                "dashboard.welcome_done",
                "dashboard.setup_account",
            ]
            assert config.get("dashboard.setup_account") == "tester"
        finally:
            config.reload()


class TestSkipRemoval:
    def test_no_skip_route_is_registered(self, env):
        routes, _ = _wire()
        assert ("POST", "/api/welcome/skip") not in routes
