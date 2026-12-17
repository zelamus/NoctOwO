"""
shared_state.py — Thread-safe shared state for the NoctOwo dashboard and features.

All mutable fields are protected by an asyncio.Lock so the aiohttp.web dashboard
can read them without blocking the main bot loop.

Typed event log and rolling cash history added for the premium dashboard redesign.
"""

import asyncio
import collections
import contextlib
import dataclasses
import datetime
import enum
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)


class EventKind(enum.StrEnum):
    """Categorised event kinds that the dashboard timeline renders as filter chips."""
    CASH     = "cash"
    ZOO      = "zoo"
    AUTOHUNT = "autohunt"
    GEM      = "gem"
    FLOOTBOX = "flootbox"
    QUEST    = "quest"
    BOSS     = "boss"
    CAPTCHA  = "captcha"
    SYSTEM   = "system"


class EventPriority(enum.StrEnum):
    INFO  = "info"
    OK    = "ok"
    WARN  = "warn"
    ERROR = "error"


@dataclass(frozen=True)
class Event:
    """A single typed event for the dashboard timeline."""
    kind: EventKind
    priority: EventPriority
    ts: float
    text: str
    meta: dict[str, Any] = field(default_factory=dict)


EVENT_LOG_MAX = 100
CASH_HISTORY_MAX = 288




def _env_account_name() -> str:
    """Return the account slug from the environment, or ``main``."""
    name = str(os.getenv("OWO_ACCOUNT_NAME", "") or "").strip()
    return name or "main"


@dataclass
class BotStatus:
    """Snapshot of current bot state, consumed by the dashboard and features."""

    account_name: str = field(default_factory=_env_account_name)
    discord_name: str = ""
    discord_id: str = ""
    avatar_url: str = ""

    cycle: int = 0
    started_at: float = field(default_factory=time.time)

    cash_balance: int | None = None
    last_cash_check: float | None = None

    last_zoo_sell_cycle: int = 0
    last_zoo_sell_cowoncy: int = 0
    zoo_sold_total: int = 0

    active_gems: set = field(default_factory=set)
    star_gem_active: bool = False
    star_gems_mode: bool = False

    channel_event_active: bool = False
    channel_event_ends_at: float | None = None
    crate_open_mode: bool = False
    crate_open_stage: str = "off"

    loop_paused: bool = False

    lootboxes: int = 0
    crates: int = 0
    inventory_summary: dict = field(default_factory=dict)

    wcl_reset_secs: int | None = None
    topgg_vote_status: str = ""
    topgg_vote_at: float | None = None
    topgg_next_vote_at: str = ""
    topgg_captcha_pending: bool = False
    topgg_captcha_provider: str = ""
    topgg_captcha_detected_at: float | None = None
    topgg_captcha_sitekey: str = ""
    lootboxes_wcl: int = 0
    crates_wcl: int = 0
    lootboxes_found_wcl: int = 0
    crates_found_wcl: int = 0

    checklist_items: list = field(default_factory=list)
    quest_rows: list = field(default_factory=list)
    channel_name: str = ""
    quests: list[str] = field(default_factory=list)
    quests_count: int = 0

    autohunt_running: bool = False
    autohunt_remaining: float = 0.0
    autohunt_deadline: float | None = None
    autohunt_return_at: float | None = None

    boss_tickets: int = 0

    captcha_detected: bool = False
    captcha_panel_enabled: bool = True
    captcha_kind: str = ""
    captcha_image_url: str = ""
    captcha_letter_count: int = 0
    captcha_answers_tried: int = 0
    captcha_detected_at: float | None = None
    captcha_last_reminder_at: float | None = None
    captcha_resume_at: float | None = None
    captcha_balance: int | None = None
    captcha_solves_left: int | None = None
    captcha_balance_checked_at: float | None = None
    captcha_solver_used: str = ""
    captcha_wrong_answers: int = 0
    captcha_hcaptcha_sitekey: str = ""

    humanizer_state: str = "idle"
    schedule_active: bool = True

    last_command_at: float | None = None
    watchdog_state: str = "disabled"
    watchdog_last_check: float = 0.0
    watchdog_stall_secs: int = 0
    watchdog_restarts: int = 0
    watchdog_reason: str = ""

    huntbot_level: int = 0
    huntbot_essence: int = 0
    huntbot_traits: dict = field(default_factory=dict)

    activity_log: list[str] = field(default_factory=list)

    events: list[Event] = field(default_factory=list)

    cash_history: collections.deque = field(
        default_factory=lambda: collections.deque(maxlen=CASH_HISTORY_MAX)
    )



