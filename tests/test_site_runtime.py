"""Same-process lifecycle: the setup site, then the bot, in one event loop."""

import asyncio
import contextlib
import socket
from types import SimpleNamespace
from unittest import mock

import aiohttp
import pytest

import main
from core import config
from tests.conftest import wait_listening


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _clear_setup(monkeypatch) -> None:
    """Force the unconfigured state, whatever the machine stores."""
    monkeypatch.delenv("TOKEN", raising=False)
    monkeypatch.delenv("CHANNEL_ID", raising=False)
    real_get = config.get

    def fake_token(name):
        return ""

    def fake_get(path, default=None):
        if path == "general.channel_id":
            return 0
        return real_get(path, default)

    monkeypatch.setattr(config, "token", fake_token)
    monkeypatch.setattr(config, "get", fake_get)


async def _start_site(monkeypatch, *, require_setup=True):
    """Start a DashboardServer on a fresh loopback port."""
    import cogs.dashboard as dash

    port = _free_port()
    monkeypatch.setattr(dash, "DASHBOARD_PORT", port)
    site = dash.DashboardServer(require_setup=require_setup)
    await site.start()
    await wait_listening(port)
    return site, f"http://127.0.0.1:{port}"


@pytest.fixture
def restore_main_globals():
    """Put main's token and channel globals back after the test."""
    saved = (main.TOKEN, main.CHANNEL_ID)
    yield
    main.TOKEN, main.CHANNEL_ID = saved


class _FakeBot:
    """Minimal client for attach_bot: ready flag, cache, and fetch."""

    def __init__(self, *, ready=True, channel=None, fetched=None):
        self.ready = ready
        self.channel = channel
        self.fetched = fetched
        self.channel_ids = []
        self.fetched_ids = []

    def is_ready(self):
        return self.ready

    def get_channel(self, channel_id):
        self.channel_ids.append(channel_id)
        return self.channel

    async def fetch_channel(self, channel_id):
        self.fetched_ids.append(channel_id)
        return self.fetched


@pytest.mark.asyncio
async def test_unconfigured_site_serves_setup_page(monkeypatch):
    """No token: /welcome serves, / redirects, and the API says unconfigured."""
    _clear_setup(monkeypatch)
    site, base = await _start_site(monkeypatch, require_setup=True)
    try:
        async with aiohttp.ClientSession() as session, session.get(base + "/welcome") as resp:
            html = await resp.text()
            assert resp.status == 200
            assert 'data-step="token"' in html

            async with session.get(base + "/", allow_redirects=False) as resp2:
                assert resp2.status == 302
                assert resp2.headers["Location"] == "/welcome"

            async with session.get(base + "/api/status") as resp3:
                data = await resp3.json()
                assert resp3.status == 200
                assert data["configured"] is False
                assert data["bot_online"] is False
    finally:
        await site.stop()

    assert site._runner is None
    assert site._site is None


@pytest.mark.asyncio
async def test_configured_site_serves_dashboard(monkeypatch):
    """A token and a numeric channel let the site answer / with the dashboard."""
    monkeypatch.setenv("TOKEN", "test-token")
    monkeypatch.setenv("CHANNEL_ID", "123456789")
    site, base = await _start_site(monkeypatch, require_setup=True)
    try:
        assert site.configured is True
        async with aiohttp.ClientSession() as session, session.get(base + "/") as resp:
            html = await resp.text()
            assert resp.status == 200
            assert "<!DOCTYPE html>" in html

            async with session.get(base + "/api/status") as resp2:
                data = await resp2.json()
                assert resp2.status == 200
                assert data["configured"] is True
    finally:
        await site.stop()


@pytest.mark.asyncio
async def test_attach_bot_sets_online_state_and_channel(monkeypatch):
    """attach_bot reads readiness and resolves the configured channel."""
    monkeypatch.setenv("CHANNEL_ID", "555")
    sentinel = object()
    bot = _FakeBot(ready=True, channel=sentinel)
    import cogs.dashboard as dash

    site = dash.DashboardServer()
    assert site.bot_online is False

    await site.attach_bot(bot)

    assert site.bot is bot
    assert site.bot_online is True
    assert site._channel is sentinel
    assert bot.channel_ids == [555]

    bot.ready = False
    assert site.bot_online is False


