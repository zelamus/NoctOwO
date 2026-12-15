"""tests/test_accounts.py - profiles, the supervisor and the Accounts routes.

No real subprocess and no network.  ``subprocess.Popen`` is replaced with a
fake process, and every profile file lives under ``tmp_path``.
"""

from __future__ import annotations

import json
import sys

import pytest
from aiohttp.test_utils import make_mocked_request

import webui.accounts as page
from cogs import accounts as supervisor
from cogs.accounts import Accounts
from core import account

TOKEN = "A" * 60


class _FakeProc:
    """Minimal stand-in for ``subprocess.Popen``."""

    def __init__(self) -> None:
        self.pid = 4242
        self.returncode = None
        self.terminated = False
        self.killed = False

    def poll(self):
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True
        self.returncode = -15

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9

    def wait(self, timeout=None):
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


class _Dashboard:
    """Stub dashboard: an optional bot and the gate passthrough."""

    def __init__(self, bot=None) -> None:
        self.bot = bot

    def guard(self, handler):
        return handler


class _JsonRequest:
    """Minimal request with a JSON body."""

    def __init__(self, payload) -> None:
        self._payload = payload
        self.match_info: dict = {}

    async def json(self):
        return self._payload


def _profile(**values) -> account.Profile:
    data = dict(
        name="main",
        token=TOKEN,
        channel_id=111,
        dashboard_port=8080,
        proxy="",
        enabled=True,
        note="",
    )
    data.update(values)
    return account.Profile(**data)


@pytest.fixture
def store(tmp_path, monkeypatch):
    """Point every default path at a file under ``tmp_path``."""
    target = tmp_path / "accounts.json"
    monkeypatch.setattr(account, "paths", lambda: target)
    return target




def test_mask_returns_only_set_or_unset():
    assert account.mask(TOKEN) == "set"
    assert account.mask("") == "unset"
    assert account.mask(None) == "unset"
    assert account.mask("   ") == "unset"
    for value in (TOKEN, "", None, 0):
        assert account.mask(value) in ("set", "unset")




def test_validate_accepts_a_good_profile():
    assert account.validate(_profile()) == []


def test_validate_rejects_a_bad_name():
    errors = account.validate(_profile(name="Main Account"))
    assert any("name" in error for error in errors)


def test_validate_rejects_a_short_token():
    errors = account.validate(_profile(token="short"))
    assert any("token" in error for error in errors)


def test_validate_rejects_a_bad_port():
    errors = account.validate(_profile(dashboard_port=80))
    assert any("dashboard_port" in error for error in errors)


def test_validate_rejects_a_duplicate_port():
    profile = _profile(name="two", dashboard_port=8080)
    other = _profile(name="one", dashboard_port=8080)
    errors = account.validate(profile, [other])
    assert any("already used by one" in error for error in errors)


def test_validate_rejects_a_bad_proxy():
    errors = account.validate(_profile(proxy="not a proxy"))
    assert any("proxy" in error for error in errors)


def test_validate_accepts_a_proxy():
    profile = _profile(proxy="socks5://127.0.0.1:9050")
    assert account.validate(profile) == []


def test_validate_rejects_a_duplicate_token():
    profile = _profile(name="two", channel_id=222)
    other = _profile(name="one", channel_id=333)
    errors = account.validate(profile, [other])
    assert any("token is already used by one" in error for error in errors)


def test_validate_rejects_a_duplicate_channel():
    profile = _profile(name="two", channel_id=111, dashboard_port=8091)
    other = _profile(name="one", channel_id=111, dashboard_port=8080)
    errors = account.validate(profile, [other])
    assert any("channel_id is already used by one" in error for error in errors)


def test_public_hides_a_proxy_password():
    profile = _profile(proxy="http://user:secret@10.0.0.1:8080")

    data = account.public(profile)

    assert data["proxy"] == "http://***@10.0.0.1:8080"
    assert "secret" not in json.dumps(data)


def test_public_keeps_a_proxy_without_credentials():
    profile = _profile(proxy="socks5://127.0.0.1:9050")

    assert account.public(profile)["proxy"] == "socks5://127.0.0.1:9050"




