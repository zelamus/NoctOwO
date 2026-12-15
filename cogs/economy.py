"""cogs/economy.py — bank transfer, auto-sell, and auto-equip.

The decision logic is pure.  ``plan_bank``, ``plan_sell`` and ``best_equip``
take plain data and return plain data, so a test needs no bot.
``Economy`` only sends the commands that the pure functions choose.

Every step has its own enable flag.  ``economy.enabled`` gates the tick and
``economy.dry_run`` gates the send.  Dry run is the default.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from typing import Any

from discord.ext import commands

from core import config, shared_state

log = logging.getLogger(__name__)

SECTION = "Economy"

BANK_THRESHOLD_DEFAULT = 100_000
BANK_RESERVE_DEFAULT = 25_000
BANK_CAP_DEFAULT = 250_000
DUPLICATE_KEEP_DEFAULT = 1
MAX_SELLS_DEFAULT = 3
COOLDOWN_DEFAULT = 900

BALANCE_MAX_AGE_DEFAULT = 1800

STATE_FILE = "economy_state.json"

RUN_BUSY_REASON = "a run is already active"

RANK_TABLE = {
    "scythe": 100,
    "sword": 96,
    "katana": 94,
    "axe": 92,
    "bow": 88,
    "gun": 86,
    "staff": 84,
    "wand": 82,
    "hammer": 80,
    "spear": 78,
    "dagger": 76,
    "knife": 74,
    "club": 72,
    "pickaxe": 60,
    "shovel": 56,
    "fishing rod": 52,
    "net": 48,
    "hoe": 44,
}

_RANKS_LONGEST_FIRST = tuple(
    sorted(RANK_TABLE.items(), key=lambda pair: len(pair[0]), reverse=True)
)

FIELDS = [
    dict(path="economy.enabled", type="bool", default=False,
         label="Economy automation", section=SECTION,
         help="Run the bank, sell, and equip steps on a timer."),
    dict(path="economy.dry_run", type="bool", default=True,
         label="Dry run", section=SECTION,
         help="Log every command and send nothing."),
    dict(path="economy.bank_enabled", type="bool", default=False,
         label="Bank transfer", section=SECTION,
         help="Send spare cash to the bank target."),
    dict(path="economy.bank_target", type="str", default="",
         label="Bank target", section=SECTION,
         help="Discord name or user ID for 'w give'. Empty skips the step."),
    dict(path="economy.bank_threshold", type="int", default=BANK_THRESHOLD_DEFAULT,
         min=0, label="Bank threshold", section=SECTION,
         help="Bank cash only when the balance is above this amount."),
    dict(path="economy.bank_reserve", type="int", default=BANK_RESERVE_DEFAULT,
         min=0, label="Bank reserve", section=SECTION,
         help="Cash to keep in the main account."),
    dict(path="economy.bank_daily_cap", type="int", default=BANK_CAP_DEFAULT,
         min=0, label="Daily transfer cap", section=SECTION,
         help="Maximum cash to send per UTC day. The total persists across restarts."),
    dict(path="economy.balance_max_age_secs", type="int",
         default=BALANCE_MAX_AGE_DEFAULT, min=0, max=86400,
         label="Balance age limit (s)", section=SECTION,
         help="Skip the bank step when the last cash check is older than this. 0 disables the check."),
    dict(path="economy.sell_enabled", type="bool", default=False,
         label="Auto-sell", section=SECTION,
         help="Sell duplicates above the keep count."),
    dict(path="economy.sell_whitelist", type="str_list", default=[],
         label="Sell whitelist", section=SECTION,
         help='Comma-separated item names that are never sold. '
              'Example: fang, egg.'),
    dict(path="economy.duplicate_keep", type="int", default=DUPLICATE_KEEP_DEFAULT,
         min=0, max=10, label="Duplicates to keep", section=SECTION,
         help="Keep this many copies of each item."),
    dict(path="economy.max_sells_per_run", type="int", default=MAX_SELLS_DEFAULT,
         min=1, max=20, label="Maximum sells per run", section=SECTION,
         help="Cap the number of sell commands in one run."),
    dict(path="economy.equip_enabled", type="bool", default=False,
         label="Auto-equip", section=SECTION,
         help="Equip the best tool or weapon in the inventory."),
    dict(path="economy.cooldown_secs", type="int", default=COOLDOWN_DEFAULT,
         min=60, max=86400, label="Cooldown (s)", section=SECTION,
         help="Minimum time between two automatic runs."),
]

config.register_fields(FIELDS)

_instance: Economy | None = None


def get_instance() -> Economy | None:
    """Return the loaded cog, or None before the cog is added."""
    return _instance




def _pick(settings: dict, *names: str, default: Any = None) -> Any:
    """Return the first key found in ``settings``, else ``default``."""
    for name in names:
        if name in settings:
            return settings[name]
    return default


def _to_int(
    value: Any,
    default: int,
    low: int | None = None,
    high: int | None = None,
) -> int:
    """Convert ``value`` to int and clamp it to the given bounds."""
    try:
        result = int(value)
    except (TypeError, ValueError):
        result = default
    if low is not None:
        result = max(low, result)
    if high is not None:
        result = min(high, result)
    return result


def _json_list(raw: Any) -> list[Any]:
    """Return a list from a JSON string, a list, or a bad value."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw) if raw.strip() else []
        except json.JSONDecodeError:
            raw = [part.strip() for part in raw.split(",") if part.strip()]
    if not isinstance(raw, (list, tuple, set)):
        return []
    return list(raw)


