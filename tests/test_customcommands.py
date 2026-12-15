"""Tests for P11: custom timed commands and their web API."""

import json
import logging
import sys
import types
from unittest import mock

import pytest

from cogs.customcommands import (
    MAX_ENTRIES,
    MAX_ENTRIES_JSON,
    CustomCommands,
    entries_to_json,
    parse_entries,
    parse_entries_with_warnings,
    pick_extra,
    validate_entries,
)
from core import config, shared_state

ENTRY = {
    "command": "w zoo",
    "interval_secs": 60,
    "jitter_secs": 0,
    "enabled": True,
}


class FakeRequest:
    """Minimal aiohttp request for a direct handler call."""

    def __init__(self, payload):
        self.payload = payload

    async def json(self):
        return self.payload


@pytest.fixture
def settings(monkeypatch):
    """Patch config.get with an in-memory map."""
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
def fake_main(monkeypatch):
    """Install a fake main module with an AsyncMock send."""
    module = types.ModuleType("main")
    module.CAPTCHA_HOLD = False
    module.RUN_PAUSED = False
    module.send = mock.AsyncMock()
    monkeypatch.setitem(sys.modules, "main", module)
    return module


@pytest.fixture
def applied(monkeypatch):
    """Record config.apply_patch calls instead of writing settings."""
    calls = []

    def fake_apply(patch):
        calls.append(patch)
        return list(patch)

    monkeypatch.setattr(config, "apply_patch", fake_apply)
    return calls


@pytest.fixture(autouse=True)
def reset_instance(monkeypatch):
    """Keep the module-level cog pointer from leaking between tests."""
    import cogs.customcommands as module

    monkeypatch.setattr(module, "_instance", None)


@pytest.fixture(autouse=True)
def clean_events():
    shared_state._state.events.clear()
    shared_state._state.activity_log.clear()
    yield
    shared_state._state.events.clear()
    shared_state._state.activity_log.clear()


@pytest.fixture
def cog():
    return CustomCommands(bot=None)


def _set_entries(settings, *entries):
    settings["custom_commands.entries"] = entries_to_json(list(entries))




@pytest.mark.asyncio
async def test_disabled_sends_nothing(settings, fake_main, cog, monkeypatch):
    settings["custom_commands.enabled"] = False
    _set_entries(settings, ENTRY)
    monkeypatch.setattr(cog, "_now", lambda: 1000.0)
    cog.mark_sent(ENTRY, 0.0)

    await cog.tick(mock.sentinel.channel)

    fake_main.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_dry_run_logs_and_sends_nothing(
    settings, fake_main, cog, monkeypatch, caplog
):
    settings["custom_commands.dry_run"] = True
    _set_entries(settings, ENTRY)
    monkeypatch.setattr(cog, "_now", lambda: 1000.0)
    cog.mark_sent(ENTRY, 0.0)

    with caplog.at_level(logging.INFO, logger="cogs.customcommands"):
        await cog.tick(mock.sentinel.channel)

    fake_main.send.assert_not_awaited()
    assert "[custom-commands] would send: w zoo" in caplog.text
    assert any(
        "would send: w zoo" in event.text
        for event in shared_state._state.events
    )


@pytest.mark.asyncio
async def test_due_entry_sends_once_per_interval(
    settings, fake_main, cog, monkeypatch
):
    _set_entries(settings, ENTRY)
    monkeypatch.setattr(cog, "_now", lambda: 1000.0)
    cog.mark_sent(ENTRY, 0.0)
    channel = mock.sentinel.channel

    await cog.tick(channel)

    fake_main.send.assert_awaited_once_with(channel, "w zoo")
    assert cog.due_entries(1059.0) == []
    assert [entry["command"] for entry in cog.due_entries(1060.0)] == [
        "w zoo"
    ]


@pytest.mark.asyncio
async def test_max_per_cycle_caps_sends(settings, fake_main, cog, monkeypatch):
    entries = [
        {
            "command": f"w test{index}",
            "interval_secs": 60,
            "jitter_secs": 0,
            "enabled": True,
        }
        for index in range(3)
    ]
    settings["custom_commands.max_per_cycle"] = 2
    _set_entries(settings, *entries)
    monkeypatch.setattr(cog, "_now", lambda: 1000.0)
    for entry in entries:
        cog.mark_sent(entry, 0.0)

    await cog.tick(mock.sentinel.channel)

    assert fake_main.send.await_count == 2
    sent = [call.args[1] for call in fake_main.send.await_args_list]
    assert sent == ["w test0", "w test1"]


@pytest.mark.asyncio
async def test_two_rows_with_one_command_keep_separate_slots(
    settings, fake_main, cog, monkeypatch
):
    """Two rows may carry the same text, so each row owns its own due time."""
    first = dict(ENTRY, interval_secs=60)
    second = dict(ENTRY, interval_secs=600)
    _set_entries(settings, first, second)
    monkeypatch.setattr(cog, "_now", lambda: 1000.0)

    due = cog.due_entries(1000.0)
    assert due == []
    due = cog.due_entries(1000.0 + 60)
    assert len(due) == 1
    cog.mark_sent(due[0], 1000.0 + 60)

    assert [entry["command"] for entry in cog.due_entries(1000.0 + 70)] == []
    dues = sorted(cog._next_due.values())
    assert dues == [1000.0 + 120, 1000.0 + 600]
    assert len(cog._next_due) == 2