_state = BotStatus()
_lock = asyncio.Lock()




async def update(**kwargs) -> None:
    """Atomically update one or more fields."""
    async with _lock:
        for k, v in kwargs.items():
            if hasattr(_state, k):
                setattr(_state, k, v)
            else:
                log.warning("shared_state.update drops unknown key %s.", k)


async def add_event(
    kind: str | EventKind,
    text: str,
    priority: str | EventPriority = EventPriority.INFO,
    meta: dict[str, Any] | None = None,
    max_entries: int = EVENT_LOG_MAX,
) -> None:
    """Append a typed event (most-recent first). Keeps at most ``max_entries`` entries."""
    limit = max(0, int(max_entries))
    async with _lock:
        kind_enum = EventKind(kind) if isinstance(kind, str) else kind
        prio_enum = EventPriority(priority) if isinstance(priority, str) else priority
        ev = Event(
            kind=kind_enum,
            priority=prio_enum,
            ts=time.time(),
            text=text,
            meta=meta or {},
        )
        _state.events.insert(0, ev)
        del _state.events[limit:]
        ts_str = time.strftime("%H:%M:%S")
        _state.activity_log.insert(0, f"[{ts_str}] {text}")
        del _state.activity_log[limit:]


async def cash_history_append(
    balance: int,
    ts: float | None = None,
) -> None:
    """Append a {ts, balance} dict to the rolling cash_history buffer (max CASH_HISTORY_MAX)."""
    if not isinstance(balance, int):
        raise TypeError(f"balance must be int, got {type(balance).__name__}")
    async with _lock:
        _state.cash_history.append({
            "ts": ts if ts is not None else time.time(),
            "balance": balance,
        })


async def append_log(entry: str, max_entries: int = 100) -> None:
    """Legacy shim — delegates to add_event with kind=SYSTEM and the given cap."""
    await add_event(EventKind.SYSTEM, entry, EventPriority.INFO, max_entries=max_entries)




def _walk(obj: Any) -> Any:
    """Recursively convert dataclasses, deques, sets, bytes, datetime → JSON-safe types."""
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: _walk(getattr(obj, f.name)) for f in dataclasses.fields(obj)}
    if isinstance(obj, collections.deque):
        return [_walk(item) for item in obj]
    if isinstance(obj, set):
        return sorted(obj, key=str)
    if isinstance(obj, datetime.datetime):
        return obj.isoformat()
    if isinstance(obj, bytes):
        return obj.decode("utf-8", "replace")
    if isinstance(obj, dict):
        return {k: _walk(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_walk(item) for item in obj]
    return obj


async def get_snapshot() -> dict:
    """Return a JSON-safe snapshot dict for the dashboard.

    All keys from the old dashboard shape are preserved. New keys:
      - ``events``: list of typed Event dicts
      - ``cash_history``: list of ``{"ts": float, "balance": int}`` dicts
    """
    async with _lock:
        raw = dataclasses.asdict(_state)
    snapshot = _walk(raw)
    deadline = raw.get("autohunt_deadline")
    if deadline is not None:
        with contextlib.suppress(TypeError, ValueError):
            snapshot["autohunt_remaining"] = max(0.0, float(deadline) - time.time())
    return snapshot




def get_state_sync() -> BotStatus:
    """Synchronous read for internal use (no await). NOT thread-safe — only use from same event loop."""
    return _state
