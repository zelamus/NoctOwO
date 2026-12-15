"""cogs/autoenhance.py — upgrade HuntBot traits with animal essence.

The owner seeds the HuntBot panel from the Auto-enhance page.  The cog keeps
the parsed panel in memory, decides one upgrade, and sends it on a cooldown.
Dry run is the default.  Nothing is sent below the essence reserve.

The runtime half stays pure: ``parse_huntbot`` and ``decide`` take plain
values and return plain values.  Only ``tick`` and ``run_once`` touch the
bot, and they import ``main`` inside the function.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import re
import time
from pathlib import Path

from discord.ext import commands

from core import config, shared_state

log = logging.getLogger(__name__)

STATE_FILE = "autoenhance_state.json"
AUTOENHANCE_STATE_FILE = STATE_FILE
_DEFAULT_STATE_FILE = STATE_FILE

SECTION = "Auto-enhance"

TRAITS = ("efficiency", "duration", "cost", "gain", "exp", "radar")
DEFAULT_PRIORITY = ["gain", "duration", "efficiency", "cost", "exp", "radar"]
DEFAULT_RESERVE_ESSENCE = 500
DEFAULT_MAX_PER_RUN = 100
DEFAULT_MAX_TRAIT_LEVEL = 20
DEFAULT_COOLDOWN_SECS = 480
MIN_COOLDOWN_SECS = 300
MAX_COOLDOWN_SECS = 3600
MIN_MAX_PER_RUN = 1
MAX_MAX_PER_RUN = 1000
MIN_TRAIT_LEVEL = 1
MAX_TRAIT_LEVEL = 100

FIELDS = [
    dict(path="autoenhance.enabled", type="bool", default=False,
         label="Auto-enhance", section=SECTION,
         help="Upgrade HuntBot traits with animal essence."),
    dict(path="autoenhance.dry_run", type="bool", default=True,
         label="Dry run", section=SECTION,
         help="Log the upgrade command and send nothing."),
    dict(path="autoenhance.reserve_essence", type="int", default=500, min=0,
         label="Essence reserve", section=SECTION,
         help="Never spend essence below this amount."),
    dict(path="autoenhance.max_per_run", type="int", default=100,
         min=1, max=1000, label="Maximum essence per run", section=SECTION,
         help="Spend at most this much essence in one run."),
    dict(path="autoenhance.max_trait_level", type="int", default=20,
         min=1, max=100, label="Maximum trait level", section=SECTION,
         help="Skip a trait at or above this level."),
    dict(path="autoenhance.cooldown_secs", type="int", default=480,
         min=300, max=3600, label="Cooldown (s)", section=SECTION,
         help="Wait this long between automatic runs."),
    dict(path="autoenhance.priority", type="str_list", default=DEFAULT_PRIORITY,
         label="Trait priority", section=SECTION,
         help="Comma-separated trait order. Example: gain, duration. "
              "The first usable trait wins."),
]

config.register_fields(FIELDS)

_SUPERSCRIPT_MAP = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789")
_EMOJI_RE = re.compile(r"<a?:\w+:\d+>")
_MARKUP_RE = re.compile(r"[*_`|]+")
_NUMBER = r"(\d[\d,]*)"

_LEVEL_PATTERNS = (
    re.compile(
        rf"hunt\s*bot[^\n]{{0,40}}?\blevel\b\s*[:=#-]?\s*{_NUMBER}",
        re.IGNORECASE,
    ),
    re.compile(
        rf"(?:^|\n)\s*(?:hunt\s*bot\s+)?\blevel\b\s*[:=#-]?\s*{_NUMBER}",
        re.IGNORECASE,
    ),
    re.compile(rf"\blevel\b\s*[:=#-]?\s*{_NUMBER}", re.IGNORECASE),
)

_ESSENCE_PATTERNS = (
    re.compile(
        rf"animal\s+essence\s*[:=\-\u2013\u2014]?\s*{_NUMBER}",
        re.IGNORECASE,
    ),
    re.compile(
        rf"\bessence\s*[:=\-\u2013\u2014]?\s*{_NUMBER}",
        re.IGNORECASE,
    ),
)

_TRAIT_PATTERNS = {
    name: re.compile(
        rf"(?:^|\n)\s*[^\w\n]{{0,40}}?{name}\b"
        rf"\s*(?:level|lv\.?)?\s*[:=\-\u2013\u2014]?\s*{_NUMBER}",
        re.IGNORECASE,
    )
    for name in TRAITS
}




def _to_int(value, default=None):
    """Return ``value`` as an int, or ``default`` when it is not a number."""
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else default
    if isinstance(value, str):
        text = value.strip().replace(",", "").replace(" ", "")
        if not text:
            return default
        try:
            return int(text)
        except ValueError:
            return default
    return default


def _clamp(value, low, high):
    return max(low, min(high, value))


def _clean_text(text):
    """Normalize markup, emoji tokens and superscript digits."""
    raw = str(text or "")
    raw = raw.translate(_SUPERSCRIPT_MAP)
    raw = raw.replace("\u200b", " ")
    raw = _EMOJI_RE.sub(" ", raw)
    return _MARKUP_RE.sub(" ", raw)


def _first_int(patterns, text):
    for pattern in patterns:
        match = pattern.search(text)
        if match:
            value = _to_int(match.group(1))
            if value is not None:
                return value
    return None


def parse_huntbot(text) -> dict | None:
    """Parse a HuntBot panel into ``level``, ``essence`` and ``traits``.

    Returns None when the text holds no HuntBot data.  Bold markdown, emoji
    tokens, commas and superscript digits are tolerated.
    """
    if not isinstance(text, str) or not text.strip():
        return None
    clean = _clean_text(text)
    traits: dict[str, int] = {}
    for name, pattern in _TRAIT_PATTERNS.items():
        match = pattern.search(clean)
        if not match:
            continue
        value = _to_int(match.group(1))
        if value is not None:
            traits[name] = value
    level = _first_int(_LEVEL_PATTERNS, clean)
    essence = _first_int(_ESSENCE_PATTERNS, clean)
    if not traits and essence is None:
        return None
    return {"level": level, "essence": essence, "traits": traits}


def normalize_priority(value) -> list[str]:
    """Return the usable trait names in the configured order."""
    if isinstance(value, str):
        items = value.replace("[", " ").replace("]", " ").split(",")
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        items = []
    order: list[str] = []
    for item in items:
        name = str(item).strip().strip("\"'").lower()
        if name in TRAITS and name not in order:
            order.append(name)
    return order or list(DEFAULT_PRIORITY)


def decide(state, settings) -> dict:
    """Choose one upgrade.  Pure policy, no I/O.

    ``settings`` is a plain dict with ``priority``, ``reserve_essence``,
    ``max_per_run`` and ``max_trait_level``.  Missing keys use the defaults.
    Returns ``{"trait": str|None, "amount": int, "reason": str}``.
    """
    data = state if isinstance(state, dict) else {}
    values = settings if isinstance(settings, dict) else {}

    priority = normalize_priority(values.get("priority", DEFAULT_PRIORITY))
    reserve = max(
        0,
        _to_int(values.get("reserve_essence"), DEFAULT_RESERVE_ESSENCE),
    )
    max_per_run = _clamp(
        _to_int(values.get("max_per_run"), DEFAULT_MAX_PER_RUN),
        MIN_MAX_PER_RUN,
        MAX_MAX_PER_RUN,
    )
    max_level = _clamp(
        _to_int(values.get("max_trait_level"), DEFAULT_MAX_TRAIT_LEVEL),
        MIN_TRAIT_LEVEL,
        MAX_TRAIT_LEVEL,
    )

    traits = data.get("traits")
    if not isinstance(traits, dict) or not traits:
        return _plan(None, 0, "no trait data in the HuntBot state")

    essence = _to_int(data.get("essence"), 0)
    if essence <= reserve:
        return _plan(
            None, 0,
            f"essence {essence} is at or below the reserve {reserve}",
        )
    headroom = min(max_per_run, essence - reserve)
    if headroom <= 0:
        return _plan(None, 0, "no essence above the reserve")

    maxed: list[str] = []
    for name in priority:
        level = _to_int(traits.get(name), 0)
        if level >= max_level:
            maxed.append(name)
            continue
        amount = min(headroom, max_level - level)
        if amount <= 0:
            continue
        return _plan(
            name, amount,
            f"{name} is level {level} of {max_level}, upgrade by {amount}",
        )

    if len(maxed) == len(priority):
        reason = "every trait in the priority list is at the maximum level"
    elif maxed:
        reason = f"no usable trait, {', '.join(maxed)} at the maximum level"
    else:
        reason = "the priority list has no usable trait"
    return _plan(None, 0, reason)


def _plan(trait, amount, reason):
    return {"trait": trait, "amount": int(amount), "reason": reason}



_instance: AutoEnhance | None = None


def get_instance() -> AutoEnhance | None:
    """Return the loaded cog, or None before the cog is added to the bot."""
    return _instance


class AutoEnhance(commands.Cog):
    """Upgrade HuntBot traits with animal essence."""

    def __init__(self, bot) -> None:
        global _instance
        self.bot = bot
        self._state_file = None
        self._state: dict | None = self._load_state()
        self._last_plan: dict | None = None
        self._last_run = 0.0
        self._task: asyncio.Task | None = None
        self._run_lock = asyncio.Lock()
        _instance = self

    def _state_path(self) -> Path:
        """Return the runtime state path.  Tests may patch either alias."""
        override = getattr(self, "_state_file", None)
        if override:
            return Path(override)
        if AUTOENHANCE_STATE_FILE != _DEFAULT_STATE_FILE:
            return Path(AUTOENHANCE_STATE_FILE)
        return Path(STATE_FILE)

    def _load_state(self) -> dict | None:
        """Load the persisted panel, or None when no usable file exists."""
        try:
            data = json.loads(self._state_path().read_text(encoding="utf-8"))
        except Exception:
            return None
        if not isinstance(data, dict) or not isinstance(data.get("traits"), dict):
            return None
        return data

    def _save_state(self) -> None:
        """Save the current panel.  A failure does not stop the cog."""
        if not isinstance(self._state, dict):
            return
        try:
            path = self._state_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = path.with_name(path.name + ".tmp")
            tmp_path.write_text(
                json.dumps(self._state), encoding="utf-8"
            )
            tmp_path.replace(path)
        except Exception:
            log.exception("[autoenhance] could not save the HuntBot state")

    def cog_unload(self) -> None:
        global _instance
        if _instance is self:
            _instance = None
        task = self._task
        if task is not None and not task.done():
            task.cancel()


    def _now(self) -> float:
        """Clock for the cooldown.  Tests patch it."""
        return time.monotonic()

    def cooldown_secs(self) -> int:
        """Return the clamped cooldown in seconds."""
        value = _to_int(
            config.get("autoenhance.cooldown_secs", DEFAULT_COOLDOWN_SECS),
            DEFAULT_COOLDOWN_SECS,
        )
        return _clamp(value, MIN_COOLDOWN_SECS, MAX_COOLDOWN_SECS)

    def cooldown_remaining(self) -> int:
        """Return the seconds left before the next automatic run."""
        elapsed = self._now() - self._last_run
        return max(0, round(self.cooldown_secs() - elapsed))

    def _settings(self) -> dict:
        return {
            "priority": config.get(
                "autoenhance.priority", DEFAULT_PRIORITY
            ),
            "reserve_essence": config.get(
                "autoenhance.reserve_essence", DEFAULT_RESERVE_ESSENCE
            ),
            "max_per_run": config.get(
                "autoenhance.max_per_run", DEFAULT_MAX_PER_RUN
            ),
            "max_trait_level": config.get(
                "autoenhance.max_trait_level", DEFAULT_MAX_TRAIT_LEVEL
            ),
        }


    def state(self) -> dict:
        """Return a copy of the last parsed HuntBot panel."""
        return copy.deepcopy(self._state) if self._state else {}

    def last_plan(self) -> dict:
        """Return a copy of the last plan, or an empty dict."""
        return copy.deepcopy(self._last_plan) if self._last_plan else {}


    async def observe(self, text) -> dict | None:
        """Store a pasted HuntBot panel and publish it to shared state."""
        parsed = parse_huntbot(text)
        if parsed is None:
            return None
        self._state = parsed
        self._save_state()
        try:
            await shared_state.update(
                huntbot_essence=parsed.get("essence"),
                huntbot_level=parsed.get("level"),
                huntbot_traits=dict(parsed.get("traits") or {}),
            )
        except Exception:
            log.exception("[autoenhance] could not publish the HuntBot state")
        return copy.deepcopy(parsed)

    async def run_once(self, channel, dry_run=None) -> dict:
        """Build one plan, then log or send it.  Returns the plan.

        Busy convention: raise RuntimeError with "busy" in the message.
        """
        if self._run_lock.locked():
            raise RuntimeError(
                "autoenhance busy: a run is already in progress"
            )
        async with self._run_lock:
            return await self._run_once(channel, dry_run=dry_run)

    async def _run_once(self, channel, dry_run=None) -> dict:
        """Run one plan under the run lock."""
        if dry_run is None:
            dry_run = bool(config.get("autoenhance.dry_run", True))
        if not config.get("autoenhance.enabled", False):
            result = {
                "trait": None,
                "amount": 0,
                "reason": "autoenhance is disabled",
                "dry_run": bool(dry_run),
                "sent": False,
                "command": None,
            }
            log.info("[autoenhance] disabled: %s", result["reason"])
            return self._record(result)

        plan = decide(self._state, self._settings())
        result = dict(plan)
        result["dry_run"] = bool(dry_run)
        result["sent"] = False
        result["command"] = None
        self._last_run = self._now()

        if plan["amount"] <= 0 or not plan["trait"]:
            log.info("[autoenhance] no upgrade: %s", plan["reason"])
            return self._record(result)

        command = f"w upgrade {plan['trait']} {plan['amount']}"
        result["command"] = command

        if dry_run:
            log.info("[autoenhance] would send: %s", command)
            await shared_state.add_event(
                shared_state.EventKind.SYSTEM,
                f"[autoenhance] would send: {command}",
                shared_state.EventPriority.INFO,
                {
                    "command": command,
                    "trait": plan["trait"],
                    "amount": plan["amount"],
                    "dry_run": True,
                },
            )
            return self._record(result)

        import main

        try:
            sent_result = await main.send(channel, command)
        except Exception:
            log.exception("[autoenhance] send failed: %s", command)
            await shared_state.add_event(
                shared_state.EventKind.SYSTEM,
                f"[autoenhance] send failed: {command}",
                shared_state.EventPriority.ERROR,
                {"command": command},
            )
            return self._record(result)

        if sent_result is False:
            log.info("[autoenhance] send failed: %s", command)
            await shared_state.add_event(
                shared_state.EventKind.SYSTEM,
                f"[autoenhance] send failed: {command}",
                shared_state.EventPriority.ERROR,
                {"command": command},
            )
            return self._record(result)

        result["sent"] = True
        self._apply_upgrade(plan["trait"], plan["amount"])
        log.info("[autoenhance] sent: %s", command)
        await shared_state.add_event(
            shared_state.EventKind.SYSTEM,
            f"[autoenhance] sent: {command}",
            shared_state.EventPriority.OK,
            {
                "command": command,
                "trait": plan["trait"],
                "amount": plan["amount"],
            },
        )
        return self._record(result)

    def _apply_upgrade(self, trait: str, amount: int) -> None:
        """Apply a sent upgrade to the stored panel copy.

        The next ``decide`` call then sees the essence it spent and the trait
        level it raised.  A fresh panel paste replaces this copy.
        """
        state = self._state
        if not isinstance(state, dict):
            return
        traits = state.get("traits")
        if not isinstance(traits, dict):
            return
        traits[trait] = _to_int(traits.get(trait), 0) + amount
        state["essence"] = max(0, _to_int(state.get("essence"), 0) - amount)
        self._save_state()

    def _record(self, result: dict) -> dict:
        """Store a copy of the result for the page, then return it."""
        self._last_plan = copy.deepcopy(result)
        return result


    async def tick(self, channel) -> None:
        """Start one automatic run when it is due.  Fast and never raises."""
        try:
            if not config.get("autoenhance.enabled", False):
                return

            import main

            if getattr(main, "CAPTCHA_HOLD", False):
                return
            if getattr(main, "RUN_PAUSED", False):
                return
            if not self._state:
                return
            if self._now() - self._last_run < self.cooldown_secs():
                return
            if self._task is not None and not self._task.done():
                return
            self._task = asyncio.create_task(self._run_task(channel))
        except Exception:
            log.exception("[autoenhance] tick failed")

    async def _run_task(self, channel) -> None:
        """Run one automatic attempt and keep the failure in the log."""
        try:
            await self.run_once(channel)
        except Exception:
            log.exception("[autoenhance] automatic run failed")
