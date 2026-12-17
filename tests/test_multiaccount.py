"""multiaccount.py — pure merge and share maths.

The helpers take plain snapshot dicts.  These tests use no server and no
network.  They pin the gem slot rule, the share maths and the leader pick.
"""

import time

import pytest

from cogs import multiaccount


def _snap(cash=1000, cycle=10, gems=(1, 3), star=False, inv=None):
    return {
        "cash_balance": cash,
        "cycle": cycle,
        "started_at": 1000.0,
        "active_gems": list(gems),
        "star_gem_active": star,
        "required_gems": [1, 3, 4],
        "autohunt_running": False,
        "lootboxes": 2,
        "crates": 3,
        "inventory_summary": inv or {},
        "cash_history": [
            {"ts": 1000.0, "balance": 100},
            {"ts": 4600.0, "balance": 200},
        ],
    }


def test_gem_slots_counts_only_required_and_star():
    slots = multiaccount.gem_slots(_snap(gems=(1, 2, 3, 7), star=True))
    assert slots["required"] == [1, 3, 4]
    assert slots["active_required"] == [1, 3]
    assert slots["missing"] == [4]
    assert slots["star_active"] is True
    assert slots["star_mode"] is False


def test_gem_slots_defaults_to_1_3_4():
    slots = multiaccount.gem_slots({"active_gems": ["gem1", "gem4"]})
    assert slots["required"] == [1, 3, 4]
    assert slots["active_required"] == [1, 4]
    assert slots["missing"] == [3]


def test_summarize_totals_shares_and_leaders():
    rows = [
        {"name": "main", "online": True, "is_self": True, "enabled": True,
         "lean": multiaccount.lean_from_snapshot(_snap(cash=750, cycle=30, gems=(1, 3, 4)))},
        {"name": "alt", "online": True, "is_self": False, "enabled": True,
         "lean": multiaccount.lean_from_snapshot(_snap(cash=250, cycle=10, gems=(1,)))},
        {"name": "off", "online": False, "is_self": False, "enabled": True,
         "lean": multiaccount.lean_from_snapshot(None)},
    ]
    multiaccount.enrich_rows(rows)
    summary = multiaccount.summarize(rows)
    assert rows[0]["cash_share"] == 75.0
    assert rows[0]["cycle_share"] == 75.0
    assert rows[1]["cash_share"] == 25.0
    assert rows[2]["cash_share"] == 0.0
    assert summary["total_cash"] == 1000
    assert summary["total_cycles"] == 40
    assert summary["accounts_online"] == 2
    assert summary["leaders"]["richest"] == {"account": "main", "value": 750}
    assert summary["leaders"]["busiest"] == {"account": "main", "value": 30}
    assert any("off is enabled but offline" in flag for flag in summary["attention"])
    assert any("misses gem 3, 4" in flag for flag in summary["attention"])


def test_merged_inventory_sums_quantities_and_keeps_image():
    rows = [
        {"name": "main", "online": True,
         "lean": multiaccount.lean_from_snapshot(_snap(inv={
             "crate": {"quantity": 3, "img": "http://x/crate.png"},
             "gem": {"quantity": 1},
         }))},
        {"name": "alt", "online": True,
         "lean": multiaccount.lean_from_snapshot(_snap(inv={
             "crate": {"quantity": 2},
             "rock": {"quantity": 5},
         }))},
        {"name": "off", "online": False,
         "lean": multiaccount.lean_from_snapshot(_snap(inv={"crate": {"quantity": 99}}))},
    ]
    merged = multiaccount.merged_inventory(rows)
    by_name = {item["name"]: item for item in merged}
    assert by_name["crate"]["quantity"] == 5
    assert by_name["crate"]["img"] == "http://x/crate.png"
    assert by_name["rock"]["quantity"] == 5


def test_estimate_hunts_with_stock_and_active_gems():
    snap = {
        "active_gems": [1, 3, 4],
        "required_gems": [1, 3, 4],
        "inventory_summary": {
            "egem1": {"quantity": 2},
            "mgem3": {"quantity": 1},
            "rgem4": {"quantity": 3},
            "fstar": {"quantity": 1},
        },
    }
    est = multiaccount.estimate_hunts(snap)
    assert est["slots"]["1"]["hunts"] == 225
    assert est["slots"]["3"]["hunts"] == 87
    assert est["slots"]["4"]["hunts"] == 166
    assert est["bottleneck_hunts"] == 87
    assert est["bottleneck_slot"] == 3
    assert est["animals_per_hunt"] == 6
    assert est["star_stock_qty"] == 1


def test_estimate_hunts_without_any_gems():
    est = multiaccount.estimate_hunts({"active_gems": [], "inventory_summary": {}})
    assert est["bottleneck_hunts"] == 0
    assert est["slots"]["1"]["hunts"] == 0
    assert est["slots"]["3"]["hunts"] == 0


def test_estimate_hunts_lucky_alone_has_no_empowering_drain():
    snap = {
        "active_gems": [3],
        "inventory_summary": {"mgem3": {"quantity": 1}},
    }
    est = multiaccount.estimate_hunts(snap)
    assert est["slots"]["3"]["hunts"] == 1050
    assert est["animals_per_hunt"] == 1


def test_estimate_hunts_inventory_gem4_without_requirement_has_no_drain():
    snap = {
        "active_gems": [],
        "required_gems": [1, 3],
        "inventory_summary": {
            "cgem3": {"quantity": 10},
            "cgem4": {"quantity": 5},
        },
    }
    est = multiaccount.estimate_hunts(snap)
    assert est["slots"]["3"]["hunts"] == 10 * multiaccount.TIER_ANIMALS["c"]


def test_merged_inventory_keeps_first_seen_order():
    rows = [
        {"name": "main", "online": True,
         "lean": multiaccount.lean_from_snapshot(_snap(inv={
             "small": {"quantity": 1},
             "crate": {"quantity": 3},
         }))},
        {"name": "alt", "online": True,
         "lean": multiaccount.lean_from_snapshot(_snap(inv={
             "crate": {"quantity": 2},
             "big": {"quantity": 99},
         }))},
    ]
    merged = multiaccount.merged_inventory(rows)
    assert [item["name"] for item in merged] == ["small", "crate", "big"]


def test_estimate_hunts_covers_all_inventory_gems_and_average_time():
    snap = {
        "active_gems": [1, 3, 4],
        "required_gems": [1, 3, 4],
        "started_at": time.time() - 3600,
        "cycle": 36,
        "inventory_summary": {
            "egem1": {"quantity": 2},
            "mgem3": {"quantity": 1},
            "rgem4": {"quantity": 3},
            "cgem2": {"quantity": 3},
        },
    }
    est = multiaccount.estimate_hunts(snap)
    assert 2 in est["slot_numbers"]
    assert "2" in est["slots"]
    assert est["avg_hunt_secs"] == pytest.approx(100.0, abs=1.0)
    assert est["bottleneck_secs"] == pytest.approx(
        est["bottleneck_hunts"] * 100.0, abs=2.0
    )
    assert est["bottleneck_slot"] in (1, 3, 4)
    assert est["slots"]["2"]["secs"] == pytest.approx(
        est["slots"]["2"]["hunts"] * est["avg_hunt_secs"], abs=0.1
    )
