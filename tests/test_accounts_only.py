"""Tests for accounts.json as the only account store.

Wiki-free contract: a welcome save creates the primary profile.  The
Accounts page lists that profile.  Legacy `.env` account values seed the
profile once.  A cleared field stays cleared.
"""

import json

import pytest

import cogs.secrets as secret_store
import webui.accounts as accounts_page
from core import account

TOKEN = "T" * 60
OTHER_TOKEN = "U" * 60
CHANNEL = "987654321098765432"


@pytest.fixture
def store_env(tmp_path, monkeypatch):
    """Point secrets at a temp `.env` and a clean environment."""
    env_file = tmp_path / ".env"
    env_file.write_text("", encoding="utf-8")
    monkeypatch.setattr(secret_store, "env_path", lambda: env_file)
    monkeypatch.delenv("TOKEN", raising=False)
    monkeypatch.delenv("CHANNEL_ID", raising=False)
    monkeypatch.delenv("PRAY_TOKEN", raising=False)
    monkeypatch.delenv("OCR_SPACE_API_KEY", raising=False)
    return env_file


def test_welcome_save_writes_profile_not_env_file(store_env):
    secret_store.set_value("TOKEN", TOKEN)
    secret_store.set_value("CHANNEL_ID", CHANNEL)
    secret_store.set_value("PRAY_TOKEN", "pray-123")

    profiles = account.load()
    assert [profile.name for profile in profiles] == ["primary"]
    assert profiles[0].token == TOKEN
    assert profiles[0].channel_id == int(CHANNEL)
    assert profiles[0].pray_token == "pray-123"
    assert profiles[0].dashboard_port == 8080
    assert "TOKEN=" not in store_env.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_saved_account_appears_in_accounts_tab(store_env):
    secret_store.set_value("TOKEN", TOKEN)
    secret_store.set_value("CHANNEL_ID", CHANNEL)

    response = await accounts_page.handle_list(None, None)
    body = json.loads(response.text)

    assert [item["name"] for item in body["profiles"]] == ["primary"]
    assert body["profiles"][0]["token"] == "set"
    assert body["profiles"][0]["channel_id"] == CHANNEL
    assert TOKEN not in response.text


def test_partial_wizard_saves_build_one_profile(store_env):
    secret_store.set_value("TOKEN", TOKEN)
    assert [item.name for item in account.load()] == ["primary"]

    secret_store.set_value("CHANNEL_ID", CHANNEL)

    profiles = account.load()
    assert len(profiles) == 1
    assert profiles[0].token == TOKEN
    assert profiles[0].channel_id == int(CHANNEL)


def test_legacy_env_values_seed_once(store_env, monkeypatch):
    store_env.write_text(
        f"TOKEN={TOKEN}\nCHANNEL_ID={CHANNEL}\nPRAY_TOKEN=legacy-pray\n",
        encoding="utf-8",
    )

    assert secret_store.seed_primary_from_legacy() is True
    assert secret_store.seed_primary_from_legacy() is False

    values = account.primary_values()
    assert values["TOKEN"] == TOKEN
    assert values["CHANNEL_ID"] == CHANNEL
    assert values["PRAY_TOKEN"] == "legacy-pray"


def test_placeholder_env_values_do_not_seed(store_env):
    store_env.write_text(
        "TOKEN=your-discord-user-token\nCHANNEL_ID=123456789012345678\n",
        encoding="utf-8",
    )

    assert secret_store.seed_primary_from_legacy() is False
    assert account.load() == []


def test_cleared_field_stays_cleared(store_env):
    secret_store.set_value("TOKEN", TOKEN)
    secret_store.set_value("CHANNEL_ID", CHANNEL)
    store_env.write_text(f"TOKEN={OTHER_TOKEN}\n", encoding="utf-8")

    secret_store.clear_value("TOKEN")

    assert account.primary_values()["TOKEN"] == ""
    assert secret_store.status()["TOKEN"] == "unset"
    assert secret_store.effective_values()["TOKEN"] == ""


def test_duplicate_channel_is_refused(store_env):
    other = account.Profile(
        name="other",
        token=OTHER_TOKEN,
        channel_id=int(CHANNEL),
        dashboard_port=18081,
    )
    primary = account.Profile(
        name="primary",
        token=TOKEN,
        channel_id=111,
        dashboard_port=18082,
    )
    account.save([other, primary])

    with pytest.raises(ValueError, match="already used"):
        secret_store.set_value("CHANNEL_ID", CHANNEL)


def test_env_for_sets_the_pray_token():
    profile = account.Profile(
        name="primary",
        token=TOKEN,
        channel_id=int(CHANNEL),
        pray_token="pray-123",
    )

    env = account.env_for(profile, base={})

    assert env["TOKEN"] == TOKEN
    assert env["CHANNEL_ID"] == CHANNEL
    assert env["PRAY_TOKEN"] == "pray-123"
    assert "OCR_SPACE_API_KEY" not in env


def test_env_for_drops_the_inherited_ocr_key():
    profile = account.Profile(name="primary", token=TOKEN)

    env = account.env_for(profile, base={"OCR_SPACE_API_KEY": "parent-key"})

    assert "OCR_SPACE_API_KEY" not in env


def test_selected_values_are_authoritative():
    assert account.selected_values() is None

    account.save([account.Profile(name="primary", token=TOKEN)])

    values = account.selected_values()
    assert values is not None
    assert values["TOKEN"] == TOKEN
    assert values["CHANNEL_ID"] == ""


def test_select_profile_prefers_env_then_primary(monkeypatch):
    disabled = account.Profile(name="alpha", enabled=False)
    primary = account.Profile(name="primary")
    enabled = account.Profile(name="zeta", enabled=True)

    monkeypatch.setenv("OWO_ACCOUNT_NAME", "zeta")
    selected = account.select_profile([disabled, enabled, primary])
    assert selected.name == "zeta"

    monkeypatch.delenv("OWO_ACCOUNT_NAME", raising=False)
    assert account.select_profile([disabled, enabled, primary]).name == "primary"
    assert account.select_profile([disabled, enabled]).name == "zeta"
    assert account.select_profile([disabled]).name == "alpha"
    assert account.select_profile([]) is None
