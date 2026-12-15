"""General settings that main.py reads: log level, startup delay, captcha gate."""

import asyncio
import logging
from unittest import mock

import pytest

import main
from core import config


@pytest.fixture(autouse=True)
def restore_root_level():
    """Put the root logger level back after each test."""
    root = logging.getLogger()
    level = root.level
    yield
    root.setLevel(level)


def test_log_level_applies(monkeypatch):
    """general.log_level reaches the root logger."""
    monkeypatch.setattr(
        config, "get",
        lambda path, default=None: "DEBUG" if path == "general.log_level" else default,
    )
    assert main.apply_log_level() == logging.DEBUG
    assert logging.getLogger().level == logging.DEBUG


def test_bad_log_level_keeps_current_level(monkeypatch, caplog):
    """A bad value does not raise, keeps the level, and logs one warning."""
    root = logging.getLogger()
    root.setLevel(logging.WARNING)
    monkeypatch.setattr(
        config, "get",
        lambda path, default=None: "LOUD" if path == "general.log_level" else default,
    )
    with caplog.at_level(logging.WARNING):
        assert main.apply_log_level() == logging.WARNING
    assert root.level == logging.WARNING
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "general.log_level" in caplog.text


def test_startup_delay_is_read(monkeypatch):
    """general.startup_delay_secs is returned as a float."""
    monkeypatch.setattr(
        config, "get",
        lambda path, default=None: 7 if path == "general.startup_delay_secs" else default,
    )
    assert main.startup_delay_secs() == 7.0


def test_startup_delay_falls_back_when_config_fails(monkeypatch):
    """A config failure returns the safe fallback instead of raising."""

    def boom(path, default=None):
        raise RuntimeError("config unavailable")

    monkeypatch.setattr(config, "get", boom)
    assert main.startup_delay_secs() == 2.0


@pytest.mark.asyncio
async def test_run_loop_reads_startup_delay(monkeypatch):
    """run_loop reads the delay at the start, before it touches the channel."""

    class _Stop(Exception):
        pass

    def fake_delay():
        raise _Stop

    monkeypatch.setattr(main, "startup_delay_secs", fake_delay)
    channel = mock.MagicMock()
    channel.name = "test-channel"
    with pytest.raises(_Stop):
        await main.Bot.run_loop(mock.MagicMock(), channel)


class _FakeHumanizer:
    """Count typing sends without touching Discord."""

    def __init__(self):
        self.calls = 0

    async def wait_if_paused(self):
        return None

    async def type_and_send(self, channel, content):
        self.calls += 1


@pytest.mark.asyncio
async def test_send_chat_waits_for_captcha_hold(monkeypatch):
    """send_chat waits while the hold is set and proceeds after it clears."""
    fake = _FakeHumanizer()
    monkeypatch.setattr(main, "humanizer_instance", fake)
    monkeypatch.setattr(main, "should_type_for", lambda content: True)
    monkeypatch.setattr(main, "CAPTCHA_HOLD_POLL_S", 0.01)
    monkeypatch.setattr(main, "CAPTCHA_HOLD", True)

    channel = mock.MagicMock()
    channel.send = mock.AsyncMock()
    task = asyncio.ensure_future(main.send_chat(channel, "wq"))
    try:
        await asyncio.sleep(0.05)
        assert fake.calls == 0
        assert not task.done()

        monkeypatch.setattr(main, "CAPTCHA_HOLD", False)
        await asyncio.wait_for(task, timeout=2)
    finally:
        if not task.done():
            task.cancel()
    assert fake.calls == 1


def test_parse_wcl_reset_requires_a_time_group():
    """A bare reset phrase is not zero seconds."""
    embed = mock.MagicMock()
    embed.description = "Resets in "
    embed.fields = []
    embed.footer = None
    assert main.parse_wcl_reset_seconds(embed) is None

    embed.description = "Resets in 2H 3M"
    assert main.parse_wcl_reset_seconds(embed) == 2 * 3600 + 3 * 60


@pytest.mark.asyncio
async def test_send_does_not_overwrite_humanizer_state(monkeypatch):
    """send updates last_command_at only, not the loop-owned state."""
    from core import shared_state

    channel = mock.MagicMock()
    channel.send = mock.AsyncMock()
    await shared_state.update(humanizer_state="paused", last_command_at=None)
    await main.send(channel, "wh")
    try:
        assert shared_state.get_state_sync().humanizer_state == "paused"
        assert shared_state.get_state_sync().last_command_at is not None
    finally:
        await shared_state.update(humanizer_state="idle", last_command_at=None)


@pytest.mark.asyncio
async def test_send_does_not_retry_client_errors(monkeypatch):
    """401, 403 and 404 responses raise on the first attempt."""
    import discord

    for status in (401, 403, 404):
        channel = mock.MagicMock()
        exc = discord.HTTPException.__new__(discord.HTTPException)
        exc.status = status
        channel.send = mock.AsyncMock(side_effect=exc)
        with pytest.raises(discord.HTTPException):
            await main.send(channel, "wh")
        assert channel.send.await_count == 1


@pytest.mark.asyncio
async def test_check_checklist_registers_waiter_before_send(monkeypatch):
    """The wcl waiter starts before the wcl command is sent."""
    order = []

    async def fake_waiter(bot, channel, timeout=12.0):
        order.append("waiter")
        return None, None

    async def fake_send(channel, content):
        await asyncio.sleep(0)
        order.append("send")

    monkeypatch.setattr(main, "wait_for_wcl_response", fake_waiter)
    monkeypatch.setattr(main, "send", fake_send)
    real_sleep = asyncio.sleep
    monkeypatch.setattr(main.asyncio, "sleep", lambda *_a, **_k: real_sleep(0))
    channel = mock.MagicMock()
    result = await main.check_checklist(channel, None)
    assert result == (None, None, 0, 0, 0, 0)
    assert order[:2] == ["waiter", "send"]


def test_parse_inventory_stats_captures_emoji_img():
    import main

    content = "`57`<a:essence:123456789>⁵⁷ `2`<:egem1:987654321>²"
    inventory, _lb, _crates = main.parse_inventory_stats(content)
    assert inventory["essence"]["quantity"] == 57
    assert inventory["essence"]["img"].endswith("123456789.gif?size=64")
    assert inventory["egem1"]["img"].endswith("987654321.png?size=64")
