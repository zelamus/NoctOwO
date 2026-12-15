"""Stall detection for the NoctOwo main loop.

The watchdog reads the last command time from ``shared_state``.  It restarts the
process through ``bot.close()`` when the main loop stops sending commands.  The
container runtime then starts the process again.

The watchdog refuses a restart while a captcha waits, while a pause is active,
and during the startup grace period.  A restart loop is worse than a stall.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import time
from collections.abc import Mapping
from typing import Any

from core import config, shared_state

log = logging.getLogger(__name__)

DEFAULT_STALL_MINUTES = 15
DEFAULT_CHECK_SECS = 75
DEFAULT_MAX_RESTARTS_PER_HOUR = 3
DEFAULT_GRACE_SECS = 180

RESTART_WINDOW_SECS = 3600.0
HISTORY_MAX = 20

FIELDS = [
    dict(
        path="watchdog.enabled",
        type="bool",
        default=True,
        label="Watchdog",
        section="Watchdog",
        help="Restart the bot when the main loop stops sending commands.",
    ),
    dict(
        path="watchdog.stall_minutes",
        type="int",
        default=DEFAULT_STALL_MINUTES,
        label="Stall threshold (minutes)",
        section="Watchdog",
        help="Restart after this many minutes without a command.",
        min=2,
    ),
    dict(
        path="watchdog.check_secs",
        type="int",
        default=DEFAULT_CHECK_SECS,
        label="Check interval (s)",
        section="Watchdog",
        help="How often the watchdog checks the loop.",
        min=15,
    ),
    dict(
        path="watchdog.max_restarts_per_hour",
        type="int",
        default=DEFAULT_MAX_RESTARTS_PER_HOUR,
        label="Max restarts per hour",
        section="Watchdog",
        help="Stop restarting after this many attempts in one hour.",
        min=1,
    ),
    dict(
        path="watchdog.grace_secs",
        type="int",
        default=DEFAULT_GRACE_SECS,
        label="Startup grace (s)",
        section="Watchdog",
        help="Never restart during the first N seconds after start.",
        min=0,
    ),
]

config.register_fields(FIELDS)




def _as_float(value: Any) -> float | None:
    """Return ``value`` as a float, or None when it is not a number."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_int(value: Any, default: int = 0) -> int:
    """Return ``value`` as an int, or ``default`` when it is not a number."""
    if value is None or isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _cfg_number(cfg: Any, key: str, default: float) -> float:
    """Read a number from a mapping or an object. Use ``default`` on a miss."""
    raw = cfg.get(key, default) if isinstance(cfg, Mapping) else getattr(cfg, key, default)
    value = _as_float(raw)
    return default if value is None else value


def _cfg_int(path: str, default: int, minimum: int = 0) -> int:
    """Read an integer setting from config and clamp it to ``minimum``."""
    value = _as_int(config.get(path, default), default)
    return max(minimum, value)


def _cfg_bool(path: str, default: bool) -> bool:
    """Read a boolean setting from config."""
    value = config.get(path, default)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)




def decide(
    now: float,
    last_command_at: float | None,
    started_at: float | None,
    captcha_active: bool,
    paused: bool,
    schedule_paused: bool,
    consecutive_failures: int,
    restarts_this_hour: int,
    cfg: Any,
) -> tuple[str, str]:
    """Return ``(action, reason)`` for one watchdog check.

    ``action`` is ``"ok"``, ``"wait"``, or ``"restart"``.  This function is pure
    and reads no clock, so tests can drive every branch.

    Rules, in order:

    - No command yet, or inside the grace period: wait ``starting``.
    - A captcha waits: wait ``captcha``.
    - A pause waits: wait ``paused``.
    - A stall below the threshold: ok ``fresh``.
    - The restart budget is spent: wait ``restart-limit``.
    - The second failed check in a row: restart ``stalled``.
    - The first failed check: wait ``stall-1``.
    """
    stall_minutes = _cfg_number(cfg, "stall_minutes", DEFAULT_STALL_MINUTES)
    grace_secs = _cfg_number(cfg, "grace_secs", DEFAULT_GRACE_SECS)
    max_restarts = _cfg_number(
        cfg, "max_restarts_per_hour", DEFAULT_MAX_RESTARTS_PER_HOUR
    )
    failures = _as_int(consecutive_failures, 0)
    restarts = _as_int(restarts_this_hour, 0)

    moment = _as_float(now)
    last = _as_float(last_command_at)
    start = _as_float(started_at)

    if moment is None or last is None:
        return ("wait", "starting")
    if start is None or moment - start < grace_secs:
        return ("wait", "starting")
    if captcha_active:
        return ("wait", "captcha")
    if paused or schedule_paused:
        return ("wait", "paused")

    stall = max(0.0, moment - last)
    threshold = max(0.0, stall_minutes) * 60.0
    if stall < threshold:
        return ("ok", "fresh")
    if restarts >= max_restarts:
        return ("wait", "restart-limit")
    if failures + 1 >= 2:
        return ("restart", "stalled")
    return ("wait", "stall-1")




