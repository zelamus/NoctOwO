"""Tests for typed event log (T1)."""

import asyncio

import pytest

from core import shared_state


class TestEventLogging:
    def setup_method(self):
        shared_state._state.events.clear()
        shared_state._state.activity_log.clear()

    @pytest.mark.asyncio
    async def test_add_event_normalizes_kind_string(self):
        """add_event accepts string kind and normalises to EventKind enum."""
        await shared_state.add_event("cash", "💰 Test event")
        assert len(shared_state._state.events) == 1
        ev = shared_state._state.events[0]
        assert ev.kind == shared_state.EventKind.CASH
        assert ev.text == "💰 Test event"
        assert ev.priority == shared_state.EventPriority.INFO

    @pytest.mark.asyncio
    async def test_add_event_normalizes_priority_string(self):
        """add_event accepts string priority."""
        await shared_state.add_event("zoo", "⚠️ Zoo test", "warn")
        ev = shared_state._state.events[0]
        assert ev.priority == shared_state.EventPriority.WARN

    @pytest.mark.asyncio
    async def test_add_event_accepts_enum_directly(self):
        """add_event accepts EventKind/EventPriority enums directly."""
        await shared_state.add_event(
            shared_state.EventKind.AUTOHUNT, "🤖 autohunt", shared_state.EventPriority.OK,
            meta={"wait": 3600},
        )
        ev = shared_state._state.events[0]
        assert ev.kind == shared_state.EventKind.AUTOHUNT
        assert ev.priority == shared_state.EventPriority.OK
        assert ev.meta == {"wait": 3600}

    @pytest.mark.asyncio
    async def test_fifo_cap(self):
        """At EVENT_LOG_MAX+1 events, oldest is evicted."""
        max_events = shared_state.EVENT_LOG_MAX
        for i in range(max_events + 1):
            await shared_state.add_event("system", f"event {i}")
        assert len(shared_state._state.events) == max_events
        texts = [ev.text for ev in shared_state._state.events]
        assert "event 0" not in texts
        assert texts[-1] == "event 1"

    @pytest.mark.asyncio
    async def test_text_and_meta_round_trip(self):
        """text and meta are preserved through add_event."""
        meta_data = {"balance": 123456, "source": "w cash"}
        await shared_state.add_event("cash", "💰 Cash: 123,456", "ok", meta=meta_data)
        ev = shared_state._state.events[0]
        assert ev.text == "💰 Cash: 123,456"
        assert ev.meta == meta_data

    @pytest.mark.asyncio
    async def test_legacy_append_log_produces_system_event(self):
        """Legacy append_log still works and creates a SYSTEM event."""
        await shared_state.append_log("🟢 Bot online")
        assert len(shared_state._state.events) == 1
        assert shared_state._state.events[0].kind == shared_state.EventKind.SYSTEM

    @pytest.mark.asyncio
    async def test_append_log_syncs_legacy_log(self):
        """add_event also writes to the legacy activity_log for backward compat."""
        await shared_state.add_event("cash", "💰 Test", "info")
        assert len(shared_state._state.activity_log) >= 1
        assert "💰 Test" in shared_state._state.activity_log[0]

    @pytest.mark.asyncio
    async def test_concurrent_add_event(self):
        """add_event is atomic under concurrent coroutines."""
        shared_state._state.events.clear()

        async def writer(i):
            await shared_state.add_event("system", f"concurrent {i}")

        await asyncio.gather(*[writer(i) for i in range(20)])
        texts = [ev.text for ev in shared_state._state.events]
        for i in range(20):
            assert f"concurrent {i}" in texts