@pytest.mark.asyncio
async def test_captcha_hold_blocks_every_send(
    settings, fake_main, cog, monkeypatch
):
    fake_main.CAPTCHA_HOLD = True
    _set_entries(settings, ENTRY)
    monkeypatch.setattr(cog, "_now", lambda: 1000.0)
    cog.mark_sent(ENTRY, 0.0)

    await cog.tick(mock.sentinel.channel)

    fake_main.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_pause_blocks_every_send(settings, fake_main, cog, monkeypatch):
    fake_main.RUN_PAUSED = True
    _set_entries(settings, ENTRY)
    monkeypatch.setattr(cog, "_now", lambda: 1000.0)
    cog.mark_sent(ENTRY, 0.0)

    await cog.tick(mock.sentinel.channel)

    fake_main.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_send_failure_keeps_entry_due(
    settings, fake_main, cog, monkeypatch
):
    fake_main.send.side_effect = RuntimeError("network down")
    _set_entries(settings, ENTRY)
    monkeypatch.setattr(cog, "_now", lambda: 1000.0)
    cog.mark_sent(ENTRY, 0.0)

    await cog.tick(mock.sentinel.channel)

    fake_main.send.assert_awaited_once()
    assert [entry["command"] for entry in cog.due_entries(1000.0)] == [
        "w zoo"
    ]


def test_new_entry_seeds_from_now(settings, cog):
    _set_entries(settings, ENTRY)

    assert cog.due_entries(100.0) == []
    assert cog.next_due(100.0)[0]["in_secs"] == 60


def test_pick_extra_returns_one_item(settings):
    assert pick_extra(["w a", "w b"]) in {"w a", "w b"}
    assert pick_extra([]) is None














def test_json_limit_holds_the_longest_advertised_list():
    """MAX_ENTRIES rows at the longest allowed command fit both limits."""
    entries = [
        {
            "command": "w " + "a" * 197,
            "interval_secs": 86400,
            "jitter_secs": 3600,
            "enabled": True,
        }
        for _ in range(MAX_ENTRIES)
    ]
    text = entries_to_json(validate_entries(entries))

    assert len(text) <= MAX_ENTRIES_JSON
    assert len(json.dumps(json.loads(text))) <= 20000












def test_parse_entries_drops_malformed_items():
    raw = json.dumps([
        ENTRY,
        {"command": "", "interval_secs": 60},
        {"command": "!bad", "interval_secs": 60},
        {"command": "w ok", "interval_secs": "soon"},
        "not an object",
    ])

    entries = parse_entries(raw)

    assert [entry["command"] for entry in entries] == ["w zoo"]


def test_parse_entries_counts_dropped_and_clamped():
    raw = json.dumps([
        ENTRY,
        {"command": "", "interval_secs": 60},
        {"command": "!bad", "interval_secs": 60},
        {"command": "w ok", "interval_secs": "soon"},
        "not an object",
        {"command": "w low", "interval_secs": 1, "jitter_secs": 99999},
    ])

    entries, warnings = parse_entries_with_warnings(raw)

    assert [entry["command"] for entry in entries] == ["w zoo", "w low"]
    assert warnings == 6




def test_reorder_keeps_schedule_by_command_interval_jitter(settings, cog):
    first = dict(ENTRY, interval_secs=60)
    second = dict(ENTRY, interval_secs=600)
    _set_entries(settings, first, second)
    assert cog.due_entries(1000.0) == []

    _set_entries(settings, second, first)

    assert cog.due_entries(1059.0) == []
    due = cog.due_entries(1060.0)
    assert len(due) == 1
    assert due[0]["interval_secs"] == 60
    assert sorted(cog._next_due.values()) == [1060.0, 1600.0]


def test_old_index_keys_migrate_after_reorder(settings, cog):
    first = dict(ENTRY, interval_secs=60)
    second = dict(ENTRY, interval_secs=600)
    _set_entries(settings, second, first)
    cog._next_due["0|w zoo"] = 1060.0
    cog._next_due["1|w zoo"] = 1600.0

    assert cog.due_entries(1059.0) == []
    due = cog.due_entries(1060.0)

    assert len(due) == 1
    assert due[0]["interval_secs"] == 60
    assert sorted(cog._next_due.values()) == [1060.0, 1600.0]


def test_parse_entries_clamps_numbers():
    raw = json.dumps([
        {"command": "w low", "interval_secs": 1, "jitter_secs": 99999},
    ])

    entry = parse_entries(raw)[0]

    assert entry["interval_secs"] == 30
    assert entry["jitter_secs"] == 3600


def test_validate_entries_rejects_long_command():
    with pytest.raises(ValueError, match="under 200"):
        validate_entries([dict(ENTRY, command="w " + "a" * 200)])


def test_validate_entries_rejects_bad_jitter():
    with pytest.raises(ValueError, match="jitter_secs"):
        validate_entries([dict(ENTRY, jitter_secs=3601)])
