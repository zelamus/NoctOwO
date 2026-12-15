"""Tests for P12: economy automation and its web API."""

import asyncio
import json
import logging
import sys
import time
import types
from unittest import mock

import pytest

from cogs.economy import (
    RUN_BUSY_REASON,
    Economy,
    balance_is_fresh,
    best_equip,
    load_state,
    plan_bank,
    plan_sell,
    save_state,
)
from core import config, shared_state

BALANCE = 200_000
ITEMS = [
    {"name": "Sword", "rarity": "common", "quantity": 3},
    {"name": "Shovel", "rarity": "common", "quantity": 1},
]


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
        "economy.enabled": True,
        "economy.dry_run": False,
        "economy.bank_enabled": True,
        "economy.bank_target": "banker",
        "economy.bank_threshold": 100_000,
        "economy.bank_reserve": 25_000,
        "economy.bank_daily_cap": 250_000,
        "economy.balance_max_age_secs": 1800,
        "economy.sell_enabled": True,
        "economy.sell_whitelist": [],
        "economy.duplicate_keep": 1,
        "economy.max_sells_per_run": 3,
        "economy.equip_enabled": True,
        "economy.cooldown_secs": 900,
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
    module.CHANNEL_ID = 123
    module.send = mock.AsyncMock()
    monkeypatch.setitem(sys.modules, "main", module)
    return module


@pytest.fixture(autouse=True)
def reset_instance(monkeypatch):
    """Keep the module-level cog pointer from leaking between tests."""
    import cogs.economy as module

    monkeypatch.setattr(module, "_instance", None)


@pytest.fixture(autouse=True)
def state_file(monkeypatch, tmp_path):
    """Point the daily-cap file at a temporary path, not the repository."""
    import cogs.economy as module

    path = tmp_path / "economy_state.json"
    monkeypatch.setattr(module, "STATE_FILE", str(path))
    return path


@pytest.fixture(autouse=True)
def clean_state():
    """Reset the shared cash and inventory values around each test."""
    state = shared_state._state
    old_balance = state.cash_balance
    old_last_check = state.last_cash_check
    old_inventory = state.inventory_summary
    state.cash_balance = 0
    state.last_cash_check = None
    state.inventory_summary = {}
    state.events.clear()
    state.activity_log.clear()
    yield
    state.cash_balance = old_balance
    state.last_cash_check = old_last_check
    state.inventory_summary = old_inventory
    state.events.clear()
    state.activity_log.clear()


@pytest.fixture
def cog(state_file):
    return Economy(bot=None)




def test_plan_bank_respects_threshold():
    settings = {
        "threshold": 100_000,
        "reserve": 25_000,
        "daily_cap": 250_000,
        "target": "banker",
    }
    assert plan_bank(100_000, settings)["send"] == 0
    assert plan_bank(100_001, settings)["send"] == 75_001


def test_plan_bank_keeps_the_reserve():
    settings = {
        "threshold": 10_000,
        "reserve": 25_000,
        "daily_cap": 250_000,
        "target": "banker",
    }
    assert plan_bank(30_000, settings)["send"] == 5_000
    assert plan_bank(20_000, settings)["send"] == 0


def test_plan_bank_clamps_to_the_daily_cap():
    settings = {
        "threshold": 100_000,
        "reserve": 25_000,
        "daily_cap": 250_000,
        "sent_today": 240_000,
        "target": "banker",
    }
    assert plan_bank(1_000_000, settings)["send"] == 10_000

    settings["sent_today"] = 250_000
    assert plan_bank(1_000_000, settings)["send"] == 0


def test_plan_bank_needs_a_target():
    plan = plan_bank(500_000, {
        "threshold": 100_000,
        "reserve": 25_000,
        "target": "",
    })
    assert plan["send"] == 0
    assert "target" in plan["reason"].lower()


def test_plan_sell_keeps_the_whitelist():
    items = [{"name": "Sword", "rarity": "common", "quantity": 5}]
    assert plan_sell(items, {
        "whitelist": ["sword"],
        "duplicate_keep": 1,
    }) == []


