"""Unit tests for praybot.py pure helpers (no gateway / network needed)."""

import logging
import random

import pytest

import praybot
from praybot import (
    PRAY_MAX_GAP_SEC,
    PRAY_MIN_GAP_SEC,
    PRAY_TARGET_ID,
    next_gap,
    pray_command,
    resume_count,
)


@pytest.fixture
def cfg(monkeypatch):
    """Patch config.get with an in-memory map."""
    values = {}

    def fake_get(path, default=None):
        return values.get(path, default)

    monkeypatch.setattr(praybot.config, "get", fake_get)
    return values



def test_next_gap_bounds(cfg):
    rng = random.Random(42)
    for _ in range(2000):
        gap = next_gap(rng)
        assert PRAY_MIN_GAP_SEC <= gap <= PRAY_MAX_GAP_SEC


def test_next_gap_is_gaussianish(cfg):
    rng = random.Random(7)
    gaps = [next_gap(rng) for _ in range(5000)]
    mean = sum(gaps) / len(gaps)
    assert 330 <= mean <= 360


def test_next_gap_uses_config_window(cfg):
    cfg["pray.gap_secs"] = [10.0, 20.0]
    rng = random.Random(3)
    for _ in range(500):
        assert 10.0 <= next_gap(rng) <= 20.0


def test_next_gap_swaps_reversed_pair(cfg):
    cfg["pray.gap_secs"] = [20.0, 10.0]
    rng = random.Random(3)
    for _ in range(500):
        assert 10.0 <= next_gap(rng) <= 20.0



def test_resume_count_uses_highest():
    ow = 111
    msgs = [
        (ow, "some noise"),
        (ow, f"wpray {PRAY_TARGET_ID} x3"),
        (ow, f"wpray {PRAY_TARGET_ID} x7"),
        (ow, f"wpray {PRAY_TARGET_ID} x4"),
        (ow, "wpray 9999 x99"),
    ]
    assert resume_count(msgs, PRAY_TARGET_ID, ow) == 7


def test_resume_count_case_and_spacing_tolerant():
    ow = 111
    msgs = [
        (ow, f"Wpray {PRAY_TARGET_ID} X 12"),
        (ow, f"wpray  {PRAY_TARGET_ID} x 9"),
    ]
    assert resume_count(msgs, PRAY_TARGET_ID, ow) == 12


def test_resume_count_ignores_other_authors():
    ow, other = 111, 222
    msgs = [
        (other, f"wpray {PRAY_TARGET_ID} x50"),
        (ow, f"wpray {PRAY_TARGET_ID} x13"),
        (other, f"wpray {PRAY_TARGET_ID} x99"),
    ]
    assert resume_count(msgs, PRAY_TARGET_ID, ow) == 13


def test_resume_count_no_match_returns_zero():
    assert resume_count([(1, "hello"), (1, "wpray 111 x3")], PRAY_TARGET_ID, 1) == 0


def test_resume_count_empty():
    assert resume_count([], PRAY_TARGET_ID, 123) == 0



def test_pray_command_format(cfg):
    assert pray_command(4) == f"wpray {PRAY_TARGET_ID} x4"
    assert pray_command(5) == f"wpray {PRAY_TARGET_ID} x5"


def test_pray_command_reads_target_from_config(cfg):
    cfg["pray.target_id"] = 999
    assert pray_command(3) == "wpray 999 x3"


def test_pray_start_count_reads_config(cfg):
    cfg["pray.start_count"] = 42
    assert praybot.pray_start_count() == 42


def test_pray_start_count_rejects_bad_value(cfg):
    cfg["pray.start_count"] = "not a number"
    assert praybot.pray_start_count() == praybot.START_COUNT


def test_pray_enabled_reads_config(cfg):
    assert praybot.pray_enabled() is True
    cfg["pray.enabled"] = False
    assert praybot.pray_enabled() is False


def test_halt_exempt_ids_reads_config(cfg):
    cfg["pray.halt_exempt_ids"] = [11, 22]
    assert praybot.pray_halt_exempt_ids() == {11, 22}



@pytest.mark.asyncio
async def test_disabled_driver_stops_cleanly(cfg, caplog):
    cfg["pray.enabled"] = False
    bot = object.__new__(praybot.PrayerBot)
    with caplog.at_level(logging.INFO, logger="praybot"):
        await bot._pray_driver(None)
    stopped = [r for r in caplog.records if "pray.enabled" in r.getMessage()]
    assert len(stopped) == 1