def _name_set(raw: Any) -> set[str]:
    """Return a lowercase set of names from a JSON list setting."""
    return {
        str(item).strip().lower()
        for item in _json_list(raw)
        if str(item).strip()
    }


def _as_items(items: Any) -> list[dict]:
    """Return a list of item dicts from a list or an inventory map."""
    if isinstance(items, dict):
        result: list[dict] = []
        for name, info in items.items():
            if isinstance(info, dict):
                result.append({
                    "name": str(name),
                    "quantity": info.get("quantity", 1),
                })
            else:
                result.append({
                    "name": str(name),
                    "quantity": info,
                })
        return result
    if not isinstance(items, (list, tuple)):
        return []
    return [item for item in items if isinstance(item, dict)]


def _item_rank(name: str) -> int | None:
    """Return the value rank of one item, or None when it is not gear."""
    lowered = name.lower()
    for keyword, rank in _RANKS_LONGEST_FIRST:
        if keyword in lowered:
            return rank
    return None




def plan_bank(balance: Any, settings: dict) -> dict:
    """Return ``{"send": int, "reason": str}`` for one bank transfer.

    ``settings`` accepts short keys (``threshold``, ``reserve``, ``daily_cap``,
    ``target``, ``sent_today``) and the long config names
    (``bank_threshold`` and so on).  The amount never goes below zero and
    never breaks the reserve or the UTC-day cap.
    """
    target = str(_pick(settings, "target", "bank_target", default="") or "").strip()
    threshold = _to_int(
        _pick(settings, "threshold", "bank_threshold",
              default=BANK_THRESHOLD_DEFAULT),
        BANK_THRESHOLD_DEFAULT,
    )
    reserve = _to_int(
        _pick(settings, "reserve", "bank_reserve", default=BANK_RESERVE_DEFAULT),
        BANK_RESERVE_DEFAULT,
    )
    daily_cap = _to_int(
        _pick(settings, "daily_cap", "bank_daily_cap", default=BANK_CAP_DEFAULT),
        BANK_CAP_DEFAULT,
    )
    sent_today = _to_int(
        _pick(settings, "sent_today", "today_total", default=0), 0
    )
    try:
        balance = int(balance)
    except (TypeError, ValueError):
        balance = 0

    if not target:
        return {"send": 0, "reason": "no bank target set"}
    if balance <= threshold:
        return {
            "send": 0,
            "reason": f"balance below threshold {threshold}",
        }
    amount = balance - reserve
    if amount <= 0:
        return {"send": 0, "reason": f"balance below reserve {reserve}"}
    remaining = max(0, daily_cap - max(0, sent_today))
    if remaining <= 0:
        return {"send": 0, "reason": f"daily cap {daily_cap} reached"}
    amount = min(amount, remaining)
    if amount <= 0:
        return {"send": 0, "reason": "nothing left to send"}
    return {"send": amount, "reason": f"balance above threshold {threshold}"}


