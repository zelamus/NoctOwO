"""Tests for humanizer.py (research plan P4)."""

import asyncio
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import pytest

from cogs import humanizer


@pytest.fixture
def cfg(monkeypatch):
    values = {}

    def fake_get(path, default=None):
        return values.get(path, default)

    monkeypatch.setattr(humanizer.config, "get", fake_get)
    return values


def test_in_schedule_disabled(cfg):
    """A disabled schedule allows every hour."""
    cfg["humanizer.schedule_enabled"] = False
    cfg["humanizer.schedule_start_hour"] = 23
    cfg["humanizer.schedule_end_hour"] = 8
    assert humanizer.in_schedule(datetime(2026, 1, 1, 3, 0)) is True


def test_in_schedule_inside_and_outside(cfg):
    """The bot runs inside the window and rests outside it."""
    cfg["humanizer.schedule_enabled"] = True
    cfg["humanizer.schedule_start_hour"] = 9
    cfg["humanizer.schedule_end_hour"] = 17
    cfg["humanizer.schedule_timezone"] = "UTC"
    inside = datetime(2026, 1, 1, 10, 0, tzinfo=UTC)
    outside = datetime(2026, 1, 1, 18, 0, tzinfo=UTC)
    assert humanizer.in_schedule(inside, "UTC") is True
    assert humanizer.in_schedule(outside, "UTC") is False


def test_in_schedule_end_past_midnight(cfg):
    """A window that crosses midnight covers late and early hours."""
    cfg["humanizer.schedule_enabled"] = True
    cfg["humanizer.schedule_start_hour"] = 22
    cfg["humanizer.schedule_end_hour"] = 6
    cfg["humanizer.schedule_timezone"] = "UTC"
    late = datetime(2026, 1, 1, 23, 0, tzinfo=UTC)
    early = datetime(2026, 1, 1, 3, 0, tzinfo=UTC)
    middle = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    assert humanizer.in_schedule(late, "UTC") is True
    assert humanizer.in_schedule(early, "UTC") is True
    assert humanizer.in_schedule(middle, "UTC") is False


def test_jitter_stays_in_band(cfg):
    """Jitter stays inside the percent band and is never negative."""
    for base, percent in ((100.0, 20.0), (1.0, 50.0), (10.0, 200.0)):
        spread = base * abs(percent) / 100.0
        lower = max(0.0, base - spread)
        upper = base + spread
        for _ in range(200):
            value = humanizer.jitter(base, percent)
            assert value >= lower - 1e-9
            assert value <= upper + 1e-9
            assert value >= 0.0


def test_should_type_probability_zero_and_one(cfg):
    """The typing gate respects 0 and 1 and the enabled flag."""
    cfg["humanizer.typing_enabled"] = True
    humanizer_test = humanizer.Humanizer()

    cfg["humanizer.typing_probability"] = 0.0
    assert all(humanizer_test.should_type() is False for _ in range(50))

    cfg["humanizer.typing_probability"] = 1.0
    assert all(humanizer_test.should_type() is True for _ in range(50))

    cfg["humanizer.typing_enabled"] = False
    assert humanizer_test.should_type() is False


@pytest.mark.asyncio
async def test_break_gate_disabled_and_closes(cfg):
    """A disabled break never opens the gate. An open gate closes."""
    cfg["humanizer.break_enabled"] = False
    humanizer_test = humanizer.Humanizer()
    humanizer_test._active_started = time.monotonic() - 7200.0

    assert await humanizer_test.maybe_break() == 0.0
    assert humanizer_test.is_paused is False

    humanizer_test._pause_until = time.monotonic() + 0.05
    assert humanizer_test.is_paused is True
    await asyncio.wait_for(humanizer_test.wait_if_paused(), timeout=0.5)
    assert humanizer_test.is_paused is False


@pytest.mark.asyncio
async def test_break_gate_opens_when_enabled(cfg):
    """An enabled break opens the gate for the configured length."""
    cfg["humanizer.break_enabled"] = True
    cfg["humanizer.break_after_minutes"] = 1
    cfg["humanizer.break_minutes"] = [1, 1]
    cfg["humanizer.pause_jitter_percent"] = 0
    humanizer_test = humanizer.Humanizer()
    humanizer_test._active_started = time.monotonic() - 120.0

    seconds = await humanizer_test.maybe_break()
    assert seconds == pytest.approx(60.0)
    assert humanizer_test.is_paused is True


def test_phase_names(cfg, monkeypatch):
    humanizer_test = humanizer.Humanizer()
    assert humanizer_test.phase() == "work"
    assert humanizer_test.state()["phase"] == "work"

    humanizer_test._pause_until = time.monotonic() + 60.0
    assert humanizer_test.phase() == "paused"

    humanizer_test._pause_until = 0.0
    cfg["humanizer.schedule_enabled"] = True
    monkeypatch.setattr(humanizer, "in_schedule", lambda *a, **k: False)
    assert humanizer_test.phase() == "schedule"


@pytest.mark.asyncio
async def test_phase_is_break_during_a_break(cfg):
    cfg["humanizer.break_enabled"] = True
    cfg["humanizer.break_after_minutes"] = 1
    cfg["humanizer.break_minutes"] = [1, 1]
    cfg["humanizer.pause_jitter_percent"] = 0
    humanizer_test = humanizer.Humanizer()
    humanizer_test._active_started = time.monotonic() - 120.0

    await humanizer_test.maybe_break()

    assert humanizer_test.phase() == "break"
    assert humanizer_test.state()["phase"] == "break"


@pytest.mark.asyncio
async def test_type_and_send_sends_once_without_mistakes(cfg):
    """Typing delays do not change the content and send it once."""
    cfg["humanizer.typing_enabled"] = True
    cfg["humanizer.typing_probability"] = 1.0
    cfg["humanizer.typing_speed"] = "fast"
    cfg["humanizer.typing_mistake_rate"] = 1.0

    class FakeChannel:
        def __init__(self):
            self.sent = []
            self.typing_count = 0

        @asynccontextmanager
        async def typing(self):
            self.typing_count += 1
            yield

        async def send(self, content):
            self.sent.append(content)

    channel = FakeChannel()
    humanizer_test = humanizer.Humanizer()
    await humanizer_test.type_and_send(channel, "wh")
    assert channel.typing_count == 1
    assert channel.sent == ["wh"]


@pytest.mark.asyncio
async def test_type_and_send_skips_typing_when_disabled(cfg):
    """A disabled typing gate sends the content directly."""
    cfg["humanizer.typing_enabled"] = False

    class FakeChannel:
        def __init__(self):
            self.sent = []

        async def send(self, content):
            self.sent.append(content)

    channel = FakeChannel()
    humanizer_test = humanizer.Humanizer()
    await humanizer_test.type_and_send(channel, "wb")
    assert channel.sent == ["wb"]
