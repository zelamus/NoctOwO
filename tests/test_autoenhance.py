"""Tests for P8: auto-enhance for HuntBot traits and gems."""

import asyncio
import json
import logging
import sys
import types
from unittest import mock

import pytest

from cogs.autoenhance import (
    DEFAULT_PRIORITY,
    AutoEnhance,
    decide,
    parse_huntbot,
)
from core import config, shared_state

PANEL = """\
**HuntBot**
**Level 7**
**Animal Essence - 1,234**
**Traits**
**Efficiency** 3
**Duration** 2
**Cost** 4
**Gain** 5
**Exp** 1
**Radar** 0
"""

STATE = {
    "level": 7,
    "essence": 1234,
    "traits": {
        "efficiency": 3,
        "duration": 2,
        "cost": 4,
        "gain": 5,
        "exp": 1,
        "radar": 0,
    },
}

SETTINGS = {
    "priority": list(DEFAULT_PRIORITY),
    "reserve_essence": 500,
    "max_per_run": 100,
    "max_trait_level": 20,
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
        "autoenhance.enabled": True,
        "autoenhance.dry_run": False,
        "autoenhance.reserve_essence": 500,
        "autoenhance.max_per_run": 100,
        "autoenhance.max_trait_level": 20,
        "autoenhance.cooldown_secs": 300,
        "autoenhance.priority": list(DEFAULT_PRIORITY),
        "general.channel_id": 123,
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
    import cogs.autoenhance as module

    monkeypatch.setattr(module, "_instance", None)


@pytest.fixture(autouse=True)
def clean_events():
    shared_state._state.events.clear()
    shared_state._state.activity_log.clear()
    yield
    shared_state._state.events.clear()
    shared_state._state.activity_log.clear()


@pytest.fixture
def cog(tmp_path, monkeypatch):
    import cogs.autoenhance as module

    target = str(tmp_path / "autoenhance_state.json")
    monkeypatch.setattr(module, "STATE_FILE", target)
    monkeypatch.setattr(module, "AUTOENHANCE_STATE_FILE", target)
    return AutoEnhance(bot=None)




def test_parse_huntbot_reads_the_panel():
    parsed = parse_huntbot(PANEL)

    assert parsed is not None
    assert parsed["level"] == 7
    assert parsed["essence"] == 1234
    assert parsed["traits"] == STATE["traits"]


def test_parse_huntbot_tolerates_superscript_and_emoji():
    text = (
        "**HuntBot**\n"
        "**Level \u2077**\n"
        "<:essence:123456> **Animal Essence - \u00b9,\u00b2\u00b3\u2074**\n"
        "**Gain** \u2075\n"
    )

    parsed = parse_huntbot(text)

    assert parsed["level"] == 7
    assert parsed["essence"] == 1234
    assert parsed["traits"] == {"gain": 5}


def test_parse_huntbot_returns_none_without_data():
    assert parse_huntbot("You gained 5 cowoncy and 2 lootboxes") is None
    assert parse_huntbot("") is None
    assert parse_huntbot(None) is None




def test_decide_respects_the_reserve():
    state = dict(STATE, essence=500)

    plan = decide(state, SETTINGS)

    assert plan["trait"] is None
    assert plan["amount"] == 0
    assert "reserve" in plan["reason"]


def test_decide_respects_max_per_run():
    state = dict(STATE, essence=1000, traits=dict(STATE["traits"], gain=0))
    settings = dict(
        SETTINGS, reserve_essence=0, max_per_run=40, max_trait_level=100
    )

    plan = decide(state, settings)

    assert plan["trait"] == "gain"
    assert plan["amount"] == 40


def test_decide_follows_priority_order():
    state = dict(STATE, traits=dict.fromkeys(STATE["traits"], 0))
    settings = dict(SETTINGS, priority=["radar", "gain", "cost"])

    plan = decide(state, settings)

    assert plan["trait"] == "radar"
    assert plan["amount"] == 20


def test_decide_skips_a_maxed_trait():
    state = dict(STATE, traits=dict(STATE["traits"], gain=20))
    settings = dict(SETTINGS, priority=["gain", "duration"])

    plan = decide(state, settings)

    assert plan["trait"] == "duration"
    assert plan["amount"] == 18


def test_decide_caps_the_amount_at_the_max_level():
    state = dict(STATE, traits=dict(STATE["traits"], gain=19))

    plan = decide(state, SETTINGS)

    assert plan["trait"] == "gain"
    assert plan["amount"] == 1


def test_decide_returns_no_plan_without_state():
    plan = decide(None, SETTINGS)

    assert plan["trait"] is None
    assert plan["amount"] == 0
    assert "no trait data" in plan["reason"]


def test_decide_clamps_bad_settings():
    settings = dict(
        SETTINGS, max_per_run=99999, reserve_essence=-5, max_trait_level=100
    )
    state = dict(STATE, essence=1000, traits=dict(STATE["traits"], gain=0))

    plan = decide(state, settings)

    assert plan["amount"] == 100




@pytest.mark.asyncio
async def test_disabled_tick_sends_nothing(settings, fake_main, cog):
    settings["autoenhance.enabled"] = False
    await cog.observe(PANEL)

    await cog.tick(mock.sentinel.channel)

    assert cog._task is None
    fake_main.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_pause_and_captcha_block_the_tick(settings, fake_main, cog):
    await cog.observe(PANEL)
    fake_main.RUN_PAUSED = True
    await cog.tick(mock.sentinel.channel)
    assert cog._task is None

    fake_main.RUN_PAUSED = False
    fake_main.CAPTCHA_HOLD = True
    await cog.tick(mock.sentinel.channel)
    assert cog._task is None
    fake_main.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_dry_run_does_not_send(settings, fake_main, cog, caplog):
    settings["autoenhance.dry_run"] = True
    await cog.observe(PANEL)

    with caplog.at_level(logging.INFO, logger="cogs.autoenhance"):
        await cog.tick(mock.sentinel.channel)
        await cog._task

    fake_main.send.assert_not_awaited()
    assert "[autoenhance] would send: w upgrade gain 15" in caplog.text
    assert any(
        "would send: w upgrade gain 15" in event.text
        for event in shared_state._state.events
    )


@pytest.mark.asyncio
async def test_live_run_sends_the_command(settings, fake_main, cog):
    settings["autoenhance.dry_run"] = False
    await cog.observe(PANEL)
    channel = mock.sentinel.channel

    await cog.tick(channel)
    await cog._task

    fake_main.send.assert_awaited_once_with(channel, "w upgrade gain 15")
    assert cog.last_plan()["sent"] is True


@pytest.mark.asyncio
async def test_cooldown_blocks_a_second_run(settings, fake_main, cog):
    settings["autoenhance.dry_run"] = False
    await cog.observe(PANEL)
    channel = mock.sentinel.channel

    await cog.tick(channel)
    first = cog._task
    await first
    await cog.tick(channel)
    await asyncio.sleep(0.01)

    assert cog._task is first
    assert fake_main.send.await_count == 1


@pytest.mark.asyncio
async def test_observe_stores_the_state(cog):
    stored = await cog.observe(PANEL)

    assert stored["essence"] == 1234
    assert cog.state()["traits"]["radar"] == 0
    assert await cog.observe("nothing here") is None
    assert cog.state()["essence"] == 1234


@pytest.mark.asyncio
async def test_run_once_without_state_is_a_no_op(settings, fake_main, cog):
    plan = await cog.run_once(mock.sentinel.channel, dry_run=False)

    assert plan["amount"] == 0
    fake_main.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_send_failure_is_logged(settings, fake_main, cog, caplog):
    settings["autoenhance.dry_run"] = False
    fake_main.send.side_effect = RuntimeError("network down")
    await cog.observe(PANEL)

    with caplog.at_level(logging.ERROR, logger="cogs.autoenhance"):
        plan = await cog.run_once(mock.sentinel.channel)

    assert plan["sent"] is False
    assert "send failed" in caplog.text
    assert cog.state()["essence"] == 1234
    assert cog.state()["traits"]["gain"] == 5


@pytest.mark.asyncio
async def test_disabled_run_once_sends_nothing(settings, fake_main, cog):
    settings["autoenhance.enabled"] = False
    await cog.observe(PANEL)

    plan = await cog.run_once(mock.sentinel.channel, dry_run=False)

    assert plan["sent"] is False
    assert plan["amount"] == 0
    assert "disabled" in plan["reason"]
    fake_main.send.assert_not_awaited()
    assert cog.state()["essence"] == 1234


@pytest.mark.asyncio
async def test_concurrent_run_once_is_busy(settings, fake_main, cog):
    settings["autoenhance.dry_run"] = False
    await cog.observe(PANEL)
    gate = asyncio.Event()

    async def hanging_send(channel, command):
        await gate.wait()

    fake_main.send.side_effect = hanging_send
    first = asyncio.create_task(
        cog.run_once(mock.sentinel.channel, dry_run=False)
    )
    await asyncio.sleep(0)
    try:
        with pytest.raises(RuntimeError, match="busy"):
            await cog.run_once(mock.sentinel.channel, dry_run=False)
    finally:
        gate.set()
        await first


@pytest.mark.asyncio
async def test_observe_persists_panel_for_restart(cog):
    await cog.observe(PANEL)

    restarted = AutoEnhance(bot=None)

    assert restarted.state()["essence"] == 1234
    assert restarted.state()["traits"]["gain"] == 5


@pytest.mark.asyncio
async def test_false_send_does_not_mutate_panel(settings, fake_main, cog):
    settings["autoenhance.dry_run"] = False
    fake_main.send.return_value = False
    await cog.observe(PANEL)

    plan = await cog.run_once(mock.sentinel.channel, dry_run=False)

    assert plan["sent"] is False
    assert cog.state()["essence"] == 1234
    assert cog.state()["traits"]["gain"] == 5




















@pytest.mark.asyncio
async def test_a_sent_upgrade_updates_the_stored_panel(settings, fake_main, cog):
    """The next plan must see the essence and the level it just changed."""
    await cog.observe(PANEL)
    first = await cog.run_once(mock.sentinel.channel, dry_run=False)

    assert first["sent"] is True
    assert first["trait"] == "gain"
    state = cog.state()
    assert state["traits"]["gain"] == 20
    assert state["essence"] == 1234 - first["amount"]
    second = decide(state, SETTINGS)
    assert second["trait"] != "gain"