def plan_sell(items: Any, settings: dict) -> list[dict]:
    """Return ``[{"name", "quantity"}]`` for one sell run.

    An item sells the copies above ``duplicate_keep``.  A whitelisted name
    never sells.  The result keeps the input order and stops at
    ``max_sells_per_run``.
    """
    whitelist = _name_set(
        _pick(settings, "whitelist", "sell_whitelist", default=[])
    )
    keep = _to_int(
        _pick(settings, "duplicate_keep", "keep",
              default=DUPLICATE_KEEP_DEFAULT),
        DUPLICATE_KEEP_DEFAULT,
        0,
        10,
    )
    max_sells = _to_int(
        _pick(settings, "max_sells_per_run", "max_sells",
              default=MAX_SELLS_DEFAULT),
        MAX_SELLS_DEFAULT,
        1,
        20,
    )

    result: list[dict] = []
    for item in _as_items(items):
        name = str(item.get("name") or "").strip()
        if not name or name.lower() in whitelist:
            continue
        quantity = _to_int(item.get("quantity"), 0)
        if quantity <= 0:
            continue
        sell = quantity - keep
        if sell <= 0:
            continue
        result.append({"name": name, "quantity": sell})
        if len(result) >= max_sells:
            break
    return result


def best_equip(items: Any) -> str | None:
    """Return the name of the best tool or weapon, or None."""
    best_name: str | None = None
    best_score = -1
    for item in _as_items(items):
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        rank = _item_rank(name)
        if rank is None:
            continue
        if rank > best_score:
            best_score = rank
            best_name = name
    return best_name




def empty_state() -> dict:
    """Return the empty daily-cap state."""
    return {"day": "", "total": 0}


def state_file_mtime(path: str | None = None) -> int | None:
    """Return the state file modification time in nanoseconds or None."""
    if path is None:
        path = STATE_FILE
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return None


def load_state(path: str | None = None) -> dict:
    """Return ``{"day": str, "total": int}`` from disk.

    The function returns the empty state for a missing file, a bad file, or a
    file that does not hold an object.  It never raises.
    """
    if path is None:
        path = STATE_FILE
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return empty_state()
    except Exception as exc:
        log.warning("[economy] could not read %s: %s", path, exc)
        return empty_state()
    if not isinstance(data, dict):
        log.warning("[economy] %s does not hold an object; ignored", path)
        return empty_state()
    return {
        "day": str(data.get("day") or ""),
        "total": _to_int(data.get("total"), 0, 0),
    }


def save_state(day: str, total: int, path: str | None = None) -> bool:
    """Write the day and the total to disk.  Return True on success.

    The write goes to a temporary file first, so a crash cannot leave a
    half-written file.  This function never raises.
    """
    if path is None:
        path = STATE_FILE
    payload = {"day": str(day), "total": _to_int(total, 0, 0)}
    try:
        tmp_path = f"{path}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
        os.replace(tmp_path, path)
    except Exception as exc:
        log.warning("[economy] could not save %s: %s", path, exc)
        return False
    return True


def balance_is_fresh(
    last_check: Any,
    max_age: int = BALANCE_MAX_AGE_DEFAULT,
    now: float | None = None,
) -> bool:
    """Return True when the last cash check is recent enough to plan a transfer.

    ``last_check`` is a ``time.monotonic()`` value from shared_state.  A value
    of None means no check has run, so the balance is not fresh.  A ``max_age``
    of 0 disables the check.
    """
    max_age = _to_int(max_age, BALANCE_MAX_AGE_DEFAULT, 0)
    if max_age <= 0:
        return True
    if last_check is None:
        return False
    if now is None:
        now = time.monotonic()
    try:
        age = now - float(last_check)
    except (TypeError, ValueError):
        return False
    return age <= max_age




