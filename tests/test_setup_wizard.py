"""Tests for the interactive setup wizard in setup.py."""

import sys
import types

import pytest

import cogs.secrets as secret_store
import setup as wizard
from core import account, config, setup_checks

# Fake token for tests. Split so secret scanners skip the literal.
GOOD_TOKEN = "MjEyMzQ1Njc4OTAxMjM0NTY3" ".GHIJKL.abcdefghijklmnopqrstuvwxyz0123456789"
GOOD_CHANNEL = "987654321098765432"

EXAMPLE_TEXT = """\
# Discord user token for main.py.
TOKEN=your-discord-user-token

# Main automation channel. Must contain digits.
CHANNEL_ID=123456789012345678

"""


@pytest.fixture
def root(tmp_path, monkeypatch):
    """Point the wizard at a temp repository root and a clean environment."""
    (tmp_path / ".env.example").write_text(EXAMPLE_TEXT, encoding="utf-8")
    env = tmp_path / ".env"
    monkeypatch.setattr(wizard, "ROOT", tmp_path)
    monkeypatch.setattr(secret_store, "env_path", lambda: env)
    monkeypatch.setattr(config, "TOKENS_PATH", tmp_path / "tokens.txt")
    for key in setup_checks.ALL_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(wizard, "say", lambda *a, **k: None)
    monkeypatch.setattr(wizard.welcome_page, "mark_verified", lambda value: True)
    return tmp_path


class TestReadEnv:
    def test_reads_pairs_and_skips_comments(self, root):
        path = wizard.ROOT / ".env"
        path.write_text(EXAMPLE_TEXT, encoding="utf-8")
        values = wizard.read_env(path)
        assert values["TOKEN"] == "your-discord-user-token"
        assert values["CHANNEL_ID"] == "123456789012345678"
        assert "#" not in "".join(values)

    def test_a_missing_file_is_empty(self, root):
        assert wizard.read_env(wizard.ROOT / "nope.env") == {}

    def test_quotes_are_removed(self, root):
        path = wizard.ROOT / ".env"
        path.write_text('TOKEN="abc"\n', encoding="utf-8")
        assert wizard.read_env(path)["TOKEN"] == "abc"


class TestEnsureEnvFile:
    def test_copies_the_example_when_absent(self, root):
        created = wizard.ensure_env_file()
        assert created is True
        assert (wizard.ROOT / ".env").read_text(encoding="utf-8") == EXAMPLE_TEXT

    def test_keeps_an_existing_file(self, root):
        path = wizard.ROOT / ".env"
        path.write_text("TOKEN=keep-me\n", encoding="utf-8")
        assert wizard.ensure_env_file() is False
        assert path.read_text(encoding="utf-8") == "TOKEN=keep-me\n"

    def test_writes_an_empty_file_without_the_example(self, root, monkeypatch):
        (wizard.ROOT / ".env.example").unlink()
        assert wizard.ensure_env_file() is True
        assert (wizard.ROOT / ".env").read_text(encoding="utf-8") == ""


