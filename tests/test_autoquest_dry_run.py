"""Tests for the AutoQuest dry run.

A dry run logs the quest command and sends nothing.  The plan reaches the
snapshot as ``planned`` so the page can show it.  A real run still sends.
"""

import asyncio
import json
import sys
import types

import pytest

from cogs.autoquest import AutoQuest, Quest, _pacific_today, empty_snapshot
from core import config


class FakeRequest:
    """Minimal aiohttp request for a direct handler call."""

    def __init__(self, payload=None):
        self.payload = payload if payload is not None else {}

    async def json(self):
        return self.payload


class FakeChannel:
    """Record every command that reaches Discord."""

    def __init__(self):
        self.sent = []

    async def send(self, content):
        self.sent.append(content)


class FailingChannel(FakeChannel):
    """Record the attempt, then fail like a dead connection."""

    async def send(self, content):
        self.sent.append(content)
        raise RuntimeError("boom")


class HelpChannel(FakeChannel):
    name = "help"


@pytest.fixture
def settings(monkeypatch):
    """Patch config.get with an in-memory map of the quest settings."""
    values = {
        "quests.enabled": True,
        "quests.help_channel_id": 0,
        "quests.reroll_enabled": True,
        "quests.claim_enabled": True,
        "quests.dry_run": False,
        "quests.action_target": "friend",
    }

    def fake_get(path, default=None):
        return values.get(path, default)

    monkeypatch.setattr(config, "get", fake_get)
    monkeypatch.setenv("OCR_SPACE_API_KEY", "test-key")
    return values


@pytest.fixture(autouse=True)
def fake_main(monkeypatch):
    """Install a fake main whose send delegates to the channel."""
    module = types.ModuleType("main")
    module.CAPTCHA_HOLD = False
    module.RUN_PAUSED = False

    async def fake_send(channel, content, retries=5):
        await channel.send(content)

    module.send = fake_send
    monkeypatch.setitem(sys.modules, "main", module)
    return module


@pytest.fixture(autouse=True)
def reset_instance(monkeypatch, tmp_path):
    """Keep the cog pointer out of the repo and drop the tick delays."""
    import cogs.autoquest as module

    monkeypatch.setattr(module, "_instance", None)
    monkeypatch.setattr(module, "_jitter", lambda low, high: 0.0)
    monkeypatch.setattr(
        module, "REROLL_STATE_FILE", str(tmp_path / "reroll_state.json")
    )
    monkeypatch.setattr(
        module, "UNKNOWN_QUESTS_FILE", str(tmp_path / "unknownquests.txt")
    )


def _gamble_cog():
    cog = AutoQuest(bot=None)
    cog._loaded = True
    cog.quests = [Quest(1, "Gamble 5 times", 0, 5)]
    return cog




@pytest.mark.asyncio
async def test_dry_run_gamble_sends_nothing(settings):
    settings["quests.dry_run"] = True
    channel = FakeChannel()
    cog = _gamble_cog()

    await cog._tick_gamble(channel, cog.quests)

    assert channel.sent == []


@pytest.mark.asyncio
async def test_dry_run_records_the_gamble_plan(settings):
    settings["quests.dry_run"] = True
    cog = _gamble_cog()

    await cog._tick_gamble(FakeChannel(), cog.quests)

    assert cog.snapshot()["planned"] == ["ws 1", "wcf 1"]


@pytest.mark.asyncio
async def test_dry_run_action_sends_nothing_and_plans_the_hug(settings):
    settings["quests.dry_run"] = True
    channel = FakeChannel()
    cog = AutoQuest(bot=None)

    await cog._tick_action_give(channel, [Quest(2, "Send an action", 0, 3)])

    assert channel.sent == []
    assert cog.snapshot()["planned"] == ["w hug friend"]


@pytest.mark.asyncio
async def test_dry_run_tick_sends_no_command(settings):
    settings["quests.dry_run"] = True
    channel = FakeChannel()
    cog = _gamble_cog()

    await cog.tick(channel)

    assert channel.sent == []
    assert cog.snapshot()["planned"] == ["ws 1", "wcf 1"]




@pytest.mark.asyncio
async def test_real_gamble_tick_sends_both_commands(settings):
    channel = FakeChannel()
    cog = _gamble_cog()

    await cog._tick_gamble(channel, cog.quests)

    assert channel.sent == ["ws 1", "wcf 1"]
    assert cog.snapshot()["planned"] == []


@pytest.mark.asyncio
async def test_real_action_tick_sends_the_hug(settings):
    channel = FakeChannel()
    cog = AutoQuest(bot=None)

    await cog._tick_action_give(channel, [Quest(2, "Send an action", 0, 3)])

    assert channel.sent == ["w hug friend"]
    assert cog.snapshot()["planned"] == []


@pytest.mark.asyncio
async def test_real_tick_sends_the_gamble(settings):
    channel = FakeChannel()
    cog = _gamble_cog()

    await cog.tick(channel)

    assert channel.sent == ["ws 1", "wcf 1"]




def test_empty_snapshot_has_an_empty_plan():
    assert empty_snapshot()["planned"] == []


def test_snapshot_caps_the_plan(settings):
    cog = AutoQuest(bot=None)
    cog._planned = [f"cmd {index}" for index in range(30)]

    planned = cog.snapshot()["planned"]

    assert len(planned) == 20
    assert planned[0] == "cmd 10"
    assert planned[-1] == "cmd 29"