class Economy(commands.Cog):
    """Bank, sell, and equip automation with a dry-run default."""

    def __init__(self, bot) -> None:
        global _instance
        self.bot = bot
        self._day = self._utc_day()
        self._today_total = 0
        self._state_cache_primed = False
        self._state_cached_mtime: int | None = None
        self._load_state()
        self._last_run: float | None = None
        self._last_tick: float | None = None
        self._task: asyncio.Task | None = None
        self._run_lock = asyncio.Lock()
        _instance = self

    def cog_unload(self) -> None:
        global _instance
        if _instance is self:
            _instance = None
        task = self._task
        if task is not None and not task.done():
            task.cancel()


    def today_total(self) -> int:
        """Cash sent today in UTC.  The counter resets at 00:00 UTC."""
        self._roll_day()
        return self._today_total

    def last_run(self) -> float | None:
        """Unix timestamp of the last run, or None before the first run."""
        return self._last_run


    @staticmethod
    def _utc_day() -> str:
        """Return the current UTC date as a sortable string."""
        return time.strftime("%Y-%m-%d", time.gmtime())

    def _roll_day(self) -> None:
        """Clear the daily counter when the UTC date changes."""
        day = self._utc_day()
        if day != self._day:
            self._day = day
            self._today_total = 0

    def _load_state(self) -> None:
        """Adopt the saved total for today.

        A saved total for another day is ignored, so a new UTC day starts at
        zero.  A missing or corrupt file leaves the counter at zero.
        A run reads the file only when its modification time changes.
        """
        self._roll_day()
        mtime = state_file_mtime()
        if getattr(self, "_state_cache_primed", False) and mtime == getattr(
            self, "_state_cached_mtime", None
        ):
            return
        saved = load_state()
        self._state_cached_mtime = mtime
        self._state_cache_primed = True
        if saved["day"] == self._day:
            self._today_total = max(self._today_total, saved["total"])

    def _save_state(self) -> None:
        """Write the day and the total to disk.  A failure stays in the log."""
        if save_state(self._day, self._today_total):
            self._state_cached_mtime = state_file_mtime()
            self._state_cache_primed = True

    def _settings(self) -> dict:
        """Read every economy setting once for one run."""
        return {
            "target": str(config.get("economy.bank_target", "") or "").strip(),
            "threshold": config.get(
                "economy.bank_threshold", BANK_THRESHOLD_DEFAULT
            ),
            "reserve": config.get(
                "economy.bank_reserve", BANK_RESERVE_DEFAULT
            ),
            "daily_cap": config.get(
                "economy.bank_daily_cap", BANK_CAP_DEFAULT
            ),
            "balance_max_age": config.get(
                "economy.balance_max_age_secs", BALANCE_MAX_AGE_DEFAULT
            ),
            "sent_today": self._today_total,
            "whitelist": config.get("economy.sell_whitelist", []),
            "duplicate_keep": config.get(
                "economy.duplicate_keep", DUPLICATE_KEEP_DEFAULT
            ),
            "max_sells_per_run": config.get(
                "economy.max_sells_per_run", MAX_SELLS_DEFAULT
            ),
        }


    async def tick(self, channel) -> None:
        """Run one economy pass when due.  Never raises."""
        try:
            if not config.get("economy.enabled", False):
                return

            import main

            if getattr(main, "CAPTCHA_HOLD", False):
                return
            if getattr(main, "RUN_PAUSED", False):
                return

            cooldown = _to_int(
                config.get("economy.cooldown_secs", COOLDOWN_DEFAULT),
                COOLDOWN_DEFAULT,
                60,
                86400,
            )
            now = time.monotonic()
            if self._last_tick is not None and now - self._last_tick < cooldown:
                return
            if self._task is not None and not self._task.done():
                return
            if self._run_lock.locked():
                return
            self._last_tick = now
            self._task = asyncio.create_task(self._run_task(channel))
        except Exception:
            log.exception("[economy] tick failed")

    async def _run_task(self, channel) -> None:
        """Run one automatic pass and keep the failure in the log."""
        try:
            await self.run_once(channel)
        except Exception:
            log.exception("[economy] automatic run failed")


    @staticmethod
    def _busy_summary(dry_run: bool) -> dict:
        """Return the summary for a run refused because another run is active."""
        return {
            "busy": True,
            "dry_run": dry_run,
            "bank": None,
            "sells": [],
            "equip": None,
            "errors": [],
            "reason": RUN_BUSY_REASON,
        }

    async def run_once(
        self,
        channel,
        dry_run: bool | None = None,
        balance: int | None = None,
        items: Any = None,
    ) -> dict:
        """Run bank, then sell, then equip.  Return a JSON-safe summary.

        Only one run executes at a time.  A call that arrives while a run is
        active returns a busy summary and sends nothing.
        """
        if dry_run is None:
            dry_run = bool(config.get("economy.dry_run", True))
        dry_run = bool(dry_run)
        if self._run_lock.locked():
            return self._busy_summary(dry_run)
        async with self._run_lock:
            return await self._run_steps(channel, dry_run, balance, items)

    async def _run_steps(
        self,
        channel,
        dry_run: bool,
        balance: int | None,
        items: Any,
    ) -> dict:
        """Run the three steps.  The caller holds the run lock."""
        self._load_state()
        self._last_run = time.time()

        state = shared_state.get_state_sync()
        balance_from_state = balance is None
        if balance_from_state:
            balance = getattr(state, "cash_balance", None)
        if items is None:
            items = getattr(state, "inventory_summary", {}) or {}

        settings = self._settings()
        summary: dict = {
            "busy": False,
            "dry_run": dry_run,
            "bank": None,
            "sells": [],
            "equip": None,
            "errors": [],
        }

        if config.get("economy.bank_enabled", False):
            stale_reason = ""
            max_age = _to_int(
                settings["balance_max_age"], BALANCE_MAX_AGE_DEFAULT, 0
            )
            if balance_from_state and not balance_is_fresh(
                getattr(state, "last_cash_check", None), max_age
            ):
                stale_reason = f"cash balance is stale (limit {max_age} s)"
            await self._run_bank(
                channel, balance, settings, dry_run, summary, stale_reason
            )
        if config.get("economy.sell_enabled", False):
            await self._run_sells(channel, items, settings, dry_run, summary)
        if config.get("economy.equip_enabled", False):
            await self._run_equip(channel, items, dry_run, summary)
        return summary

    async def _run_bank(
        self,
        channel,
        balance: Any,
        settings: dict,
        dry_run: bool,
        summary: dict,
        stale_reason: str = "",
    ) -> None:
        if stale_reason:
            summary["bank"] = {"send": 0, "reason": stale_reason}
            return
        self._roll_day()
        plan = plan_bank(balance, settings)
        summary["bank"] = plan
        if plan["send"] <= 0:
            return
        command = f"w give {settings['target']} {plan['send']}"
        if await self._send(channel, command, dry_run, summary):
            self._roll_day()
            self._today_total += plan["send"]
            self._save_state()

    async def _run_sells(
        self,
        channel,
        items: Any,
        settings: dict,
        dry_run: bool,
        summary: dict,
    ) -> None:
        for entry in plan_sell(items, settings):
            command = f"w sell {entry['name']} {entry['quantity']}"
            sent = await self._send(channel, command, dry_run, summary)
            summary["sells"].append({
                "name": entry["name"],
                "quantity": entry["quantity"],
                "command": command,
                "sent": sent,
            })

    async def _run_equip(
        self,
        channel,
        items: Any,
        dry_run: bool,
        summary: dict,
    ) -> None:
        name = best_equip(items)
        summary["equip"] = name
        if not name:
            return
        command = f"w equip {name}"
        summary["equip_sent"] = await self._send(
            channel, command, dry_run, summary
        )

    async def _send(
        self,
        channel,
        command: str,
        dry_run: bool,
        summary: dict,
    ) -> bool:
        """Send one command.  Return True only after a real send."""
        if dry_run:
            log.info("[economy] would send: %s", command)
            await shared_state.add_event(
                shared_state.EventKind.SYSTEM,
                f"[economy] would send: {command}",
                shared_state.EventPriority.INFO,
                {"command": command, "dry_run": True},
            )
            return False

        try:
            import main

            await main.send(channel, command)
        except Exception as exc:
            log.exception("[economy] send failed: %s", command)
            summary["errors"].append(f"{command}: {exc}")
            await shared_state.add_event(
                shared_state.EventKind.SYSTEM,
                f"[economy] send failed: {command}",
                shared_state.EventPriority.ERROR,
                {"command": command},
            )
            return False

        log.info("[economy] sent: %s", command)
        await shared_state.add_event(
            shared_state.EventKind.SYSTEM,
            f"[economy] sent: {command}",
            shared_state.EventPriority.OK,
            {"command": command},
        )
        return True
