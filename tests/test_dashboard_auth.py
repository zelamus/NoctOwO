"""Password gate tests: hashing, sessions, lockout, middleware, cookie flags."""

import socket
from types import SimpleNamespace
from unittest import mock

import aiohttp
import pytest

from core import config
from tests.conftest import wait_listening
from webui import auth


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


@pytest.fixture(autouse=True)
def clean_auth_state():
    auth._sessions.clear()
    auth._failures.clear()
    auth._locked.clear()
    auth._hash_cache = None
    yield
    auth._sessions.clear()
    auth._failures.clear()
    auth._locked.clear()
    auth._hash_cache = None


def _patch_config(monkeypatch, **overrides):
    real = config.get

    def fake(path, default=None):
        if path in overrides:
            return overrides[path]
        return real(path, default)

    monkeypatch.setattr(config, "get", fake)


async def _start(monkeypatch, password, bypass=True):
    import cogs.dashboard as dash
    from cogs.dashboard import Dashboard

    if password is None:
        monkeypatch.delenv("DASHBOARD_PASSWORD", raising=False)
    else:
        monkeypatch.setenv("DASHBOARD_PASSWORD", password)
    _patch_config(monkeypatch, **{"dashboard.auth_local_bypass": bypass})
    monkeypatch.setattr(dash, "DASHBOARD_PORT", _free_port())

    bot = mock.MagicMock()
    bot.user.id = 1
    bot.add_cog = mock.AsyncMock()
    bot.get_channel = mock.MagicMock(return_value=None)
    cog = Dashboard(bot)
    await cog.cog_load()
    await wait_listening(dash.DASHBOARD_PORT)
    return cog, f"http://127.0.0.1:{dash.DASHBOARD_PORT}"


class TestPasswordHash:
    def test_round_trip(self):
        stored = auth.hash_password("correct horse")
        assert stored.startswith("scrypt$")
        assert auth.verify_password("correct horse", stored)
        assert not auth.verify_password("wrong", stored)

    def test_bad_stored_value_is_rejected(self):
        assert not auth.verify_password("x", "not-a-hash")
        assert not auth.verify_password("x", "")


class TestSessions:
    def test_session_lifecycle(self):
        token = auth.create_session(1)
        assert auth.session_valid(token)
        auth.drop_session(token)
        assert not auth.session_valid(token)

    def test_empty_token_is_invalid(self):
        assert not auth.session_valid("")

    def test_a_password_change_ends_old_sessions(self, monkeypatch):
        """A new password must not keep a session that the old one opened."""
        monkeypatch.setenv("DASHBOARD_PASSWORD", "first")
        token = auth.create_session(1)
        assert auth.session_valid(token)

        monkeypatch.setenv("DASHBOARD_PASSWORD", "second")

        assert not auth.session_valid(token)


class TestLockout:
    def test_five_failures_lock_the_ip(self):
        for _ in range(4):
            assert auth.register_failure("1.2.3.4") > 0
        assert auth.register_failure("1.2.3.4") == 0
        assert auth.lockout_remaining("1.2.3.4") > 0
        assert auth.attempts_left("1.2.3.4") == 0

    def test_clear_failures_unlocks(self):
        for _ in range(5):
            auth.register_failure("5.6.7.8")
        assert auth.lockout_remaining("5.6.7.8") > 0
        auth.clear_failures("5.6.7.8")
        assert auth.lockout_remaining("5.6.7.8") == 0


class _StubTransport:
    def __init__(self, sockname):
        self.sockname = sockname

    def get_extra_info(self, name):
        return self.sockname if name == "sockname" else None


class TestRequestIsLocal:
    def test_missing_and_unparseable_remotes_fail_closed(self):
        assert not auth.request_is_local(SimpleNamespace(remote=None, transport=None))
        assert not auth.request_is_local(SimpleNamespace(remote="bogus", transport=None))

    def test_loopback_is_local(self):
        request = SimpleNamespace(remote="127.0.0.1", transport=None)
        assert auth.request_is_local(request)

    def test_server_address_is_local_and_other_lan_is_not(self):
        transport = _StubTransport(("192.168.1.10", 8080))
        assert auth.request_is_local(SimpleNamespace(remote="192.168.1.10", transport=transport))
        assert not auth.request_is_local(SimpleNamespace(remote="192.168.1.11", transport=transport))


class TestSafeNext:
    def test_local_paths_pass(self):
        assert auth._safe_next("/config") == "/config"

    @pytest.mark.parametrize("value", ["//evil.test", "http://evil.test", "", "/\\evil"])
    def test_external_targets_are_replaced(self, value):
        assert auth._safe_next(value) == "/"

    @pytest.mark.parametrize(
        "value",
        ["/\t//evil.test", "/\n//evil.test", "/\x00/x", "/ /x", "/\x7f/x"],
    )
    def test_control_characters_are_replaced(self, value):
        """A browser drops a tab, so ``/\\t//host`` would leave the site."""
        assert auth._safe_next(value) == "/"

    def test_a_query_string_survives(self):
        assert auth._safe_next("/p/logs?lines=40") == "/p/logs?lines=40"


@pytest.mark.asyncio
async def test_gate_off_serves_public_pages(monkeypatch):
    cog, base = await _start(monkeypatch, password=None)
    try:
        async with aiohttp.ClientSession() as session, session.get(base + "/") as response:
            assert response.status == 200
    finally:
        await cog.cog_unload()