def test_env_for_sets_the_child_variables():
    profile = _profile(channel_id=42, dashboard_port=8091)
    env = account.env_for(
        profile, base={"KEEP": "1", "PRAY_TOKEN": "leak"}
    )
    assert env["TOKEN"] == TOKEN
    assert env["CHANNEL_ID"] == "42"
    assert env["DASHBOARD_PORT"] == "8091"
    assert env["OWO_ACCOUNT_NAME"] == "main"
    assert env["KEEP"] == "1"
    assert "PRAY_TOKEN" not in env
    assert "PROXY_URL" not in env


def test_env_for_keeps_a_profile_pray_token():
    profile = _profile()
    profile.pray_token = "P" * 60
    env = account.env_for(profile, base={})
    assert env["PRAY_TOKEN"] == "P" * 60


def test_env_for_sets_the_proxy():
    profile = _profile(proxy="socks5://127.0.0.1:9050")
    env = account.env_for(profile, base={})
    assert env["PROXY_URL"] == "socks5://127.0.0.1:9050"


def test_command_for_uses_the_interpreter():
    assert account.command_for(_profile()) == [sys.executable, "main.py"]
    assert account.command_for(_profile(), "C:/python.exe") == [
        "C:/python.exe",
        "main.py",
    ]




def test_public_masks_the_token():
    data = account.public(_profile())
    assert data["token"] == "set"
    assert set(data) == set(account.PROFILE_FIELDS)
    assert TOKEN not in json.dumps(data)


def test_public_marks_an_empty_token_unset():
    data = account.public(_profile(token=""))
    assert data["token"] == "unset"




def test_load_returns_empty_for_a_missing_file(tmp_path):
    assert account.load(tmp_path / "missing.json") == []


def test_load_skips_a_malformed_entry(tmp_path):
    path = tmp_path / "accounts.json"
    path.write_text(
        json.dumps([
            {
                "name": "good",
                "token": TOKEN,
                "channel_id": 1,
                "dashboard_port": 8080,
            },
            "junk",
            {"name": 7},
            {"name": "bad-int", "channel_id": "x"},
        ]),
        encoding="utf-8",
    )
    loaded = account.load(path)
    assert [profile.name for profile in loaded] == ["good"]


def test_load_returns_empty_for_bad_json(tmp_path):
    path = tmp_path / "accounts.json"
    path.write_text("{not json", encoding="utf-8")
    assert account.load(path) == []


def test_load_returns_empty_for_a_non_utf8_file(tmp_path):
    path = tmp_path / "accounts.json"
    path.write_bytes(b"\xff\xfe\x00")
    assert account.load(path) == []


def test_save_then_load_round_trips(tmp_path):
    path = tmp_path / "accounts.json"
    profiles = [
        _profile(name="beta", dashboard_port=8081),
        _profile(name="alpha"),
    ]
    account.save(profiles, path)

    loaded = account.load(path)
    assert [profile.name for profile in loaded] == ["alpha", "beta"]
    assert loaded[0].token == TOKEN
    assert loaded[1].dashboard_port == 8081
    assert sorted(item.name for item in tmp_path.iterdir()) == [
        "accounts.json"
    ]


def test_load_keeps_the_pray_token(tmp_path):
    """A reload must not drop the second token, or the web save has no source."""
    path = tmp_path / "accounts.json"
    account.save([_profile(name="alpha", pray_token="pray-secret")], path)

    loaded = account.load(path)

    assert len(loaded) == 1
    assert loaded[0].pray_token == "pray-secret"


def test_load_rejects_a_non_string_pray_token(tmp_path):
    path = tmp_path / "accounts.json"
    path.write_text(
        json.dumps([{"name": "alpha", "token": TOKEN, "pray_token": 7}]),
        encoding="utf-8",
    )

    assert account.load(path) == []




async def _no_sleep(_seconds: float) -> None:
    return None


@pytest.mark.asyncio
async def test_autostart_skips_the_profile_that_owns_the_main_token(
    store, monkeypatch
):
    """The main process already runs this token. A child would fight it."""
    account.save([_profile(name="main")], path=store)
    called = []
    monkeypatch.setattr(
        supervisor.subprocess, "Popen", lambda *args, **kwargs: called.append(1)
    )
    monkeypatch.setattr(supervisor.config, "token", lambda name: TOKEN)
    monkeypatch.setattr(supervisor.asyncio, "sleep", _no_sleep)
    cog = Accounts(bot=object())

    await cog._autostart()

    assert called == []
    assert cog._procs == {}