def _read_main_flags() -> tuple[bool, bool]:
    """Return ``(RUN_PAUSED, CAPTCHA_HOLD)`` from main, or false flags.

    ``main`` imports the cogs, so import it inside the call.  A missing or
    broken main module must not stop the watchdog.
    """
    try:
        import main
    except ImportError:
        return (False, False)
    except Exception:
        log.debug("Watchdog: main import failed", exc_info=True)
        return (False, False)
    return (
        bool(getattr(main, "RUN_PAUSED", False)),
        bool(getattr(main, "CAPTCHA_HOLD", False)),
    )




class Watchdog:
    """Detect a stalled main loop and close the bot for a clean restart."""

    def __init__(self, bot: Any, state: Any = None) -> None:
        self.bot = bot
        self.state = state if state is not None else shared_state
        self._task: asyncio.Task | None = None
        self._started_at = time.time()
        self._consecutive_failures = 0
        self._restarts_total = 0
        self._restart_times: list[float] = []
        self._history: list[dict[str, Any]] = []
        self._last_check_at = 0.0
        self._last_reason = ""


    async def start(self) -> None:
        """Start the background task. A second call does nothing."""
        if self._task is not None and not self._task.done():
            return
        self._started_at = time.time()
        self._task = asyncio.create_task(self._run(), name="watchdog")

    async def stop(self) -> None:
        """Cancel the background task and wait for it to end."""
        task = self._task
        self._task = None
        if task is None:
            return
        if task.done():
            with contextlib.suppress(asyncio.CancelledError, Exception):
                task.exception()
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception:
            log.exception("Watchdog: task ended with an error")

    async def _run(self) -> None:
        """Check the loop at the configured interval. Never raise out."""
        while True:
            try:
                await self.check_once()
                delay = self._read_cfg()["check_secs"]
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Watchdog: check failed")
                delay = DEFAULT_CHECK_SECS
            await asyncio.sleep(delay)


    async def check_once(self, now: float | None = None) -> str:
        """Run one decision, publish state, and restart when the rules allow."""
        moment = _as_float(now)
        if moment is None:
            moment = time.time()
        cfg = self._read_cfg()

        if not cfg["enabled"]:
            await self._publish("disabled", moment, 0, "disabled")
            return "wait"

        status = self._status()
        last_command_at = getattr(status, "last_command_at", None)
        captcha_detected = bool(getattr(status, "captcha_detected", False))
        loop_paused = bool(getattr(status, "loop_paused", False))
        schedule_active = bool(getattr(status, "schedule_active", True))

        run_paused, captcha_hold = _read_main_flags()
        captcha_active = captcha_detected or captcha_hold
        paused = loop_paused or run_paused
        schedule_paused = not schedule_active

        self._prune_restarts(moment)
        restarts_this_hour = len(self._restart_times)

        action, reason = decide(
            moment,
            last_command_at,
            self._started_at,
            captcha_active,
            paused,
            schedule_paused,
            self._consecutive_failures,
            restarts_this_hour,
            cfg,
        )

        last = _as_float(last_command_at)
        stall_secs = 0 if last is None else int(max(0.0, moment - last))
        self._last_check_at = moment
        self._last_reason = reason

        if action == "ok":
            self._consecutive_failures = 0
            await self._publish("ok", moment, stall_secs, reason)
            return action

        if action == "wait":
            if reason in ("stall-1", "restart-limit"):
                self._consecutive_failures += 1
            await self._publish("waiting", moment, stall_secs, reason)
            return action

        failures = self._consecutive_failures + 1
        self._record_restart(moment, reason)
        self._consecutive_failures = 0
        await self._publish("restarting", moment, stall_secs, reason)
        log.warning(
            "Watchdog restart — %s (last command %d s ago, %d failed checks, "
            "%d restarts in the last hour)",
            reason,
            stall_secs,
            failures,
            restarts_this_hour + 1,
        )
        await self._emit_event(reason)
        await self._close_bot()
        return action

    def history(self) -> list[dict[str, Any]]:
        """Return the last 20 restart attempts, oldest first."""
        return [dict(entry) for entry in self._history]


    def _read_cfg(self) -> dict[str, Any]:
        """Read every watchdog setting at call time."""
        return {
            "enabled": _cfg_bool("watchdog.enabled", True),
            "stall_minutes": _cfg_int(
                "watchdog.stall_minutes", DEFAULT_STALL_MINUTES, 2
            ),
            "check_secs": _cfg_int("watchdog.check_secs", DEFAULT_CHECK_SECS, 15),
            "max_restarts_per_hour": _cfg_int(
                "watchdog.max_restarts_per_hour", DEFAULT_MAX_RESTARTS_PER_HOUR, 1
            ),
            "grace_secs": _cfg_int("watchdog.grace_secs", DEFAULT_GRACE_SECS, 0),
        }

    def _status(self) -> Any:
        """Return the live state object, or the state module when it has none."""
        getter = getattr(self.state, "get_state_sync", None)
        if callable(getter):
            try:
                return getter()
            except Exception:
                log.debug("Watchdog: get_state_sync failed", exc_info=True)
                return None
        return self.state

    def _prune_restarts(self, now: float) -> None:
        """Drop restart times that are older than one hour."""
        self._restart_times = [
            ts for ts in self._restart_times if now - ts < RESTART_WINDOW_SECS
        ]

    def _record_restart(self, now: float, reason: str) -> None:
        """Count one restart and keep the last 20 attempts."""
        self._restarts_total += 1
        self._restart_times.append(now)
        self._history.append({"ts": now, "reason": reason})
        if len(self._history) > HISTORY_MAX:
            del self._history[:-HISTORY_MAX]

    async def _publish(
        self, state: str, now: float, stall_secs: int, reason: str
    ) -> None:
        """Publish watchdog state. Skip a key the state object does not have."""
        payload = {
            "watchdog_state": state,
            "watchdog_last_check": now,
            "watchdog_stall_secs": int(stall_secs),
            "watchdog_restarts": self._restarts_total,
            "watchdog_reason": reason,
        }
        status = self._status()
        if status is not None:
            payload = {
                key: value
                for key, value in payload.items()
                if hasattr(status, key)
            }
        if not payload:
            return
        updater = getattr(self.state, "update", None)
        if not callable(updater):
            return
        try:
            result = updater(**payload)
            if inspect.isawaitable(result):
                await result
        except Exception:
            log.warning("Watchdog: state update failed", exc_info=True)

    async def _emit_event(self, reason: str) -> None:
        """Emit the restart event to the dashboard timeline."""
        adder = getattr(self.state, "add_event", None)
        if not callable(adder):
            return
        kind = getattr(getattr(self.state, "EventKind", None), "SYSTEM", "system")
        priority = getattr(
            getattr(self.state, "EventPriority", None), "ERROR", "error"
        )
        try:
            result = adder(kind, f"♻️ Watchdog restart — {reason}", priority)
            if inspect.isawaitable(result):
                await result
        except Exception:
            log.warning("Watchdog: event emit failed", exc_info=True)

    async def _close_bot(self) -> None:
        """Close the bot. A failure here must not raise out of the watchdog."""
        close = getattr(self.bot, "close", None)
        if not callable(close):
            return
        try:
            result = close()
            if inspect.isawaitable(result):
                await result
        except Exception:
            log.exception("Watchdog: bot.close() failed")
