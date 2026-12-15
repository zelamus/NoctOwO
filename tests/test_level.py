"""Tests for P13: level grind with random lines and rich presence."""

import json
import logging
import random
import sys
import types
from unittest import mock

import pytest

from cogs import level
from cogs.level import LevelGrind, random_line, should_send
from core import config

BASE = {"enabled": True, "min_gap_secs": 90, "max_lines": 50}


class FakeRequest:
    """Minimal aiohttp request for a direct handler call."""

    def __init__(self, payload):
        self.payload = payload

    async def json(self):
        return self.payload


class FakeDashboard:
    """Dashboard stand-in with a channel and an optional bot."""

    def __init__(self, channel=None, bot=None):
        self._channel = channel
        self.bot = bot


@pytest.fixture
def settings(monkeypatch):
    """Patch config.get with an in-memory map."""
    values = {
        "level.enabled": True,
        "level.min_gap_secs": 90,
        "level.jitter_secs": 0,
        "level.max_lines": 50,
        "level.target_level": 0,
        "level.presence_enabled": False,
        "level.presence_text": "",
        "level.presence_rotate_secs": 1800,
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
    module.CHANNEL_ID = 1234
    module.send = mock.AsyncMock()
    monkeypatch.setitem(sys.modules, "main", module)
    return module


@pytest.fixture
def bot():
    return types.SimpleNamespace(change_presence=mock.AsyncMock())


@pytest.fixture
def cog(bot):
    return LevelGrind(bot)


@pytest.fixture
def clock(monkeypatch, cog):
    """Patch the cog clock with a mutable value."""
    class Clock:
        now = 1000.0

        def __call__(self):
            return self.now

    value = Clock()
    monkeypatch.setattr(cog, "_now", value)
    return value


@pytest.fixture
def applied(monkeypatch):
    """Record config.apply_patch calls instead of writing settings."""
    calls = []

    def fake_apply(patch):
        calls.append(patch)
        return list(patch)

    monkeypatch.setattr(config, "apply_patch", fake_apply)
    return calls




def test_random_line_shape():
    rng = random.Random(1234)

    for _ in range(200):
        line = random_line(rng)
        assert 8 <= len(line) <= 24
        assert line.isalpha()
        assert line.islower()
        assert line == line.lower()
        assert not any(ch.isdigit() or ch.isspace() for ch in line)
        assert "'" not in line
        assert '"' not in line
        assert "/" not in line
        assert "." not in line


def test_random_line_repeats_with_a_seeded_rng():
    assert random_line(random.Random(7)) == random_line(random.Random(7))


def test_should_send_disabled():
    assert should_send(1000.0, 0.0, dict(BASE, enabled=False), 0) is False


def test_should_send_too_soon():
    assert should_send(1050.0, 1000.0, BASE, 0) is False


def test_should_send_at_the_gap():
    assert should_send(1090.0, 1000.0, BASE, 0) is True


def test_should_send_cap_reached():
    assert should_send(1000.0, 0.0, dict(BASE, max_lines=2), 2) is False


def test_should_send_first_line_when_never_sent():
    assert should_send(1000.0, None, BASE, 0) is True


def test_should_send_rejects_a_missing_settings_map():
    assert should_send(1000.0, 0.0, None, 0) is False




@pytest.mark.asyncio
async def test_disabled_tick_sends_nothing(settings, fake_main, cog, clock):
    settings["level.enabled"] = False

    await cog.tick(mock.sentinel.channel)

    fake_main.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_tick_sends_one_line_then_waits(
    settings, fake_main, cog, clock
):
    channel = mock.sentinel.channel

    await cog.tick(channel)

    fake_main.send.assert_awaited_once()
    sent_channel, line = fake_main.send.await_args.args
    assert sent_channel is channel
    assert 8 <= len(line) <= 24
    assert line.isalpha()
    assert line.islower()
    assert cog.status()["lines_sent"] == 1

    clock.now = 1050.0
    await cog.tick(channel)
    assert fake_main.send.await_count == 1

    clock.now = 1100.0
    await cog.tick(channel)
    assert fake_main.send.await_count == 2
    assert cog.status()["lines_sent"] == 2


@pytest.mark.asyncio
async def test_jitter_extends_the_gap(
    settings, fake_main, cog, clock, monkeypatch
):
    settings["level.jitter_secs"] = 30
    monkeypatch.setattr(level.random, "uniform", lambda low, high: high)
    channel = mock.sentinel.channel

    await cog.tick(channel)
    clock.now = 1119.0
    await cog.tick(channel)
    assert fake_main.send.await_count == 1

    clock.now = 1120.0
    await cog.tick(channel)
    assert fake_main.send.await_count == 2


@pytest.mark.asyncio
async def test_paused_tick_sends_nothing(settings, fake_main, cog, clock):
    fake_main.RUN_PAUSED = True

    await cog.tick(mock.sentinel.channel)

    fake_main.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_captcha_hold_sends_nothing(settings, fake_main, cog, clock):
    fake_main.CAPTCHA_HOLD = True

    await cog.tick(mock.sentinel.channel)

    fake_main.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_send_failure_keeps_the_counter(settings, fake_main, cog, clock):
    fake_main.send.side_effect = RuntimeError("network down")

    await cog.tick(mock.sentinel.channel)

    fake_main.send.assert_awaited_once()
    assert cog.status()["lines_sent"] == 0


@pytest.mark.asyncio
async def test_presence_applies_once(settings, bot, cog, clock):
    settings["level.presence_enabled"] = True
    settings["level.presence_text"] = "grinding"

    await cog.apply_presence()
    await cog.apply_presence()

    bot.change_presence.assert_awaited_once()
    activity = bot.change_presence.await_args.kwargs["activity"]
    assert activity.name == "grinding"
    assert cog.status()["presence"] is True
    assert cog.status()["presence_text"] == "grinding"


@pytest.mark.asyncio
async def test_presence_swallows_a_change_presence_error(
    settings, bot, cog, clock, caplog
):
    settings["level.presence_enabled"] = True
    bot.change_presence.side_effect = RuntimeError("gateway down")

    with caplog.at_level(logging.ERROR, logger="cogs.level"):
        await cog.apply_presence(force=True)

    assert "presence update failed" in caplog.text
    assert cog.status()["presence_text"] == ""


@pytest.mark.asyncio
async def test_presence_disabled_calls_nothing(settings, bot, cog, clock):
    await cog.apply_presence()

    bot.change_presence.assert_not_awaited()


@pytest.mark.asyncio
async def test_presence_turned_off_clears_the_activity(
    settings, bot, cog, clock
):
    """A disabled presence must not stay visible until the next restart."""
    settings["level.presence_enabled"] = True
    settings["level.presence_text"] = "grinding"
    await cog.apply_presence(force=True)

    settings["level.presence_enabled"] = False
    await cog.apply_presence()

    assert bot.change_presence.await_count == 2
    assert bot.change_presence.await_args.kwargs["activity"] is None
    assert cog.status()["presence"] is False


def test_record_manual_send_counts_and_stamps(settings, cog, clock):
    cog.record_manual_send()

    assert cog.status()["lines_sent"] == 1
    assert cog._last_sent == 1000.0

    clock.now = 1050.0
    cog.record_manual_send()

    assert cog.status()["lines_sent"] == 2
    assert cog._last_sent == 1050.0


@pytest.mark.asyncio
async def test_manual_send_starts_the_tick_gap(
    settings, fake_main, cog, clock
):
    cog.record_manual_send()

    clock.now = 1050.0
    await cog.tick(mock.sentinel.channel)

    fake_main.send.assert_not_awaited()


def test_status_reports_the_session(settings, cog, clock):
    cog._lines_sent = 3
    cog._last_sent = 900.0

    data = cog.status()

    assert data["enabled"] is True
    assert data["lines_sent"] == 3
    assert data["last_sent_ago"] == 100
    assert data["presence"] is False




