@pytest.mark.asyncio
async def test_autostart_starts_a_profile_with_another_token(store, monkeypatch):
    account.save([_profile(name="main", token="B" * 60)], path=store)
    procs = []

    def factory(*args, **kwargs):
        proc = _FakeProc()
        procs.append(proc)
        return proc

    monkeypatch.setattr(supervisor.subprocess, "Popen", factory)
    monkeypatch.setattr(supervisor.config, "token", lambda name: TOKEN)
    monkeypatch.setattr(supervisor.asyncio, "sleep", _no_sleep)
    cog = Accounts(bot=object())

    await cog._autostart()

    assert len(procs) == 1
    assert "main" in cog._procs


def test_start_refuses_a_disabled_profile(store, monkeypatch):
    account.save([_profile(enabled=False)], path=store)
    called = []
    monkeypatch.setattr(
        supervisor.subprocess, "Popen", lambda *args, **kwargs: called.append(1)
    )
    cog = Accounts(bot=object())

    result = cog.start("main")

    assert result["ok"] is False
    assert "disabled" in result["error"]
    assert called == []


def test_start_refuses_a_duplicate_start(store, monkeypatch):
    account.save([_profile()], path=store)
    procs = []

    def factory(*args, **kwargs):
        proc = _FakeProc()
        procs.append(proc)
        return proc

    monkeypatch.setattr(supervisor.subprocess, "Popen", factory)
    cog = Accounts(bot=object())

    first = cog.start("main")
    second = cog.start("main")

    assert first["ok"] is True
    assert first["pid"] == 4242
    assert second["ok"] is False
    assert "already running" in second["error"]
    assert len(procs) == 1


def test_start_passes_the_profile_environment(store, monkeypatch):
    account.save([_profile(channel_id=77, dashboard_port=8091)], path=store)
    calls = []

    def factory(*args, **kwargs):
        calls.append((args, kwargs))
        return _FakeProc()

    monkeypatch.setattr(supervisor.subprocess, "Popen", factory)
    cog = Accounts(bot=object())

    assert cog.start("main")["ok"] is True
    command, kwargs = calls[0]
    assert command[0] == [sys.executable, "main.py"]
    assert kwargs["env"]["TOKEN"] == TOKEN
    assert kwargs["env"]["CHANNEL_ID"] == "77"
    assert kwargs["env"]["DASHBOARD_PORT"] == "8091"
    assert "PRAY_TOKEN" not in kwargs["env"]


def test_stop_on_an_unknown_name_returns_a_reason(store):
    cog = Accounts(bot=object())

    result = cog.stop("ghost")

    assert result["ok"] is False
    assert "not running" in result["error"]


def test_stop_reports_a_process_that_survives_kill(store):
    import subprocess as _subprocess

    account.save([_profile()], path=store)

    class _StubbornProc:
        pid = 4343
        terminated = False
        killed = False

        def poll(self):
            return None

        def terminate(self):
            self.terminated = True

        def kill(self):
            self.killed = True

        def wait(self, timeout=None):
            raise _subprocess.TimeoutExpired(cmd="fake", timeout=timeout)

    proc = _StubbornProc()
    cog = Accounts(bot=object())
    cog._procs["main"] = proc

    result = cog.stop("main")

    assert result["ok"] is False
    assert "still running" in result["error"]
    assert proc.terminated is True
    assert proc.killed is True
    assert cog._procs["main"] is proc
    assert cog.status()[0]["running"] is True


def test_stop_terminates_a_started_process(store, monkeypatch):
    account.save([_profile()], path=store)
    proc = _FakeProc()
    monkeypatch.setattr(
        supervisor.subprocess, "Popen", lambda *args, **kwargs: proc
    )
    cog = Accounts(bot=object())
    cog.start("main")

    result = cog.stop("main")

    assert result["ok"] is True
    assert proc.terminated is True
    assert cog.status()[0]["running"] is False