def test_plan_sell_keeps_a_comma_string_whitelist():
    items = [
        {"name": "Fang", "quantity": 5},
        {"name": "Egg", "quantity": 3},
        {"name": "Sword", "quantity": 3},
    ]
    assert plan_sell(items, {
        "whitelist": "fang, egg",
        "duplicate_keep": 1,
        "max_sells_per_run": 3,
    }) == [{"name": "Sword", "quantity": 2}]
    assert plan_sell(items, {
        "whitelist": '["fang", "egg"]',
        "duplicate_keep": 1,
        "max_sells_per_run": 3,
    }) == [{"name": "Sword", "quantity": 2}]


def test_plan_sell_keeps_duplicates():
    result = plan_sell(ITEMS, {
        "duplicate_keep": 1,
        "max_sells_per_run": 3,
    })
    assert result == [{"name": "Sword", "quantity": 2}]


def test_plan_sell_ignores_an_unknown_rarity():
    """The game reports no rarity, so a made-up one must not add a sale."""
    items = [{"name": "Shovel", "rarity": "legendary", "quantity": 4}]
    result = plan_sell(items, {
        "duplicate_keep": 3,
        "max_sells_per_run": 3,
    })
    assert result == [{"name": "Shovel", "quantity": 1}]


def test_plan_sell_caps_the_batch():
    items = [
        {"name": f"Item {index}", "rarity": "common", "quantity": 2}
        for index in range(5)
    ]
    result = plan_sell(items, {
        "duplicate_keep": 0,
        "max_sells_per_run": 3,
    })
    assert [row["name"] for row in result] == [
        "Item 0",
        "Item 1",
        "Item 2",
    ]


def test_plan_sell_accepts_an_inventory_map():
    items = {"Sword": {"id": 1, "quantity": 3}}
    assert plan_sell(items, {"duplicate_keep": 1}) == [
        {"name": "Sword", "quantity": 2},
    ]


def test_best_equip_picks_the_top_rank():
    items = [
        {"name": "Shovel", "rarity": "common", "quantity": 1},
        {"name": "Sword", "rarity": "common", "quantity": 1},
        {"name": "Pickaxe", "rarity": "common", "quantity": 1},
    ]
    assert best_equip(items) == "Sword"


def test_best_equip_returns_none_without_gear():
    assert best_equip([]) is None
    assert best_equip([
        {"name": "Lootbox", "rarity": "common", "quantity": 3},
    ]) is None




@pytest.mark.asyncio
async def test_disabled_tick_sends_nothing(settings, fake_main, cog):
    settings["economy.enabled"] = False
    shared_state._state.cash_balance = BALANCE
    shared_state._state.inventory_summary = {
        "Sword": {"id": 1, "quantity": 3},
    }

    await cog.tick(mock.sentinel.channel)

    fake_main.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_dry_run_does_not_call_send(
    settings, fake_main, cog, caplog
):
    with caplog.at_level(logging.INFO, logger="cogs.economy"):
        summary = await cog.run_once(
            mock.sentinel.channel,
            dry_run=True,
            balance=BALANCE,
            items=ITEMS,
        )

    fake_main.send.assert_not_awaited()
    assert summary["dry_run"] is True
    assert "[economy] would send: w give banker 175000" in caplog.text
    assert "[economy] would send: w sell Sword 2" in caplog.text
    assert "[economy] would send: w equip Sword" in caplog.text
    assert any(
        "would send: w give banker 175000" in event.text
        for event in shared_state._state.events
    )


@pytest.mark.asyncio
async def test_real_run_sends_three_commands_in_order(
    settings, fake_main, cog
):
    channel = mock.sentinel.channel

    summary = await cog.run_once(
        channel,
        dry_run=False,
        balance=BALANCE,
        items=ITEMS,
    )

    sent = [call.args[1] for call in fake_main.send.await_args_list]
    assert sent == [
        "w give banker 175000",
        "w sell Sword 2",
        "w equip Sword",
    ]
    assert summary["errors"] == []
    assert cog.today_total() == 175_000
    assert cog.last_run() is not None


