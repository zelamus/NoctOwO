"""Tests for watchdog.py — stall detection and safe restart."""

from __future__ import annotations

import asyncio
import time

import pytest

from cogs import watchdog

BASE = 1_000_000.0
STARTED = BASE - 100_000.0
CFG = {"stall_minutes": 15, "max_restarts_per_hour": 3, "grace_secs": 180}


class StubBot:
    """A bot that records close() calls."""

    def __init__(self) -> None:
        self.close_calls = 0

    async def close(self) -> None:
        self.close_calls += 1


class StubState:
    """A state object that carries the watchdog keys."""

    def __init__(self, **kwargs) -> None:
        self.last_command_at = kwargs.pop("last_command_at", None)
        self.captcha_detected = kwargs.pop("captcha_detected", False)
        self.loop_paused = kwargs.pop("loop_paused", False)
        self.schedule_active = kwargs.pop("schedule_active", True)
        self.watchdog_state = ""
        self.watchdog_last_check = 0.0
        self.watchdog_stall_secs = 0
        self.watchdog_restarts = 0
        self.watchdog_reason = ""
        self.updates: list[dict] = []
        self.events: list[tuple] = []

    def get_state_sync(self):
        return self

    async def update(self, **kwargs) -> None:
        self.updates.append(dict(kwargs))
        for key, value in kwargs.items():
            setattr(self, key, value)

    async def add_event(self, kind, text, priority="info", meta=None, **kwargs) -> None:
        self.events.append((kind, text, priority, meta))


class BareState:
    """A state object without the watchdog keys."""

    last_command_at = None

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def get_state_sync(self):
        return self

    async def update(self, **kwargs) -> None:
        self.calls.append(dict(kwargs))


@pytest.fixture
def cfg(monkeypatch):
    """Patch config.get with an editable settings map."""
    values = {
        "watchdog.enabled": True,
        "watchdog.stall_minutes": 15,
        "watchdog.check_secs": 75,
        "watchdog.max_restarts_per_hour": 3,
        "watchdog.grace_secs": 180,
    }

    def fake_get(path, default=None):
        return values.get(path, default)

    monkeypatch.setattr(watchdog.config, "get", fake_get)
    return values


@pytest.fixture(autouse=True)
def no_main(monkeypatch):
    """Keep main out of the tests."""
    monkeypatch.setattr(watchdog, "_read_main_flags", lambda: (False, False))


def make_watchdog(state, bot=None, started_at=STARTED):
    wd = watchdog.Watchdog(bot or StubBot(), state)
    wd._started_at = started_at
    return wd




def test_decide_fresh():
    action, reason = watchdog.decide(
        BASE, BASE - 100, STARTED, False, False, False, 0, 0, CFG
    )
    assert (action, reason) == ("ok", "fresh")


def test_decide_starting_without_command():
    action, reason = watchdog.decide(
        BASE, None, STARTED, False, False, False, 0, 0, CFG
    )
    assert (action, reason) == ("wait", "starting")


def test_decide_starting_inside_grace():
    action, reason = watchdog.decide(
        BASE, BASE - 5000, BASE - 10, False, False, False, 0, 0, CFG
    )
    assert (action, reason) == ("wait", "starting")


def test_decide_captcha():
    action, reason = watchdog.decide(
        BASE, BASE - 5000, STARTED, True, False, False, 0, 0, CFG
    )
    assert (action, reason) == ("wait", "captcha")


def test_decide_paused():
    action, reason = watchdog.decide(
        BASE, BASE - 5000, STARTED, False, True, False, 0, 0, CFG
    )
    assert (action, reason) == ("wait", "paused")


def test_decide_schedule_paused():
    action, reason = watchdog.decide(
        BASE, BASE - 5000, STARTED, False, False, True, 0, 0, CFG
    )
    assert (action, reason) == ("wait", "paused")


def test_decide_stall_first_check():
    action, reason = watchdog.decide(
        BASE, BASE - 901, STARTED, False, False, False, 0, 0, CFG
    )
    assert (action, reason) == ("wait", "stall-1")


def test_decide_stalled_restarts():
    action, reason = watchdog.decide(
        BASE, BASE - 901, STARTED, False, False, False, 1, 0, CFG
    )
    assert (action, reason) == ("restart", "stalled")


def test_decide_restart_limit():
    action, reason = watchdog.decide(
        BASE, BASE - 901, STARTED, False, False, False, 1, 3, CFG
    )
    assert (action, reason) == ("wait", "restart-limit")


def test_decide_threshold_boundary():
    action, reason = watchdog.decide(
        BASE, BASE - 900, STARTED, False, False, False, 0, 0, CFG
    )
    assert (action, reason) == ("wait", "stall-1")




