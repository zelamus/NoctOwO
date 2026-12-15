"""Tests for rolling cash history buffer (T2)."""

import asyncio
import time

import pytest

from core import shared_state


class TestCashHistory:
    def setup_method(self):
        shared_state._state.cash_history.clear()

    @pytest.mark.asyncio
    async def test_append_records_balance(self):
        """cash_history_append appends {ts, balance} dict."""
        now = time.time()
        await shared_state.cash_history_append(1000, now)
        assert len(shared_state._state.cash_history) == 1
        entry = shared_state._state.cash_history[0]
        assert entry["balance"] == 1000
        assert entry["ts"] == now

    @pytest.mark.asyncio
    async def test_default_ts_is_current_time(self):
        """When ts is omitted, time.time() is used (within tolerance)."""
        before = time.time()
        await shared_state.cash_history_append(500)
        after = time.time()
        entry = shared_state._state.cash_history[0]
        assert entry["balance"] == 500
        assert before - 0.05 <= entry["ts"] <= after + 0.05

    @pytest.mark.asyncio
    async def test_fifo_cap(self):
        """At CASH_HISTORY_MAX+1 entries, oldest is evicted."""
        max_entries = shared_state.CASH_HISTORY_MAX
        for i in range(max_entries + 1):
            await shared_state.cash_history_append(i, float(i))
        assert len(shared_state._state.cash_history) == max_entries
        assert shared_state._state.cash_history[0]["ts"] == 1.0
        assert shared_state._state.cash_history[-1]["ts"] == float(max_entries)

    @pytest.mark.asyncio
    async def test_type_error_on_none(self):
        """cash_history_append(None) raises TypeError."""
        with pytest.raises(TypeError, match="balance must be int"):
            await shared_state.cash_history_append(None)  # type: ignore

    @pytest.mark.asyncio
    async def test_concurrent_gather_safe(self):
        """Under asyncio.gather, length never exceeds maxlen."""
        shared_state._state.cash_history.clear()

        async def writer(i):
            await shared_state.cash_history_append(i, float(i))

        total = 1000
        await asyncio.gather(*[writer(i) for i in range(total)])
        assert len(shared_state._state.cash_history) <= shared_state.CASH_HISTORY_MAX
        assert len(shared_state._state.cash_history) == shared_state.CASH_HISTORY_MAX