@pytest.mark.asyncio
async def test_a_second_run_is_refused_while_a_run_is_active(
    settings, fake_main, cog
):
    """The manual route must not start a second run on top of the first."""
    await cog._run_lock.acquire()
    try:
        summary = await cog.run_once(
            mock.sentinel.channel, dry_run=False, balance=BALANCE, items=ITEMS
        )
    finally:
        cog._run_lock.release()

    assert summary["busy"] is True
    assert summary["reason"] == RUN_BUSY_REASON
    assert summary["bank"] is None
    fake_main.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_later_run_still_works_after_a_busy_refusal(
    settings, fake_main, cog
):
    await cog._run_lock.acquire()
    try:
        await cog.run_once(
            mock.sentinel.channel, dry_run=False, balance=BALANCE, items=[]
        )
    finally:
        cog._run_lock.release()

    summary = await cog.run_once(
        mock.sentinel.channel, dry_run=False, balance=BALANCE, items=[]
    )

    assert summary["busy"] is False
    assert [call.args[1] for call in fake_main.send.await_args_list] == [
        "w give banker 175000"
    ]


@pytest.mark.asyncio
async def test_daily_cap_counts_real_sends(settings, fake_main, cog):
    channel = mock.sentinel.channel

    await cog.run_once(channel, dry_run=False, balance=BALANCE, items=[])
    await cog.run_once(channel, dry_run=False, balance=500_000, items=[])
    await cog.run_once(channel, dry_run=False, balance=500_000, items=[])

    sent = [call.args[1] for call in fake_main.send.await_args_list]
    assert sent == [
        "w give banker 175000",
        "w give banker 75000",
    ]
    assert cog.today_total() == 250_000


@pytest.mark.asyncio
async def test_a_transfer_that_spans_midnight_counts_toward_the_new_day(
    settings, fake_main, cog, monkeypatch
):
    """A send that crosses 00:00 UTC counts on the new day, not neither day."""
    cog._day = "2026-12-06"
    cog._today_total = 240_000
    calls = {"n": 0}

    def rolling_day():
        calls["n"] += 1
        return "2026-12-06" if calls["n"] == 1 else "2026-12-07"

    monkeypatch.setattr(
        Economy, "_utc_day", staticmethod(rolling_day)
    )

    await cog._run_bank(
        mock.sentinel.channel,
        500_000,
        {
            "target": "banker",
            "threshold": 100_000,
            "reserve": 25_000,
            "daily_cap": 250_000,
            "sent_today": 240_000,
        },
        False,
        {"bank": {}, "errors": []},
    )

    assert [call.args[1] for call in fake_main.send.await_args_list] == [
        "w give banker 10000"
    ]
    assert cog._day == "2026-12-07"
    assert cog.today_total() == 10_000


@pytest.mark.asyncio
async def test_tick_cooldown_blocks_a_second_run(
    settings, fake_main, cog
):
    shared_state._state.cash_balance = BALANCE
    shared_state._state.last_cash_check = time.monotonic()
    shared_state._state.inventory_summary = {
        "Sword": {"id": 1, "quantity": 3},
    }
    channel = mock.sentinel.channel

    await cog.tick(channel)
    await cog._task
    await cog.tick(channel)

    assert fake_main.send.await_count == 3


@pytest.mark.asyncio
async def test_tick_survives_a_send_failure(settings, fake_main, cog):
    fake_main.send.side_effect = RuntimeError("boom")
    shared_state._state.cash_balance = BALANCE
    shared_state._state.last_cash_check = time.monotonic()
    shared_state._state.inventory_summary = {
        "Sword": {"id": 1, "quantity": 3},
    }

    await cog.tick(mock.sentinel.channel)
    await cog._task

    assert fake_main.send.await_count == 3


@pytest.mark.asyncio
async def test_tick_returns_before_the_run_finishes(settings, fake_main, cog):
    """A slow send must not hold the main loop."""
    gate = asyncio.Event()

    async def slow_send(channel, text):
        await gate.wait()

    fake_main.send.side_effect = slow_send
    shared_state._state.cash_balance = BALANCE
    shared_state._state.last_cash_check = time.monotonic()
    shared_state._state.inventory_summary = {
        "Sword": {"id": 1, "quantity": 3},
    }

    await cog.tick(mock.sentinel.channel)

    assert cog._task is not None
    assert not cog._task.done()
    gate.set()
    await cog._task




def test_balance_is_fresh_honours_the_limit():
    assert balance_is_fresh(1_000.0, 60, now=1_030.0) is True
    assert balance_is_fresh(1_000.0, 60, now=1_100.0) is False
    assert balance_is_fresh(None, 60) is False
    assert balance_is_fresh(None, 0) is True


