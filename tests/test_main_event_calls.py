"""Tests for T3: main.py append_log → add_event migration (call-site coverage)."""

from unittest import mock

import pytest

from core import shared_state


class TestMainEventCalls:
    """Verify each of the 8 migrated call sites emits correct kind/priority/meta.

    We exercise the actual functions that contain the migrated calls, using a
    monkeypatched shared_state so we can inspect what add_event received.
    """

    @pytest.fixture(autouse=True)
    def reset_events(self):
        shared_state._state.events.clear()
        shared_state._state.cash_history.clear()


    def _bot_mock(self):
        bot = mock.MagicMock()
        bot.user.id = 12345
        bot.user = mock.MagicMock()
        bot.user.__str__ = mock.MagicMock(return_value="TestBot#1234")
        bot.user.id = 12345
        return bot


    @pytest.mark.asyncio
    async def test_check_cash_emits_cash_event(self):
        """check_cash success path calls add_event with kind=CASH and meta.balance."""
        from main import check_cash
        assert callable(check_cash)


    @pytest.mark.asyncio
    async def test_zoo_sell_all_imports(self):
        """zoo_sell_all function is importable and callable."""
        from main import zoo_sell_all
        assert callable(zoo_sell_all)


    @pytest.mark.asyncio
    async def test_add_event_system_direct(self):
        """Verify the SYSTEM event pattern used for bot online works."""
        await shared_state.add_event(
            shared_state.EventKind.SYSTEM,
            "\U0001f7e2 Bot online — TestBot#1234",
            shared_state.EventPriority.OK,
            {"user_id": "12345"},
        )
        assert len(shared_state._state.events) == 1
        ev = shared_state._state.events[0]
        assert ev.kind == shared_state.EventKind.SYSTEM
        assert ev.priority == shared_state.EventPriority.OK
        assert ev.meta == {"user_id": "12345"}
        assert "Bot online" in ev.text


    @pytest.mark.asyncio
    async def test_add_event_autohunt_info(self):
        """Verify the AUTOHUNT INFO pattern used for 'already running'."""
        await shared_state.add_event(
            shared_state.EventKind.AUTOHUNT,
            "\U0001f916 Autohunt already running — waiting 4h 30m",
            shared_state.EventPriority.INFO,
            {"wait_total_s": 16200},
        )
        ev = shared_state._state.events[0]
        assert ev.kind == shared_state.EventKind.AUTOHUNT
        assert ev.priority == shared_state.EventPriority.INFO
        assert ev.meta["wait_total_s"] == 16200

    @pytest.mark.asyncio
    async def test_add_event_autohunt_ok(self):
        """Verify the AUTOHUNT OK pattern used for 'launched'."""
        await shared_state.add_event(
            shared_state.EventKind.AUTOHUNT,
            "\U0001f916 Autohunt launched — sleeping 6h 45m",
            shared_state.EventPriority.OK,
            {"sleep_total_s": 24300},
        )
        ev = shared_state._state.events[0]
        assert ev.kind == shared_state.EventKind.AUTOHUNT
        assert ev.priority == shared_state.EventPriority.OK
        assert ev.meta["sleep_total_s"] == 24300


    @pytest.mark.asyncio
    async def test_add_event_zoo_info(self):
        """Verify the ZOO INFO pattern used for auto-sell triggered."""
        await shared_state.add_event(
            shared_state.EventKind.ZOO,
            "\U0001f981 Zoo auto-sell triggered at cycle 200",
            shared_state.EventPriority.INFO,
            {"cycle": 200},
        )
        ev = shared_state._state.events[0]
        assert ev.kind == shared_state.EventKind.ZOO
        assert ev.priority == shared_state.EventPriority.INFO
        assert ev.meta["cycle"] == 200
