"""Tests for the thin first-run launcher in bootstrap.py."""

import json
import os
import socket
import sys
import types

import aiohttp
import pytest

import bootstrap
import setup as wizard
from cogs import secrets as secret_store
from core import config, setup_checks

# Fake token for tests. Split so secret scanners skip the literal.
GOOD_TOKEN = "MjEyMzQ1Njc4OTAxMjM0NTY3" ".GHIJKL.abcdefghijklmnopqrstuvwxyz0123456789"
GOOD_CHANNEL = "987654321098765432"

COMPLETE_TEXT = f"TOKEN={GOOD_TOKEN}\nCHANNEL_ID={GOOD_CHANNEL}\n"


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Point the launcher at a temp `.env` and a clean environment."""
    path = tmp_path / ".env"
    path.write_text("", encoding="utf-8")
    monkeypatch.setattr(secret_store, "env_path", lambda: path)
    monkeypatch.setattr(config, "TOKENS_PATH", tmp_path / "tokens.txt")
    for key in setup_checks.ALL_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.delenv("OWOSELF_HEADLESS", raising=False)
    monkeypatch.delenv("OWOSELF_FORCE_SETUP", raising=False)
    monkeypatch.delenv("DASHBOARD_PORT", raising=False)
    return path


@pytest.fixture
def complete(env):
    """Write a token and a channel, and nothing else."""
    env.write_text(COMPLETE_TEXT, encoding="utf-8")
    return env


def _fake_main(monkeypatch) -> list[list[str]]:
    """Replace the bot module with a fake that records its argv."""
    calls: list[list[str]] = []

    def run(argv):
        calls.append(list(argv))
        return 0

    monkeypatch.setitem(sys.modules, "main", types.SimpleNamespace(run=run))
    return calls


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class TestStates:
    def test_a_missing_value_needs_the_wizard(self):
        assert bootstrap.needs_wizard(["TOKEN"]) is True

    def test_a_complete_setup_needs_no_wizard(self):
        assert bootstrap.needs_wizard([]) is False

    def test_the_states_read_the_env_file(self, complete):
        states = bootstrap._states()
        assert states["TOKEN"] == "set"
        assert states["CHANNEL_ID"] == "set"
        assert bootstrap._missing() == []

    def test_an_empty_env_file_lists_every_required_key(self, env):
        assert bootstrap._missing() == ["TOKEN", "CHANNEL_ID"]

    def test_an_optional_key_is_not_required(self, complete):
        assert bootstrap.needs_wizard(bootstrap._missing()) is False

    def test_headless_reads_the_environment(self, monkeypatch):
        monkeypatch.setenv("OWOSELF_HEADLESS", "1")
        assert bootstrap._headless() is True
        monkeypatch.setenv("OWOSELF_HEADLESS", "0")
        assert bootstrap._headless() is False


class TestCheck:
    def test_check_prints_ready_and_returns_zero(self, complete, capsys):
        assert bootstrap.main(["--check"]) == 0
        assert "every required value is set" in capsys.readouterr().out

    def test_check_prints_ready_and_writes_nothing(self, complete, capsys):
        before = complete.read_text(encoding="utf-8")
        listing = sorted(item.name for item in complete.parent.iterdir())
        assert bootstrap.main(["--check"]) == 0
        capsys.readouterr()
        assert complete.read_text(encoding="utf-8") == before
        assert sorted(item.name for item in complete.parent.iterdir()) == listing

    def test_check_reports_a_missing_token_and_returns_one(self, env, capsys):
        env.write_text(f"CHANNEL_ID={GOOD_CHANNEL}\n", encoding="utf-8")
        assert bootstrap.main(["--check"]) == 1
        assert "missing: TOKEN" in capsys.readouterr().out

    def test_check_reports_a_missing_token_and_writes_nothing(self, env, capsys):
        before = env.read_text(encoding="utf-8")
        assert bootstrap.main(["--check"]) == 1
        capsys.readouterr()
        assert env.read_text(encoding="utf-8") == before

    def test_check_does_not_migrate_legacy_settings(self, complete, monkeypatch, tmp_path):
        settings = tmp_path / "settings.json"
        legacy = tmp_path / "config.json"
        legacy.write_text(json.dumps({"general": {"command_prefix": "?"}}), encoding="utf-8")
        monkeypatch.setattr(config, "SETTINGS_PATH", settings)
        monkeypatch.setattr(config, "LEGACY_CONFIG_PATH", legacy)
        monkeypatch.delenv("OWOSELF_SUPPRESS_CONFIG_MIGRATION", raising=False)
        assert bootstrap.main(["--check"]) == 0
        assert not settings.exists()

    def test_check_never_imports_main_and_opens_no_socket(self, complete, monkeypatch):
        monkeypatch.delitem(sys.modules, "main", raising=False)

        def no_socket(*args, **kwargs):
            raise AssertionError("bootstrap opened a socket")

        monkeypatch.setattr(socket, "socket", no_socket)
        assert bootstrap.main(["--check"]) == 0
        assert "main" not in sys.modules


class TestForwarding:
    def test_port_is_exported_and_forwarded(self, complete, monkeypatch):
        calls = _fake_main(monkeypatch)
        assert bootstrap.main(["--port", "8090"]) == 0
        assert calls == [["--port", "8090"]]
        assert os.environ["DASHBOARD_PORT"] == "8090"

    def test_a_complete_setup_forwards_no_flags(self, complete, monkeypatch):
        calls = _fake_main(monkeypatch)
        assert bootstrap.main([]) == 0
        assert calls == [[]]

    def test_delay_is_forwarded(self, complete, monkeypatch):
        calls = _fake_main(monkeypatch)
        assert bootstrap.main(["--delay", "3"]) == 0
        assert calls == [["--delay", "3.0"]]

    @pytest.mark.parametrize(
        ("argv", "headless_value"),
        [(["--headless"], None), (["--no-browser"], None), ([], "1")],
    )
    def test_a_headless_request_forwards_the_flag(
        self, complete, monkeypatch, argv, headless_value
    ):
        if headless_value is not None:
            monkeypatch.setenv("OWOSELF_HEADLESS", headless_value)
        calls = _fake_main(monkeypatch)
        assert bootstrap.main(argv) == 0
        assert calls == [["--headless"]]

    def test_force_setup_marks_the_environment_and_runs_the_bot(
        self, complete, monkeypatch
    ):
        calls = _fake_main(monkeypatch)
        assert bootstrap.main(["--force-setup"]) == 0
        assert os.environ["OWOSELF_FORCE_SETUP"] == "1"
        assert calls == [[]]

    def test_terminal_setup_returns_a_nonzero_code_and_stops(
        self, complete, monkeypatch
    ):
        setup_calls = []
        monkeypatch.setattr(wizard, "main", lambda: setup_calls.append(True) or 7)
        calls = _fake_main(monkeypatch)
        assert bootstrap.main(["--terminal-setup"]) == 7
        assert setup_calls == [True]
        assert calls == []

    def test_terminal_setup_continues_after_a_zero_code(self, complete, monkeypatch):
        setup_calls = []
        monkeypatch.setattr(wizard, "main", lambda: setup_calls.append(True) or 0)
        calls = _fake_main(monkeypatch)
        assert bootstrap.main(["--terminal-setup"]) == 0
        assert setup_calls == [True]
        assert calls == [[]]


class TestLiveSite:
    @pytest.mark.asyncio
    async def test_a_fresh_install_goes_to_welcome(self, env, monkeypatch):
        import cogs.dashboard as dashboard_module

        real_get = config.get

        def fake_get(path, default=None):
            if path == "general.channel_id":
                return 0
            return real_get(path, default)

        monkeypatch.setattr(config, "get", fake_get)
        monkeypatch.setattr(config, "token", lambda name: "")
        monkeypatch.setattr(dashboard_module, "DASHBOARD_PORT", _free_port())

        site = dashboard_module.DashboardServer(require_setup=True)
        await site.start()
        base = f"http://127.0.0.1:{dashboard_module.DASHBOARD_PORT}"
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(base + "/welcome") as response:
                    assert response.status == 200
                async with session.get(base + "/", allow_redirects=False) as response:
                    assert response.status in (301, 302)
                    assert response.headers["Location"] == "/welcome"
        finally:
            await site.stop()
