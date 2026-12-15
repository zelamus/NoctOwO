"""Human-like pacing helpers for NoctOwo.

Each helper reads the config at call time. Callers hold no settings of their own.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from datetime import UTC, datetime
from typing import Any

from core import config

log = logging.getLogger(__name__)

TYPING_SPEEDS = {"fast": 45, "medium": 25, "slow": 12}

try:
    from zoneinfo import ZoneInfo
except ImportError:
    ZoneInfo = None

try:
    import pytz
except ImportError:
    pytz = None


def _cfg_bool(path: str, default: bool) -> bool:
    """Read a boolean setting with a safe default."""
    value = config.get(path, default)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def _cfg_float(path: str, default: float) -> float:
    """Read a numeric setting with a safe default."""
    value = config.get(path, default)
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _cfg_pair(path: str, default: list[float]) -> tuple[float, float]:
    """Read a pair setting and order its two values."""
    value = config.get(path, default)
    if not isinstance(value, (list, tuple)) or len(value) < 2:
        value = default
    try:
        low = float(value[0])
        high = float(value[1])
    except (TypeError, ValueError):
        low = float(default[0])
        high = float(default[1])
    return (min(low, high), max(low, high))


_warned_tz: set[str] = set()


def _timezone(name: Any):
    """Resolve a timezone name. Use UTC when the name is unknown."""
    if not name or str(name).upper() == "UTC":
        return UTC
    if ZoneInfo is not None:
        try:
            return ZoneInfo(str(name))
        except (KeyError, ValueError, OSError):
            pass
    if pytz is not None:
        try:
            return pytz.timezone(str(name))
        except (KeyError, ValueError, OSError):
            pass
    key = str(name)
    if key not in _warned_tz:
        _warned_tz.add(key)
        log.warning("Unknown timezone %s. Use UTC.", name)
    return UTC


def in_schedule(now: datetime | None = None, tz_name: str | None = None) -> bool:
    """Return True when the bot may run at ``now``.

    The result is True when the schedule is disabled. An end hour below the
    start hour means the window crosses midnight. Equal hours mean all day.
    """
    if not _cfg_bool("humanizer.schedule_enabled", False):
        return True

    start = int(_cfg_float("humanizer.schedule_start_hour", 8))
    end = int(_cfg_float("humanizer.schedule_end_hour", 23))
    name = tz_name if tz_name is not None else config.timezone()
    tz = _timezone(name) if name else datetime.now().astimezone().tzinfo

    if now is None:
        current = datetime.now(tz)
    elif now.tzinfo is None:
        localize = getattr(tz, "localize", None)
        current = localize(now) if localize else now.replace(tzinfo=tz)
    else:
        current = now.astimezone(tz)

    hour = current.hour
    if start == end:
        return True
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end


def jitter(base_seconds: float, percent: float) -> float:
    """Return ``base_seconds`` with a random change of +/- ``percent``."""
    base = max(0.0, float(base_seconds))
    spread = abs(float(percent)) / 100.0
    delta = base * spread
    return random.uniform(max(0.0, base - delta), base + delta)


class Humanizer:
    """Track pause gates, breaks, run cycles and typing delays."""

    def __init__(self) -> None:
        self._pause_until = 0.0
        self._active_started = 0.0
        self._run_started_at = 0.0
        self._in_break = False
        self.reset_active_clock()

    @property
    def is_paused(self) -> bool:
        """Return True while a pause gate is closed."""
        return self._pause_until > time.monotonic()

    def phase(self) -> str:
        """Return the current phase name.

        Values are not_started, work, break, paused, or schedule.
        """
        if getattr(self, "_in_break", False) and self.is_paused:
            return "break"
        if self.is_paused:
            return "paused"
        if _cfg_bool("humanizer.schedule_enabled", False) and not in_schedule():
            return "schedule"
        if not self._run_started_at:
            return "not_started"
        return "work"

    def state(self) -> dict:
        """Return the phase and the pause flag for the state output."""
        return {"phase": self.phase(), "paused": self.is_paused}

    def reset_active_clock(self) -> None:
        """Restart the break timer and the run/pause timer."""
        now = time.monotonic()
        self._active_started = now
        self._run_started_at = now

    def _start_run_cycle(self, now: float) -> None:
        """Open the gate when the active run window has elapsed."""
        if self._pause_until > now:
            return
        run_minutes = _cfg_float("humanizer.run_minutes", 0.0)
        pause_minutes = _cfg_float("humanizer.pause_minutes", 0.0)
        if run_minutes <= 0 or pause_minutes <= 0:
            return
        if now - self._run_started_at < run_minutes * 60.0:
            return
        percent = _cfg_float("humanizer.pause_jitter_percent", 20.0)
        seconds = jitter(pause_minutes * 60.0, percent)
        self._pause_until = now + seconds
        self._in_break = False
        log.info("Humanizer scheduled pause: %.1f s", seconds)

    async def wait_if_paused(self) -> None:
        """Wait while the pause gate is closed. Yield each second."""
        self._start_run_cycle(time.monotonic())
        while self._pause_until > time.monotonic():
            remaining = self._pause_until - time.monotonic()
            await asyncio.sleep(min(1.0, remaining))
        if self._pause_until:
            self._pause_until = 0.0
            self._in_break = False
            self.reset_active_clock()
            log.info("Humanizer pause ended")

    async def maybe_break(self) -> float:
        """Open the gate after a long active period. Return the break length."""
        if not _cfg_bool("humanizer.break_enabled", False):
            return 0.0
        after = _cfg_float("humanizer.break_after_minutes", 45.0) * 60.0
        now = time.monotonic()
        if now - self._active_started < after:
            return 0.0
        low, high = _cfg_pair("humanizer.break_minutes", [5.0, 15.0])
        percent = _cfg_float("humanizer.pause_jitter_percent", 20.0)
        seconds = jitter(random.uniform(low, high) * 60.0, percent)
        self._pause_until = now + seconds
        self._in_break = True
        log.info("Humanizer break: %.1f s", seconds)
        return seconds

    def should_type(self) -> bool:
        """Return True when this message should use the typing effect."""
        if not _cfg_bool("humanizer.typing_enabled", False):
            return False
        chance = min(1.0, max(0.0, _cfg_float("humanizer.typing_probability", 0.3)))
        return random.random() < chance

    async def type_and_send(self, channel, content: str) -> None:
        """Send ``content`` once. Simulate typing when the gate allows it."""
        if not _cfg_bool("humanizer.typing_enabled", False) or not self.should_type():
            await channel.send(content)
            return

        speed = config.get("humanizer.typing_speed", "medium")
        cps = TYPING_SPEEDS.get(speed, TYPING_SPEEDS["medium"])
        per_char = 1.0 / float(cps)
        budget = 8.0
        if content:
            per_char = min(per_char, budget / len(content))
        async with channel.typing():
            for _char in content:
                await asyncio.sleep(per_char)
        await channel.send(content)