@pytest.mark.asyncio
async def test_api_requires_session_when_password_set(monkeypatch):
    cog, base = await _start(monkeypatch, password="hunter2", bypass=False)
    try:
        async with aiohttp.ClientSession() as session, session.get(base + "/api/status") as response:
            assert response.status == 401
            assert (await response.json()) == {"error": "auth"}
            async with session.get(base + "/", allow_redirects=False) as response2:
                assert response2.status == 302
                assert "/login" in response2.headers["Location"]
    finally:
        await cog.cog_unload()


@pytest.mark.asyncio
async def test_loopback_bypass_allows_local_client(monkeypatch):
    cog, base = await _start(monkeypatch, password="hunter2", bypass=True)
    try:
        async with aiohttp.ClientSession() as session, session.get(base + "/api/status") as response:
            assert response.status == 200
    finally:
        await cog.cog_unload()


@pytest.mark.asyncio
async def test_wrong_password_then_lockout(monkeypatch):
    cog, base = await _start(monkeypatch, password="hunter2", bypass=False)
    try:
        async with aiohttp.ClientSession() as session:
            for _ in range(4):
                async with session.post(
                    base + "/login", data={"password": "nope", "next": "/"}
                ) as response:
                    assert response.status == 401
            async with session.post(
                base + "/login", data={"password": "nope", "next": "/"}
            ) as response:
                assert response.status == 429
            async with session.post(
                base + "/login", data={"password": "hunter2", "next": "/"}
            ) as response:
                assert response.status == 429
    finally:
        await cog.cog_unload()


@pytest.mark.asyncio
async def test_good_password_sets_hardened_cookie(monkeypatch):
    cog, base = await _start(monkeypatch, password="hunter2", bypass=False)
    jar = aiohttp.CookieJar(unsafe=True)
    try:
        async with aiohttp.ClientSession(cookie_jar=jar) as session:
            async with session.post(
                base + "/login",
                data={"password": "hunter2", "next": "/config"},
                allow_redirects=False,
            ) as response:
                assert response.status == 302
                assert response.headers["Location"] == "/config"
                set_cookie = response.headers["Set-Cookie"]
                assert "HttpOnly" in set_cookie
                assert "SameSite=Strict" in set_cookie
                assert "Secure" not in set_cookie
            async with session.get(base + "/api/status") as response:
                assert response.status == 200
            async with session.post(base + "/logout", allow_redirects=False) as response:
                assert response.status == 302
    finally:
        await cog.cog_unload()


@pytest.mark.asyncio
async def test_login_redirect_keeps_the_query_string(monkeypatch):
    cog, base = await _start(monkeypatch, password="hunter2", bypass=False)
    try:
        async with aiohttp.ClientSession() as session, session.get(base + "/p/logs?lines=40", allow_redirects=False) as response:
            assert response.status == 302
            assert "/p/logs%3Flines%3D40" in response.headers["Location"]
    finally:
        await cog.cog_unload()


@pytest.mark.asyncio
async def test_font_asset_is_not_gated(monkeypatch):
    cog, base = await _start(monkeypatch, password="hunter2", bypass=False)
    try:
        async with aiohttp.ClientSession() as session, session.get(base + "/assets/fonts/inter.woff2") as response:
            assert response.status == 200
    finally:
        await cog.cog_unload()


def test_shell_logout_toast_and_escape_helpers(monkeypatch):
    from webui import shell

    monkeypatch.delenv("DASHBOARD_PASSWORD", raising=False)
    public = shell.page_doc("t", "", "body")
    assert 'action="/logout"' not in public
    assert 'id="toast" role="status" aria-live="polite"' in public
    assert "&quot;" in public
    assert "&#39;" in public
    assert "mouseenter" in public

    monkeypatch.setenv("DASHBOARD_PASSWORD", "hunter2")
    gated = shell.page_doc("t", "", "body")
    assert 'method="post" action="/logout"' in gated


@pytest.mark.asyncio
async def test_a_spoofed_forwarded_proto_does_not_add_secure(monkeypatch):
    """The client sets X-Forwarded-Proto itself, so it must not be trusted."""
    cog, base = await _start(monkeypatch, password="hunter2", bypass=False)
    try:
        async with aiohttp.ClientSession() as session, session.post(
            base + "/login",
            data={"password": "hunter2", "next": "/"},
            headers={"X-Forwarded-Proto": "https"},
            allow_redirects=False,
        ) as response:
            assert response.status == 302
            assert "Secure" not in response.headers["Set-Cookie"]
    finally:
        await cog.cog_unload()


@pytest.mark.asyncio
async def test_exempt_assets_serve_without_session_when_password_set(monkeypatch):
    cog, base = await _start(monkeypatch, password="hunter2", bypass=False)
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(
                base + "/assets/lucide.min.js", allow_redirects=False
            ) as response:
                assert response.status == 200
                assert "/login" not in response.headers.get("Location", "")
            async with session.get(
                base + "/assets/fonts/inter.woff2", allow_redirects=False
            ) as response:
                assert response.status == 200
            async with session.get(
                base + "/assets/council/logs.jpg", allow_redirects=False
            ) as response:
                assert response.status == 302
                assert "/login" in response.headers["Location"]
    finally:
        await cog.cog_unload()
