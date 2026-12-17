"""multiaccount.py - live multi-account rows and combined figures.

One account runs in one process.  Each process serves its own
``/api/status`` snapshot on its own dashboard port.  This module turns
those snapshots into one lean row per account.  It also computes the
combined figures that the Overview and Analytics pages show.

The pure helpers take plain dicts.  Tests call them without a server.
No function returns a token.  No function logs a profile value.
"""

from __future__ import annotations

import contextlib
import os
import re
import time
from typing import Any

DEFAULT_REQUIRED_GEMS = (1, 3, 4)
ACCOUNT_RE = re.compile(r"^[a-z0-9_-]{1,64}$")

TIER_HUNTS = {"c": 25, "u": 25, "r": 50, "e": 75, "m": 75, "l": 100, "f": 100}
TIER_ANIMALS = {"c": 50, "u": 100, "r": 250, "e": 450, "m": 525, "l": 800, "f": 1000}
TIER_EFFECT = {"c": 1, "u": 3, "r": 4, "e": 5, "m": 6, "l": 7, "f": 9}
RARITY_BEST_FIRST = ("f", "l", "e", "m", "r", "u", "c")


def self_name() -> str:
    """Return this process account slug.

    The environment wins (child processes).  Without it, the selected
    profile names this process (the primary account).  Last resort is
    ``main`` for rows that predate account tracking.
    """
    name = str(os.getenv("OWO_ACCOUNT_NAME", "") or "").strip().lower()
    if name:
        return name
    with contextlib.suppress(Exception):
        from core import account as account_module

        profile = account_module.select_profile()
        if profile is not None and getattr(profile, "name", ""):
            return str(profile.name).strip().lower()
    return "main"


def clean_account(value: Any) -> str:
    """Return a safe account slug, or an empty string."""
    text = str(value or "").strip().lower()
    if text in ("", "all", "self"):
        return text
    return text if ACCOUNT_RE.fullmatch(text) else ""


def required_gems_of(snap: dict | None) -> list[int]:
    """Return the required gem numbers from one snapshot."""
    raw = (snap or {}).get("required_gems")
    numbers: list[int] = []
    if isinstance(raw, (list, tuple, set)):
        for item in raw:
            if isinstance(item, bool):
                continue
            try:
                number = int(item)
            except (TypeError, ValueError):
                continue
            if 1 <= number <= 9 and number not in numbers:
                numbers.append(number)
    if not numbers:
        numbers = list(DEFAULT_REQUIRED_GEMS)
    return sorted(numbers)


def gem_numbers_of(snap: dict | None) -> list[int]:
    """Return the active gem numbers from one snapshot."""
    numbers: list[int] = []
    for item in (snap or {}).get("active_gems") or []:
        value = item.get("num", "") if isinstance(item, dict) else item
        text = str(value or "").strip()
        if text.lower().startswith("gem"):
            text = text[3:]
        if text.isdigit():
            number = int(text)
            if number not in numbers:
                numbers.append(number)
    return sorted(numbers)


def gem_slots(snap: dict | None) -> dict:
    """Return the gem slot state for one snapshot.

    Only the required gem numbers and the star gem count as slots.
    A parser can report other numbers.  The page must not show them.
    """
    snap = snap or {}
    required = required_gems_of(snap)
    active = set(gem_numbers_of(snap))
    return {
        "required": required,
        "active_required": [n for n in required if n in active],
        "missing": [n for n in required if n not in active],
        "star_active": bool(snap.get("star_gem_active")),
        "star_mode": bool(snap.get("star_gems_mode")),
    }


def _gem_stock(snap: dict, number: int) -> dict:
    """Return quantity by rarity for one gem number in inventory."""
    inventory = snap.get("inventory_summary") or {}
    if not isinstance(inventory, dict):
        return {}
    stock: dict[str, int] = {}
    for rarity in RARITY_BEST_FIRST:
        entry = inventory.get(f"{rarity}gem{number}")
        if isinstance(entry, dict):
            qty = int(_number(entry.get("quantity")))
            if qty > 0:
                stock[rarity] = qty
    return stock


def _best_rarity(stock: dict) -> str | None:
    """Return the best rarity present in a stock dict, or None."""
    for rarity in RARITY_BEST_FIRST:
        if rarity in stock:
            return rarity
    return None