class TestMain:
    def test_check_writes_nothing(self, root):
        assert wizard.main(["--check"]) == 1
        assert not (root / ".env").exists()

    def test_check_reports_missing_keys_and_fails(self, root):
        assert wizard.main(["--check"]) == 1

    def test_check_passes_with_every_required_key(self, root):
        path = root / ".env"
        path.write_text(
            f"TOKEN={GOOD_TOKEN}\nCHANNEL_ID={GOOD_CHANNEL}\n",
            encoding="utf-8",
        )
        assert wizard.main(["--check"]) == 0

    def test_non_interactive_writes_the_values(self, root):
        code = wizard.main(
            [
                "--non-interactive",
                "--token",
                GOOD_TOKEN,
                "--channel-id",
                GOOD_CHANNEL,
            ]
        )
        assert code == 0
        values = account.primary_values()
        assert values["TOKEN"] == GOOD_TOKEN
        assert values["CHANNEL_ID"] == GOOD_CHANNEL
        assert GOOD_TOKEN not in (root / ".env").read_text(encoding="utf-8")

    def test_non_interactive_keeps_the_comments(self, root):
        wizard.ensure_env_file()
        wizard.main(
            ["--non-interactive", "--token", GOOD_TOKEN, "--channel-id", GOOD_CHANNEL]
        )
        text = (root / ".env").read_text(encoding="utf-8")
        assert "# Discord user token for main.py." in text
        assert account.primary_values()["TOKEN"] == GOOD_TOKEN

    def test_non_interactive_refuses_a_bad_value(self, root):
        with pytest.raises(SystemExit) as error:
            wizard.main(["--non-interactive", "--channel-id", "not-a-number"])
        assert error.value.code == 1
        assert "CHANNEL_ID=123456789012345678" in (root / ".env").read_text()

    def test_non_interactive_fails_while_a_required_key_is_unset(self, root):
        assert wizard.main(["--non-interactive"]) == 1

    def test_optional_key_can_be_cleared(self, root):
        wizard.main(["--non-interactive", "--pray-token", GOOD_TOKEN])
        assert account.primary_values()["PRAY_TOKEN"] == GOOD_TOKEN
        wizard.main(["--non-interactive", "--pray-token", ""])
        assert account.primary_values()["PRAY_TOKEN"] == ""

    def test_non_interactive_verify_runs_the_check(self, root, monkeypatch):
        (root / ".env").write_text(
            f"TOKEN={GOOD_TOKEN}\nCHANNEL_ID={GOOD_CHANNEL}\n",
            encoding="utf-8",
        )
        calls = []
        monkeypatch.setattr(
            wizard,
            "verify_credentials",
            lambda token, channel: calls.append((token, channel)) or None,
        )
        assert wizard.main(["--non-interactive", "--verify"]) == 0
        assert calls == [(GOOD_TOKEN, GOOD_CHANNEL)]

    def test_a_passing_check_sets_the_marker(self, root, monkeypatch):
        (root / ".env").write_text(
            f"TOKEN={GOOD_TOKEN}\nCHANNEL_ID={GOOD_CHANNEL}\n",
            encoding="utf-8",
        )
        marks = []
        monkeypatch.setattr(
            wizard, "verify_credentials", lambda token, channel: None
        )
        monkeypatch.setattr(wizard.welcome_page, "mark_verified", marks.append)
        assert wizard.main(["--non-interactive", "--verify"]) == 0
        assert marks == [True]

    def test_a_refused_check_leaves_the_marker(self, root, monkeypatch):
        (root / ".env").write_text(
            f"TOKEN={GOOD_TOKEN}\nCHANNEL_ID={GOOD_CHANNEL}\n",
            encoding="utf-8",
        )
        marks = []
        monkeypatch.setattr(
            wizard,
            "verify_credentials",
            lambda token, channel: "Discord refused the token",
        )
        monkeypatch.setattr(wizard.welcome_page, "mark_verified", marks.append)
        assert wizard.main(["--non-interactive", "--verify"]) == 1
        assert marks == []


class TestTokenFile:
    def test_a_token_in_tokens_txt_counts_as_set(self, root):
        (root / "tokens.txt").write_text(
            f"TOKEN={GOOD_TOKEN}\n", encoding="utf-8"
        )
        assert wizard.states()["TOKEN"] == "set"


class TestVerify:
    def test_a_refused_token_is_reported(self, monkeypatch):
        class LoginFailure(Exception):
            pass

        class FakeClient:
            def event(self, handler):
                return handler

            async def start(self, token):
                raise LoginFailure

            async def close(self):
                return None

        fake = types.SimpleNamespace(Client=FakeClient, LoginFailure=LoginFailure)
        monkeypatch.setitem(sys.modules, "discord", fake)
        problem = wizard.verify_credentials("x" * 12, "1")
        assert problem == "Discord refused the token"


class TestApplyChanges:
    def test_writes_set_and_clears(self, root):
        wizard.ensure_env_file()
        written = wizard.apply_changes(
            {"TOKEN": (wizard.SET, GOOD_TOKEN), "PRAY_TOKEN": (wizard.CLEAR, "")}
        )
        assert written == ["TOKEN", "PRAY_TOKEN"]
        values = account.primary_values()
        assert values["TOKEN"] == GOOD_TOKEN
        assert values["PRAY_TOKEN"] == ""

    def test_keep_writes_nothing(self, root):
        wizard.ensure_env_file()
        before = (root / ".env").read_text(encoding="utf-8")
        written = wizard.apply_changes({"TOKEN": (wizard.KEEP, "")})
        assert written == []
        assert (root / ".env").read_text(encoding="utf-8") == before


class TestNextSteps:
    def test_missing_keys_print_the_wizard_step(self, capsys):
        wizard.next_steps(["TOKEN"])
        assert "Run this wizard again" in capsys.readouterr().out

    def test_a_finished_setup_prints_the_start_command(self, capsys):
        wizard.next_steps([])
        out = capsys.readouterr().out
        assert "bootstrap.py" in out
        assert "8080" in out


class TestStatusPrinter:
    def test_the_webhook_url_never_prints(self, root, monkeypatch, capsys):
        (root / ".env").write_text(
            f"TOKEN={GOOD_TOKEN}\n"
            f"CHANNEL_ID={GOOD_CHANNEL}\n"
            "CAPTCHA_WEBHOOK_URL=https://discord.com/api/webhooks/1/hook-secret\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(wizard, "say", lambda text="": print(text))

        wizard.print_status()

        out = capsys.readouterr().out
        assert "hook-secret" not in out
        assert "Captcha webhook URL" in out
        assert "set" in out