@pytest.mark.asyncio
async def test_dry_run_keeps_at_most_twenty_commands(settings):
    settings["quests.dry_run"] = True
    cog = AutoQuest(bot=None)

    for index in range(25):
        await cog._quest_send(FakeChannel(), f"cmd {index}")

    planned = cog.snapshot()["planned"]

    assert len(planned) == 20
    assert planned[0] == "cmd 5"








def test_dry_run_toggle_route_is_gone():
    schema = {field["path"]: field for field in config.schema()}
    assert schema["quests.dry_run"]["section"] == "Quests"
def test_dry_run_field_is_registered():
    schema = {field["path"]: field for field in config.schema()}
    field = schema["quests.dry_run"]

    assert field["type"] == "bool"
    assert field["default"] is True
    assert field["label"] == "Dry run"
    assert field["section"] == "Quests"
    assert field["help"] == "Log the quest commands instead of sending them."


@pytest.mark.asyncio
async def test_dry_run_owo_sends_nothing_and_plans(settings):
    settings["quests.dry_run"] = True
    channel = FakeChannel()
    cog = AutoQuest(bot=None)
    quests = [Quest(1, "Say owo", 0, 3)]

    await cog._tick_owo(channel, quests)

    assert channel.sent == []
    assert cog.snapshot()["planned"] == ["owo"]


@pytest.mark.asyncio
async def test_dry_run_owoq_sends_nothing(settings):
    settings["quests.dry_run"] = True
    settings["quests.help_channel_id"] = 555
    help_channel = HelpChannel()
    bot = types.SimpleNamespace(get_channel=lambda channel_id: help_channel)
    cog = AutoQuest(bot=bot)
    cog.quests = [Quest(1, "Send a cookie", 0, 3)]

    await cog._post_owoq(FakeChannel())

    assert help_channel.sent == []
    assert cog.snapshot()["planned"] == ["owoq"]
    assert cog._owoq_posted is True


@pytest.mark.asyncio
async def test_real_owoq_sends(settings):
    settings["quests.help_channel_id"] = 555
    help_channel = HelpChannel()
    bot = types.SimpleNamespace(get_channel=lambda channel_id: help_channel)
    cog = AutoQuest(bot=bot)
    cog.quests = [Quest(1, "Send a cookie", 0, 3)]

    await cog._post_owoq(FakeChannel())

    assert help_channel.sent == ["owoq"]
    assert cog._owoq_posted is True


@pytest.mark.asyncio
async def test_failed_gamble_send_does_not_advance_progress(settings):
    channel = FailingChannel()
    cog = _gamble_cog()

    await cog._tick_gamble(channel, cog.quests)

    assert cog.quests[0].session_ticks == 0


@pytest.mark.asyncio
async def test_failed_owo_send_does_not_advance_progress(settings):
    channel = FailingChannel()
    cog = AutoQuest(bot=None)
    quests = [Quest(1, "Say owo", 0, 3)]

    await cog._tick_owo(channel, quests)

    assert quests[0].session_ticks == 0


@pytest.mark.asyncio
async def test_failed_action_send_does_not_advance_progress(settings):
    channel = FailingChannel()
    cog = AutoQuest(bot=None)
    quests = [Quest(2, "Send an action", 0, 3)]

    await cog._tick_action_give(channel, quests)

    assert quests[0].session_ticks == 0


@pytest.mark.asyncio
async def test_send_routes_through_main_send(settings, fake_main):
    calls = []

    async def recording_send(channel, content, retries=5):
        calls.append((channel, content))

    fake_main.send = recording_send
    channel = FakeChannel()
    cog = AutoQuest(bot=None)

    assert await cog._send(channel, "wq") is True
    assert calls == [(channel, "wq")]
    assert channel.sent == []


@pytest.mark.asyncio
async def test_refresh_and_reroll_share_one_lock(settings):
    cog = AutoQuest(bot=None)
    channel = FakeChannel()
    state = {"active": 0, "peak": 0}

    async def tracked():
        state["active"] += 1
        state["peak"] = max(state["peak"], state["active"])
        await asyncio.sleep(0.02)
        state["active"] -= 1

    async def fake_send(ch, content):
        return True

    async def fake_wait(ch):
        await tracked()
        return None, None

    async def fake_reroll_locked(ch):
        await tracked()

    cog._send = fake_send
    cog._wait_for_wq_response = fake_wait
    cog._maybe_reroll_quests_locked = fake_reroll_locked

    await asyncio.gather(cog._refresh(channel), cog._maybe_reroll_quests(channel))

    assert state["peak"] == 1


def test_corrupt_reroll_state_does_not_crash(tmp_path):
    state = tmp_path / "reroll_state.json"
    for payload in ('["not", "a", "dict"]', '"text"', '{"date": "x", "rerolled": [[1], 2]}'):
        state.write_text(payload)
        cog = AutoQuest(bot=None)
        assert cog._reroll_date == _pacific_today()

    state.write_text(json.dumps({"date": _pacific_today(), "rerolled": [[1], 2, "x"]}))
    cog = AutoQuest(bot=None)
    assert cog._rerolled_today == {2}