def estimate_hunts(snap: dict | None) -> dict:
    """Estimate hunts left from gem stock plus the active gems.

    Wiki model: gem 1 drains per hunt, gem 3 drains per animal
    caught, gem 4 drains per animal doubled.  The estimate counts
    an active gem as fresh at the best tier owned for its slot.
    Lucky drains twice as fast while an Empowering gem is up.
    """
    snap = snap or {}
    required = required_gems_of(snap)
    active = set(gem_numbers_of(snap))
    scanned: set[int] = set()
    inv_scan = snap.get("inventory_summary") or {}
    if isinstance(inv_scan, dict):
        for key, entry in inv_scan.items():
            if not isinstance(entry, dict):
                continue
            if _int(entry.get("quantity")) <= 0:
                continue
            match = re.fullmatch(r"[a-z]?gem([1-9])", str(key))
            if match:
                scanned.add(int(match.group(1)))
    slot_numbers = sorted(set(required) | scanned)
    stocks = {n: _gem_stock(snap, n) for n in slot_numbers}
    best = {n: _best_rarity(stocks[n]) for n in slot_numbers}

    hunt_effect = 0
    if 1 in stocks and (1 in active or best.get(1)):
        hunt_effect = TIER_EFFECT[best.get(1) or "c"]
    animals_per_hunt = 1 + hunt_effect
    empowering_up = 4 in active or (4 in required and bool(stocks.get(4)))

    slots: dict[str, dict] = {}
    for number in slot_numbers:
        stock = stocks[number]
        top = best[number]
        if number == 1:
            total = sum(qty * TIER_HUNTS[rarity] for rarity, qty in stock.items())
            if number in active:
                total += TIER_HUNTS[top or "c"]
            slots[str(number)] = {
                "hunts": total, "active": number in active,
                "stock_qty": sum(stock.values()), "best": top,
            }
        else:
            total_animals = sum(
                qty * TIER_ANIMALS[rarity] for rarity, qty in stock.items()
            )
            if number in active:
                total_animals += TIER_ANIMALS[top or "c"]
            drain = animals_per_hunt
            if number == 3 and empowering_up:
                drain *= 2
            hunts = int(total_animals // drain) if drain > 0 else 0
            slots[str(number)] = {
                "hunts": hunts, "active": number in active,
                "stock_qty": sum(stock.values()), "best": top,
            }
    bottleneck_slot = None
    bottleneck_hunts = None
    for number in required:
        value = slots[str(number)]["hunts"]
        if bottleneck_hunts is None or value < bottleneck_hunts:
            bottleneck_hunts = value
            bottleneck_slot = number
    cycle_value = _int(snap.get("cycle"))
    started_value = _number(snap.get("started_at"))
    if cycle_value > 0 and started_value > 0:
        uptime_value = max(0.0, time.time() - started_value)
        avg_hunt_secs = round(uptime_value / cycle_value, 2)
    else:
        avg_hunt_secs = 0.0
    for slot in slots.values():
        slot["secs"] = round(slot["hunts"] * avg_hunt_secs, 1)
    star_stock: dict[str, int] = {}
    inventory = snap.get("inventory_summary") or {}
    if isinstance(inventory, dict):
        for rarity in RARITY_BEST_FIRST:
            entry = inventory.get(f"{rarity}star")
            if isinstance(entry, dict):
                qty = int(_number(entry.get("quantity")))
                if qty > 0:
                    star_stock[rarity] = qty
    return {
        "slots": slots,
        "bottleneck_hunts": bottleneck_hunts or 0,
        "bottleneck_slot": bottleneck_slot,
        "animals_per_hunt": animals_per_hunt,
        "star_stock_qty": sum(star_stock.values()),
        "star_active": bool(snap.get("star_gem_active")),
        "avg_hunt_secs": avg_hunt_secs,
        "bottleneck_secs": round((bottleneck_hunts or 0) * avg_hunt_secs, 1),
        "slot_numbers": slot_numbers,
    }


def _number(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _int(value: Any) -> int:
    return int(_number(value))


def lean_from_snapshot(snap: dict | None, now: float | None = None, estimate: dict | None = None) -> dict:
    """Return the small live row that the combined view needs."""
    snap = snap or {}
    if not isinstance(estimate, dict) or not estimate:
        carried = snap.get("gem_estimate")
        estimate = carried if isinstance(carried, dict) and carried else estimate_hunts(snap)
    stamp = time.time() if now is None else float(now)
    history = snap.get("cash_history") or []
    points = [
        (_number(point.get("ts")), _int(point.get("balance")))
        for point in history
        if isinstance(point, dict)
    ]
    points.sort()
    cash_delta = 0
    cash_per_hour = 0.0
    if len(points) >= 2:
        cash_delta = points[-1][1] - points[0][1]
        span_hours = (points[-1][0] - points[0][0]) / 3600.0
        if span_hours > 0:
            cash_per_hour = cash_delta / span_hours
    started_at = _number(snap.get("started_at"))
    uptime_secs = max(0.0, stamp - started_at) if started_at > 0 else 0.0
    cycle = _int(snap.get("cycle"))
    inventory = snap.get("inventory_summary") or {}
    if not isinstance(inventory, dict):
        inventory = {}
    checklist_raw = snap.get("checklist_items")
    quest_rows_raw = snap.get("quest_rows")
    deadline_raw = snap.get("autohunt_deadline")
    return_at_raw = snap.get("autohunt_return_at")
    topgg_detected_raw = snap.get("topgg_captcha_detected_at")
    return {
        "cash_balance": snap.get("cash_balance"),
        "cycle": cycle,
        "started_at": snap.get("started_at"),
        "uptime_secs": round(uptime_secs, 1),
        "cycles_per_hour": round(cycle / (uptime_secs / 3600.0), 2) if uptime_secs > 0 else 0.0,
        "cash_delta_window": cash_delta,
        "cash_per_hour": round(cash_per_hour, 2),
        "autohunt_running": bool(snap.get("autohunt_running")),
        "autohunt_remaining": _number(snap.get("autohunt_remaining")),
        "autohunt_deadline": _number(deadline_raw) if deadline_raw is not None else None,
        "autohunt_return_at": _number(return_at_raw) if return_at_raw is not None else None,
        "channel_name": str(snap.get("channel_name") or ""),
        "checklist_items": list(checklist_raw) if isinstance(checklist_raw, list) else [],
        "quest_rows": list(quest_rows_raw) if isinstance(quest_rows_raw, list) else [],
        "topgg_captcha_pending": bool(snap.get("topgg_captcha_pending")),
        "topgg_captcha_provider": str(snap.get("topgg_captcha_provider") or ""),
        "topgg_captcha_detected_at": _number(topgg_detected_raw) if topgg_detected_raw is not None else None,
        "avg_hunt_secs": _number(estimate.get("avg_hunt_secs")),
        "bottleneck_secs": _number(estimate.get("bottleneck_secs")),
        "loop_paused": bool(snap.get("loop_paused")),
        "lootboxes": _int(snap.get("lootboxes")),
        "crates": _int(snap.get("crates")),
        "zoo_sold_total": _int(snap.get("zoo_sold_total")),
        "last_zoo_sell_cowoncy": _int(snap.get("last_zoo_sell_cowoncy")),
        "quests_count": _int(snap.get("quests_count")),
        "boss_tickets": _int(snap.get("boss_tickets")),
        "captcha_detected": bool(snap.get("captcha_detected")),
        "schedule_active": bool(snap.get("schedule_active", True)),
        "humanizer_state": str(snap.get("humanizer_state") or ""),
        "watchdog_state": str(snap.get("watchdog_state") or ""),
        "inventory_kinds": len(inventory),
        "inventory_summary": inventory,
        "gems": gem_slots(snap),
        "gem_estimate": estimate,
        "discord_name": str(snap.get("discord_name") or ""),
        "discord_id": str(snap.get("discord_id") or ""),
        "avatar_url": str(snap.get("avatar_url") or ""),
    }


def attention_flags(row: dict) -> list[str]:
    """Return plain-language flags for one account row."""
    flags: list[str] = []
    label = "this account" if row.get("is_self") else str(row.get("name") or "account")
    if not row.get("online"):
        if row.get("enabled", True):
            flags.append(f"{label} is enabled but offline")
        return flags
    lean = row.get("lean") or {}
    gems = row.get("gems") or lean.get("gems") or {}
    missing = gems.get("missing") or []
    if missing:
        shown = ", ".join(str(n) for n in missing)
        flags.append(f"{label} misses gem {shown}")
    if row.get("captcha_detected") or lean.get("captcha_detected"):
        flags.append(f"{label} waits on a captcha")
    if row.get("loop_paused") or lean.get("loop_paused"):
        flags.append(f"{label} has the loop paused")
    return flags


def merged_inventory(rows: list[dict]) -> list[dict]:
    """Merge inventory summaries by item name and sum quantities."""
    merged: dict[str, dict] = {}
    for row in rows:
        if not row.get("online"):
            continue
        lean = row.get("lean") or {}
        for name, raw_entry in (lean.get("inventory_summary") or {}).items():
            entry = raw_entry if isinstance(raw_entry, dict) else {}
            slot = merged.setdefault(
                str(name),
                {"name": str(name), "quantity": 0, "img": "", "id": entry.get("id")},
            )
            slot["quantity"] += _int(entry.get("quantity"))
            if not slot["img"] and isinstance(entry.get("img"), str):
                slot["img"] = entry["img"]
    return [slot for slot in merged.values() if slot["quantity"] > 0]


def summarize(rows: list[dict]) -> dict:
    """Return combined totals, shares, leaders and attention flags."""
    online = [row for row in rows if row.get("online")]
    total_cash = sum(_int((row.get("lean") or {}).get("cash_balance")) for row in online)
    total_cycles = sum(_int((row.get("lean") or {}).get("cycle")) for row in online)
    hunting = [row for row in online if (row.get("lean") or {}).get("autohunt_running")]
    flags: list[str] = []
    for row in rows:
        flags.extend(attention_flags(row))

    def leader(key, lean_key=None):
        best = None
        best_value = None
        for row in online:
            value = _int((row.get("lean") or {}).get(lean_key or key))
            if best_value is None or value > best_value:
                best = row.get("name")
                best_value = value
        return {"account": best, "value": best_value}

    return {
        "accounts_total": len(rows),
        "accounts_online": len(online),
        "accounts_hunting": len(hunting),
        "hunting_names": [str(row.get("name")) for row in hunting],
        "total_cash": total_cash,
        "total_cycles": total_cycles,
        "total_lootboxes": sum(_int((r.get("lean") or {}).get("lootboxes")) for r in online),
        "total_crates": sum(_int((r.get("lean") or {}).get("crates")) for r in online),
        "total_zoo_sold": sum(_int((r.get("lean") or {}).get("zoo_sold_total")) for r in online),
        "total_quests_loaded": sum(_int((r.get("lean") or {}).get("quests_count")) for r in online),
        "total_boss_tickets": sum(_int((r.get("lean") or {}).get("boss_tickets")) for r in online),
        "total_cash_per_hour": round(
            sum(_number((r.get("lean") or {}).get("cash_per_hour")) for r in online), 2
        ),
        "leaders": {
            "richest": leader("cash_balance"),
            "busiest": leader("cycle"),
            "most_stocked": {
                "account": max(
                    (str(r.get("name")) for r in online),
                    key=lambda name: sum(
                        _int((r.get("lean") or {}).get(k))
                        for r in online if str(r.get("name")) == name
                        for k in ("lootboxes", "crates")
                    ),
                    default=None,
                ),
                "value": max(
                    (
                        _int((r.get("lean") or {}).get("lootboxes"))
                        + _int((r.get("lean") or {}).get("crates"))
                        for r in online
                    ),
                    default=None,
                ),
            },
        },
        "attention": flags,
        "merged_inventory": merged_inventory(rows)[:24],
    }


def enrich_rows(rows: list[dict]) -> list[dict]:
    """Add cash and cycle shares to each row in place. Return the rows."""
    online = [row for row in rows if row.get("online")]
    total_cash = sum(_int((r.get("lean") or {}).get("cash_balance")) for r in online)
    total_cycles = sum(_int((r.get("lean") or {}).get("cycle")) for r in online)
    for row in rows:
        lean = row.get("lean") or {}
        cash = _int(lean.get("cash_balance")) if row.get("online") else 0
        cycles = _int(lean.get("cycle")) if row.get("online") else 0
        row["cash_share"] = round(cash * 100.0 / total_cash, 2) if total_cash > 0 else 0.0
        row["cycle_share"] = round(cycles * 100.0 / total_cycles, 2) if total_cycles > 0 else 0.0
        row["state"] = row_state(row)
    return rows


def row_state(row: dict) -> str:
    """Return one short state word for one account row."""
    if not row.get("online"):
        return "offline" if row.get("enabled", True) else "disabled"
    lean = row.get("lean") or {}
    if lean.get("captcha_detected"):
        return "captcha"
    if lean.get("autohunt_running"):
        return "hunting"
    if lean.get("loop_paused"):
        return "paused"
    return "running"