@pytest.mark.asyncio
async def test_check_once_twice_trips_restart(cfg):
    state = StubState(last_command_at=BASE - 1000)
    bot = StubBot()
    wd = make_watchdog(state, bot)

    assert await wd.check_once(BASE) == "wait"
    assert bot.close_calls == 0
    assert state.watchdog_state == "waiting"
    assert state.watchdog_reason == "stall-1"
    assert state.watchdog_stall_secs == 1000

    assert await wd.check_once(BASE + 1) == "restart"
    assert bot.close_calls == 1
    assert state.watchdog_state == "restarting"
    assert state.watchdog_reason == "stalled"
    assert state.watchdog_restarts == 1
    assert state.watchdog_last_check == BASE + 1

    history = wd.history()
    assert len(history) == 1
    assert history[0] == {"ts": BASE + 1, "reason": "stalled"}

    assert len(state.events) == 1
    kind, text, priority, _meta = state.events[0]
    assert kind == "system"
    assert priority == "error"
    assert text == "♻️ Watchdog restart — stalled"


@pytest.mark.asyncio
async def test_captcha_between_checks_blocks_restart(cfg):
    state = StubState(last_command_at=BASE - 1000)
    bot = StubBot()
    wd = make_watchdog(state, bot)

    assert await wd.check_once(BASE) == "wait"
    state.captcha_detected = True
    assert await wd.check_once(BASE + 1) == "wait"
    assert state.watchdog_reason == "captcha"
    assert bot.close_calls == 0


@pytest.mark.asyncio
async def test_fresh_check_resets_failures(cfg):
    state = StubState(last_command_at=BASE - 1000)
    bot = StubBot()
    wd = make_watchdog(state, bot)

    assert await wd.check_once(BASE) == "wait"
    state.last_command_at = BASE
    assert await wd.check_once(BASE + 1) == "ok"
    assert state.watchdog_reason == "fresh"

    state.last_command_at = BASE - 1000
    assert await wd.check_once(BASE + 2) == "wait"
    assert state.watchdog_reason == "stall-1"
    assert bot.close_calls == 0


@pytest.mark.asyncio
async def test_grace_period_blocks_restart(cfg):
    state = StubState(last_command_at=BASE - 5000)
    bot = StubBot()
    wd = make_watchdog(state, bot, started_at=BASE - 10)

    assert await wd.check_once(BASE) == "wait"
    assert await wd.check_once(BASE + 1) == "wait"
    assert state.watchdog_reason == "starting"
    assert bot.close_calls == 0


@pytest.mark.asyncio
async def test_main_pause_blocks_restart(cfg, monkeypatch):
    monkeypatch.setattr(watchdog, "_read_main_flags", lambda: (True, False))
    state = StubState(last_command_at=BASE - 5000)
    bot = StubBot()
    wd = make_watchdog(state, bot)

    assert await wd.check_once(BASE) == "wait"
    assert await wd.check_once(BASE + 1) == "wait"
    assert state.watchdog_reason == "paused"
    assert bot.close_calls == 0


@pytest.mark.asyncio
async def test_schedule_pause_blocks_restart(cfg):
    state = StubState(last_command_at=BASE - 5000, schedule_active=False)
    bot = StubBot()
    wd = make_watchdog(state, bot)

    assert await wd.check_once(BASE) == "wait"
    assert await wd.check_once(BASE + 1) == "wait"
    assert state.watchdog_reason == "paused"
    assert bot.close_calls == 0


@pytest.mark.asyncio
async def test_history_is_capped_at_20(cfg):
    cfg["watchdog.max_restarts_per_hour"] = 100
    state = StubState(last_command_at=BASE - 5000)
    bot = StubBot()
    wd = make_watchdog(state, bot)

    for index in range(25):
        now = BASE + index * 10
        assert await wd.check_once(now) == "wait"
        assert await wd.check_once(now + 1) == "restart"

    assert bot.close_calls == 25
    assert state.watchdog_restarts == 25
    history = wd.history()
    assert len(history) == 20
    assert history[-1]["ts"] == BASE + 24 * 10 + 1
    assert all(entry["reason"] == "stalled" for entry in history)




@pytest.mark.asyncio
async def test_disabled_publishes_and_skips(cfg):
    cfg["watchdog.enabled"] = False
    state = StubState(last_command_at=BASE - 5000)
    bot = StubBot()
    wd = make_watchdog(state, bot)

    assert await wd.check_once(BASE) == "wait"
    assert await wd.check_once(BASE + 1) == "wait"
    assert state.watchdog_state == "disabled"
    assert state.watchdog_reason == "disabled"
    assert bot.close_calls == 0


@pytest.mark.asyncio
async def test_missing_state_keys_are_skipped(cfg):
    state = BareState()
    wd = make_watchdog(state)

    assert await wd.check_once(BASE) == "wait"
    assert state.calls == []




@pytest.mark.asyncio
async def test_start_is_idempotent_and_stop(cfg):
    state = StubState(last_command_at=time.time())
    wd = watchdog.Watchdog(StubBot(), state)

    await wd.start()
    task = wd._task
    assert task is not None
    await wd.start()
    assert wd._task is task

    await asyncio.sleep(0)
    assert state.watchdog_last_check > 0
    assert state.watchdog_state in ("ok", "waiting")

    await wd.stop()
    assert wd._task is None
    assert task.cancelled() or task.done()


@pytest.mark.asyncio
async def test_stop_without_start(cfg):
    wd = watchdog.Watchdog(StubBot(), StubState())
    await wd.stop()
    assert wd._task is None