@pytest.mark.asyncio
async def test_tick_emits_one_event_per_exit(store, monkeypatch):
    account.save([_profile()], path=store)
    proc = _FakeProc()
    monkeypatch.setattr(
        supervisor.subprocess, "Popen", lambda *args, **kwargs: proc
    )
    events = []

    async def add_event(kind, text, priority="info", meta=None):
        events.append((kind, text, priority, meta))

    monkeypatch.setattr(supervisor.shared_state, "add_event", add_event)
    cog = Accounts(bot=object())
    cog.start("main")
    proc.returncode = 3

    await cog.tick(None)
    await cog.tick(None)

    assert len(events) == 1
    assert events[0][0] == "system"
    assert events[0][3] == {"account": "main", "exit_code": 3}
    rows = cog.status()
    assert rows[0]["running"] is False
    assert rows[0]["exit_code"] == 3




@pytest.mark.asyncio
async def test_create_rejects_a_duplicate_port(store):
    account.save([_profile(name="one", dashboard_port=8080)], path=store)
    request = _JsonRequest({
        "name": "two",
        "token": TOKEN,
        "channel_id": 222,
        "dashboard_port": 8080,
        "proxy": "",
        "enabled": True,
        "note": "",
    })

    response = await page.handle_save(request, _Dashboard())

    assert response.status == 400
    data = json.loads(response.text)
    assert "8080" in data["error"]
    assert len(account.load()) == 1


@pytest.mark.asyncio
async def test_update_keeps_the_stored_token(store):
    account.save([_profile(note="old")], path=store)
    request = _JsonRequest({
        "name": "main",
        "token": "",
        "channel_id": 111,
        "dashboard_port": 8080,
        "proxy": "",
        "enabled": True,
        "note": "new",
    })

    response = await page.handle_save(request, _Dashboard())

    assert response.status == 200
    loaded = account.load()
    assert loaded[0].token == TOKEN
    assert loaded[0].note == "new"


@pytest.mark.asyncio
async def test_list_never_returns_a_token(store):
    account.save([_profile()], path=store)

    response = await page.handle_list(
        make_mocked_request("GET", "/api/accounts"), _Dashboard()
    )

    assert response.status == 200
    assert TOKEN not in response.text
    data = json.loads(response.text)
    assert data["profiles"][0]["token"] == "set"
    assert data["status"][0]["token"] == "set"
    assert data["running"] == 0


@pytest.mark.asyncio
async def test_delete_on_an_unknown_name_returns_404(store):
    request = make_mocked_request(
        "DELETE", "/api/accounts/ghost", match_info={"name": "ghost"}
    )

    response = await page.handle_delete(request, _Dashboard())

    assert response.status == 404


@pytest.mark.asyncio
async def test_start_route_attaches_the_supervisor(store, monkeypatch):
    account.save([_profile()], path=store)
    proc = _FakeProc()
    monkeypatch.setattr(
        supervisor.subprocess, "Popen", lambda *args, **kwargs: proc
    )

    class _Bot:
        def __init__(self) -> None:
            self.cogs: dict = {}

        def get_cog(self, name):
            return self.cogs.get(name)

        async def add_cog(self, cog) -> None:
            self.cogs[cog.qualified_name] = cog

    bot = _Bot()
    request = make_mocked_request(
        "POST", "/api/accounts/main/start", match_info={"name": "main"}
    )

    response = await page.handle_start(request, _Dashboard(bot))

    assert response.status == 200
    data = json.loads(response.text)
    assert data["ok"] is True
    assert data["pid"] == 4242
    assert "Accounts" in bot.cogs

    listed = await page.handle_list(
        make_mocked_request("GET", "/api/accounts"), _Dashboard(bot)
    )
    listed_data = json.loads(listed.text)
    assert listed_data["running"] == 1
    assert listed_data["status"][0]["pid"] == 4242


@pytest.mark.asyncio
async def test_start_route_without_a_cog_returns_503(store):
    account.save([_profile()], path=store)
    request = make_mocked_request(
        "POST", "/api/accounts/main/start", match_info={"name": "main"}
    )

    response = await page.handle_start(request, _Dashboard())

    assert response.status == 503
    data = json.loads(response.text)
    assert "not loaded" in data["error"]
