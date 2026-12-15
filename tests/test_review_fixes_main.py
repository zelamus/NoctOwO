"""Tests for the queue bound and the shared waiter helper in main.py."""

import asyncio
import logging
import types

import pytest

import main


def _fake_message(content, channel_id=42, author_id=None):
    """Make one fake message for queue tests."""
    return types.SimpleNamespace(
        content=content,
        author=types.SimpleNamespace(id=main.OWO_BOT_ID if author_id is None else author_id),
        channel=types.SimpleNamespace(id=channel_id),
        embeds=[],
        attachments=[],
    )


def _drain(queue):
    """Return every queued item in order."""
    items = []
    while not queue.empty():
        items.append(queue.get_nowait())
    return items


def test_global_queue_has_finite_maxsize():
    """The shared queue uses the finite module bound."""
    assert main.MESSAGE_QUEUE_MAXSIZE > 0
    assert main.message_queue.maxsize == main.MESSAGE_QUEUE_MAXSIZE


@pytest.mark.asyncio
async def test_enqueue_drops_oldest_on_overflow(caplog):
    """A full queue drops the oldest item and keeps the new item."""
    queue = asyncio.Queue(maxsize=2)
    main._enqueue_message_nowait("first", queue=queue)
    main._enqueue_message_nowait("second", queue=queue)
    with caplog.at_level(logging.WARNING, logger="main"):
        main._enqueue_message_nowait("third", queue=queue)
    assert _drain(queue) == ["second", "third"]
    assert "Dropped the oldest queued message." in caplog.text


@pytest.mark.asyncio
async def test_enqueue_never_raises_on_full_queue():
    """The enqueue helper returns without raising on a full queue."""
    queue = asyncio.Queue(maxsize=1)
    queue.put_nowait("only")
    main._enqueue_message_nowait("new", queue=queue)
    assert _drain(queue) == ["new"]


@pytest.mark.asyncio
async def test_on_message_overflow_drops_oldest(monkeypatch, caplog):
    """on_message drops the oldest item and does not block."""
    queue = asyncio.Queue(maxsize=2)
    monkeypatch.setattr(main, "message_queue", queue)
    bot = object.__new__(main.Bot)
    first = _fake_message("first", channel_id=424242, author_id=1)
    second = _fake_message("second", channel_id=424242, author_id=1)
    third = _fake_message("third", channel_id=424242, author_id=1)
    await bot.on_message(first)
    await bot.on_message(second)
    with caplog.at_level(logging.WARNING, logger="main"):
        await asyncio.wait_for(bot.on_message(third), timeout=1)
    assert _drain(queue) == [second, third]
    assert "Dropped the oldest queued message." in caplog.text


@pytest.mark.asyncio
async def test_wait_for_owo_requeues_non_matching(monkeypatch):
    """The shared drain helper requeues a non-matching message."""
    queue = asyncio.Queue(maxsize=10)
    monkeypatch.setattr(main, "message_queue", queue)
    monkeypatch.setattr(main, "owo_listener_lock", asyncio.Lock())
    other = _fake_message("nothing here")
    target = _fake_message("you gained 5 cowoncy")
    queue.put_nowait(other)
    queue.put_nowait(target)
    channel = types.SimpleNamespace(id=42)
    result = await main.wait_for_owo(channel, "gained", timeout=1)
    assert result is target
    assert _drain(queue) == [other]


@pytest.mark.asyncio
async def test_wait_for_owo_timeout_requeues(monkeypatch):
    """A waiter timeout returns None and requeues drained messages."""
    queue = asyncio.Queue(maxsize=10)
    monkeypatch.setattr(main, "message_queue", queue)
    monkeypatch.setattr(main, "owo_listener_lock", asyncio.Lock())
    other = _fake_message("nothing here")
    queue.put_nowait(other)
    channel = types.SimpleNamespace(id=42)
    result = await main.wait_for_owo(channel, "gained", timeout=0.05)
    assert result is None
    assert _drain(queue) == [other]
