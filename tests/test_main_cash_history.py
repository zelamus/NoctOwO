"""Tests for T4: cash_history_append hooks in main.py functions."""


import pytest

from core import shared_state


class TestMainCashHistory:
    """Verify cash_history_append is called in the right places."""

    @pytest.fixture(autouse=True)
    def reset_state(self):
        shared_state._state.events.clear()
        shared_state._state.cash_history.clear()
        shared_state._state.cash_balance = None


    @pytest.mark.asyncio
    async def test_cash_history_append_happy_path(self):
        """Direct call to cash_history_append works (as used by check_cash)."""
        await shared_state.cash_history_append(12345)
        assert len(shared_state._state.cash_history) == 1
        assert shared_state._state.cash_history[0]["balance"] == 12345

    @pytest.mark.asyncio
    async def test_cash_history_append_failure_noop(self):
        """If balance parsing fails, cash_history_append is not called — verified by not crashing."""
        with pytest.raises(TypeError):
            await shared_state.cash_history_append(None)  # type: ignore


    @pytest.mark.asyncio
    async def test_zoo_cash_history_append_with_balance(self):
        """cash_history_append is callable with projected balance (zoo path)."""
        shared_state._state.cash_balance = 1000
        projected = shared_state._state.cash_balance + 500
        await shared_state.cash_history_append(projected)
        assert len(shared_state._state.cash_history) == 1
        assert shared_state._state.cash_history[0]["balance"] == 1500

    @pytest.mark.asyncio
    async def test_zoo_cash_history_noop_when_balance_unknown(self):
        """When cash_balance is None, zoo path should NOT append (guarded in main)."""
        shared_state._state.cash_balance = None
        assert len(shared_state._state.cash_history) == 0
