"""Tests for the cycle path config caches.

The custom commands cog parses the stored entries on due checks.
The gambling cog builds one settings dict on each settings read.
These tests pin the cache count and the values after one edit.
"""

import json
import time

import pytest

import cogs.customcommands as cc_module
import cogs.gambling as gambling_module
from cogs.customcommands import CustomCommands, entries_to_json
from cogs.gambling import Gambling
from cogs.level import LevelGrind
from core import config

ENTRY = {
    "command": "w zoo",
    "interval_secs": 60,
    "jitter_secs": 0,
    "enabled": True,
}
ENTRY2 = {
    "command": "w hunt",
    "interval_secs": 600,
    "jitter_secs": 0,
    "enabled": True,
}


@pytest.fixture(autouse=True)
def reset_instances(monkeypatch):
    """Keep the module level cog pointers from leaking between tests."""
    monkeypatch.setattr(cc_module, "_instance", None)
    monkeypatch.setattr(gambling_module, "_instance", None)


@pytest.fixture
def cc_values(monkeypatch):
    """Patch config.get with one in-memory custom commands map."""
    values = {
        "custom_commands.enabled": True,
        "custom_commands.dry_run": False,
        "custom_commands.shuffle_extra": False,
        "custom_commands.entries": "[]",
        "custom_commands.max_per_cycle": 2,
    }

    def fake_get(path, default=None):
        return values.get(path, default)

    monkeypatch.setattr(config, "get", fake_get)
    return values


@pytest.fixture
def parse_calls(monkeypatch):
    """Count calls to the entry parser in the custom commands module."""
    original = cc_module.parse_entries_with_warnings
    calls = []

    def counting(raw):
        calls.append(raw)
        return original(raw)

    monkeypatch.setattr(cc_module, "parse_entries_with_warnings", counting)
    return calls


@pytest.fixture
def gambling_values(monkeypatch):
    """Patch config.get with one in-memory gambling map."""
    values = {
        "gambling.enabled": True,
        "gambling.dry_run": True,
        "gambling.game": "coinflip",
        "gambling.strategy": "flat",
        "gambling.base_bet": 100,
        "gambling.max_bet": 1000,
        "gambling.martingale_multiplier": 2.0,
        "gambling.stop_loss": 5000,
        "gambling.take_profit": 10000,
        "gambling.daily_loss_limit": 20000,
        "gambling.cooldown_secs": 120,
    }

    def fake_get(path, default=None):
        return values.get(path, default)

    monkeypatch.setattr(config, "get", fake_get)
    return values


def test_due_and_next_due_parse_once_for_same_raw(cc_values, parse_calls):
    """Due checks and next due reads share one parse for one raw value."""
    cc_values["custom_commands.entries"] = entries_to_json([ENTRY, ENTRY2])
    cog = CustomCommands(bot=None)

    assert cog.due_entries(1000.0) == []
    due_next = cog.next_due(1000.0)
    state = cog.state(1000.0)

    assert [item["command"] for item in due_next] == ["w zoo", "w hunt"]
    assert [e["command"] for e in state["entries"]] == ["w zoo", "w hunt"]
    assert [e["command"] for e in cog.due_entries(1060.0)] == ["w zoo"]
    assert parse_calls == [cc_values["custom_commands.entries"]]


def test_changed_raw_reparses_and_keeps_new_order(cc_values, parse_calls):
    """A changed raw string triggers one new parse with the new order."""
    cog = CustomCommands(bot=None)
    cc_values["custom_commands.entries"] = entries_to_json([ENTRY, ENTRY2])
    assert cog.due_entries(1000.0) == []

    cc_values["custom_commands.entries"] = entries_to_json([ENTRY2, ENTRY])
    assert cog.due_entries(1059.0) == []
    due = cog.due_entries(1060.0)

    assert [e["command"] for e in due] == ["w zoo"]
    assert due[0]["interval_secs"] == 60
    assert [e["command"] for e in cog.state(1060.0)["entries"]] == [
        "w hunt",
        "w zoo",
    ]
    assert len(parse_calls) == 2


def test_cache_hit_keeps_the_warnings_count(cc_values, parse_calls):
    """A cache hit reports the warnings count from the first parse."""
    cc_values["custom_commands.entries"] = json.dumps([
        ENTRY,
        {"command": "", "interval_secs": 60},
        {"command": "w low", "interval_secs": 1, "jitter_secs": 99999},
    ])
    cog = CustomCommands(bot=None)

    assert cog.state(1000.0)["warnings"] == 3
    assert cog.state(1000.0)["warnings"] == 3
    assert cog.warnings() == 3
    assert len(parse_calls) == 1


def test_caller_mutation_does_not_change_cached_entries(cc_values, parse_calls):
    """The cog returns copies.  One caller change stays in that copy."""
    cc_values["custom_commands.entries"] = entries_to_json([ENTRY])
    cog = CustomCommands(bot=None)
    assert cog.due_entries(1000.0) == []

    due = cog.due_entries(1060.0)
    due[0]["command"] = "w changed"
    due[0]["interval_secs"] = 9999

    assert cog.next_due(1000.0)[0]["command"] == "w zoo"
    assert cog.due_entries(1060.0)[0]["command"] == "w zoo"
    assert len(parse_calls) == 1


def test_list_raw_value_also_uses_the_cache(cc_values, parse_calls):
    """Config can return a list.  One list value parses one time."""
    cc_values["custom_commands.entries"] = [dict(ENTRY)]
    cog = CustomCommands(bot=None)

    assert cog.due_entries(1000.0) == []
    assert cog.next_due(1000.0)[0]["in_secs"] == 60
    assert len(parse_calls) == 1


def test_gambling_settings_cache_expires_after_five_seconds(
    gambling_values, monkeypatch
):
    """One tick path build serves reads for at most five seconds."""
    builds = []
    original = gambling_module.read_settings

    def counting():
        builds.append(1)
        return original()

    monkeypatch.setattr(gambling_module, "read_settings", counting)
    clock = [1000.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    cog = Gambling(bot=None)

    first = cog.settings()
    assert first["game"] == "coinflip"
    assert first["base_bet"] == 100
    assert len(builds) == 1

    gambling_values["gambling.base_bet"] = 250
    clock[0] = 1004.0
    second = cog.settings()
    assert second["base_bet"] == 100
    assert len(builds) == 1

    second["base_bet"] = 999
    assert cog.settings()["base_bet"] == 100
    assert len(builds) == 1

    clock[0] = 1005.1
    third = cog.settings()
    assert third["base_bet"] == 250
    assert third["game"] == "coinflip"
    assert len(builds) == 2


def test_level_settings_read_config_on_each_call(monkeypatch):
    """Level tick reads its settings once.  No cache sits on that path."""
    values = {
        "level.enabled": True,
        "level.min_gap_secs": 90,
        "level.jitter_secs": 30,
        "level.max_lines": 50,
    }

    def fake_get(path, default=None):
        return values.get(path, default)

    monkeypatch.setattr(config, "get", fake_get)
    cog = LevelGrind(bot=None)

    assert cog._settings()["min_gap_secs"] == 90
    values["level.min_gap_secs"] = 30
    values["level.enabled"] = False
    changed = cog._settings()
    assert changed["min_gap_secs"] == 30
    assert changed["enabled"] is False