@pytest.mark.asyncio
async def test_bank_cap_survives_a_reload(settings, fake_main, state_file):
    """A restart must not reset the daily total."""
    first = Economy(bot=None)
    await first.run_once(
        mock.sentinel.channel, dry_run=False, balance=500_000, items=[]
    )
    assert first.today_total() == 250_000
    assert json.loads(state_file.read_text(encoding="utf-8")) == {
        "day": Economy._utc_day(),
        "total": 250_000,
    }

    settings["economy.bank_daily_cap"] = 400_000
    second = Economy(bot=None)
    assert second.today_total() == 250_000

    await second.run_once(
        mock.sentinel.channel, dry_run=False, balance=500_000, items=[]
    )

    sent = [call.args[1] for call in fake_main.send.await_args_list]
    assert sent == ["w give banker 250000", "w give banker 150000"]
    assert second.today_total() == 400_000


@pytest.mark.asyncio
async def test_day_rollover_resets_the_total(settings, fake_main, state_file):
    """A total from an older UTC day must not count against today."""
    state_file.write_text(
        json.dumps({"day": "2000-01-01", "total": 250_000}),
        encoding="utf-8",
    )

    fresh = Economy(bot=None)
    assert fresh.today_total() == 0

    await fresh.run_once(
        mock.sentinel.channel, dry_run=False, balance=200_000, items=[]
    )

    sent = [call.args[1] for call in fake_main.send.await_args_list]
    assert sent == ["w give banker 175000"]
    assert fresh.today_total() == 175_000
    assert load_state() == {
        "day": Economy._utc_day(),
        "total": 175_000,
    }


@pytest.mark.asyncio
async def test_stale_balance_blocks_the_transfer(settings, fake_main, cog):
    """An old cash check must not plan a give the account cannot fund."""
    shared_state._state.cash_balance = BALANCE
    shared_state._state.last_cash_check = time.monotonic() - 7200

    summary = await cog.run_once(
        mock.sentinel.channel, dry_run=False, items=[]
    )

    fake_main.send.assert_not_awaited()
    assert summary["bank"]["send"] == 0
    assert "stale" in summary["bank"]["reason"]


@pytest.mark.asyncio
async def test_missing_cash_check_blocks_the_transfer(settings, fake_main, cog):
    """last_cash_check of None means the balance was never read."""
    shared_state._state.cash_balance = BALANCE
    shared_state._state.last_cash_check = None

    summary = await cog.run_once(
        mock.sentinel.channel, dry_run=False, items=[]
    )

    fake_main.send.assert_not_awaited()
    assert summary["bank"]["send"] == 0


@pytest.mark.asyncio
async def test_fresh_balance_allows_the_transfer(settings, fake_main, cog):
    shared_state._state.cash_balance = BALANCE
    shared_state._state.last_cash_check = time.monotonic()

    await cog.run_once(mock.sentinel.channel, dry_run=False, items=[])

    sent = [call.args[1] for call in fake_main.send.await_args_list]
    assert sent == ["w give banker 175000"]


@pytest.mark.asyncio
async def test_corrupt_state_file_does_not_raise(
    settings, fake_main, state_file
):
    """A bad file must not stop the run.  The cap starts again at zero."""
    state_file.write_text("{not json", encoding="utf-8")

    broken = Economy(bot=None)
    assert broken.today_total() == 0

    await broken.run_once(
        mock.sentinel.channel, dry_run=False, balance=BALANCE, items=[]
    )

    sent = [call.args[1] for call in fake_main.send.await_args_list]
    assert sent == ["w give banker 175000"]
    assert load_state()["total"] == 175_000


@pytest.mark.asyncio
async def test_dry_run_writes_no_state_file(settings, fake_main, cog, state_file):
    """A dry run sends nothing, so the saved total must not move."""
    await cog.run_once(
        mock.sentinel.channel, dry_run=True, balance=BALANCE, items=[]
    )

    fake_main.send.assert_not_awaited()
    assert not state_file.exists()


def test_save_state_clamps_a_bad_total(state_file):
    assert save_state("2000-01-01", -5) is True
    assert load_state() == {"day": "2000-01-01", "total": 0}




