@pytest.mark.asyncio
async def test_attach_bot_fetches_channel_on_cache_miss(monkeypatch):
    """A channel missing from the cache comes from fetch_channel."""
    monkeypatch.setenv("CHANNEL_ID", "556")
    sentinel = object()
    bot = _FakeBot(ready=True, channel=None, fetched=sentinel)
    import cogs.dashboard as dash

    site = dash.DashboardServer()
    await site.attach_bot(bot)

    assert bot.channel_ids == [556]
    assert bot.fetched_ids == [556]
    assert site._channel is sentinel


@pytest.mark.asyncio
async def test_dashboard_cog_serves_without_setup(monkeypatch):
    """The cog wrapper keeps require_setup off, and load/unload owns the server."""
    _clear_setup(monkeypatch)
    import cogs.dashboard as dash

    port = _free_port()
    monkeypatch.setattr(dash, "DASHBOARD_PORT", port)

    bot = mock.MagicMock()
    bot.user.id = 12345
    bot.add_cog = mock.AsyncMock()
    bot.get_channel = mock.MagicMock(return_value=None)
    bot.fetch_channel = mock.AsyncMock(return_value=None)

    cog = dash.Dashboard(bot)
    await cog.cog_load()
    await wait_listening(port)

    try:
        async with aiohttp.ClientSession() as session, session.get(f"http://127.0.0.1:{port}/") as resp:
            html = await resp.text()
            assert resp.status == 200
            assert "<!DOCTYPE html>" in html
        assert cog._runner is not None
    finally:
        await cog.cog_unload()

    assert cog._runner is None
    assert cog._site is None


def test_configured_reads_env_first(monkeypatch, restore_main_globals):
    """main.configured is false with empty values and true with a full pair."""
    monkeypatch.delenv("TOKEN", raising=False)
    monkeypatch.delenv("CHANNEL_ID", raising=False)
    real_get = config.get

    def fake_token(name):
        return ""

    def fake_get(path, default=None):
        if path == "general.channel_id":
            return 0
        return real_get(path, default)

    monkeypatch.setattr(config, "token", fake_token)
    monkeypatch.setattr(config, "get", fake_get)

    assert main.configured() is False
    assert main.TOKEN == ""
    assert main.CHANNEL_ID == 0

    monkeypatch.setenv("TOKEN", "test-token")
    monkeypatch.setenv("CHANNEL_ID", "42")
    assert main.configured() is True
    assert main.TOKEN == "test-token"
    assert main.CHANNEL_ID == 42


@pytest.mark.asyncio
async def test_start_bot_logs_in_and_connects(monkeypatch, restore_main_globals):
    """start_bot logs in once, creates the connect task, and refuses a second call."""
    monkeypatch.setenv("TOKEN", "test-token")
    monkeypatch.setenv("CHANNEL_ID", "123")
    gate = asyncio.Event()
    created = []

    class FakeBot:
        def __init__(self, *args, **kwargs):
            self.kwargs = kwargs
            self.login_tokens = []
            self.connect_started = asyncio.Event()
            created.append(self)

        async def login(self, token):
            self.login_tokens.append(token)

        async def connect(self):
            self.connect_started.set()
            await gate.wait()

    monkeypatch.setattr(main, "Bot", FakeBot)
    site = SimpleNamespace()

    await main.start_bot(site)

    assert len(created) == 1
    bot = created[0]
    assert site.bot is bot
    assert bot.kwargs["enable_debug_events"] is True
    assert bot.kwargs["site"] is site
    assert bot.login_tokens == ["test-token"]
    assert isinstance(site.bot_task, asyncio.Task)
    assert not site.bot_task.done()

    with pytest.raises(RuntimeError, match="already running"):
        await main.start_bot(site)
    assert len(created) == 1

    await asyncio.wait_for(bot.connect_started.wait(), timeout=1)
    site.bot_task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await site.bot_task


@pytest.mark.parametrize(("is_configured", "expected"), [(True, 0), (False, 1)])
def test_run_check_never_starts_the_server(
    monkeypatch, capsys, is_configured, expected
):
    """--check reports the setup state and returns without asyncio.run."""
    monkeypatch.setattr(main, "configured", lambda: is_configured)
    run_mock = mock.Mock()
    monkeypatch.setattr(main.asyncio, "run", run_mock)

    assert main.run(["--check"]) == expected
    assert run_mock.call_count == 0
    printed = capsys.readouterr().out
    assert ("configured" if is_configured else "setup needed") in printed
