"""cogs/accounts.py - supervisor for one main.py process per account.

``main.py`` does not load this cog.  The Accounts page attaches it on the first
start or stop request.  Each profile in ``accounts.json`` becomes one child
process with its own ``TOKEN``, ``CHANNEL_ID``, ``DASHBOARD_PORT`` and
``PROXY_URL``.

The supervisor never logs or returns a token.  A subprocess failure is reported
by exception class and message only, trimmed to 200 characters.
"""

from __future__ import annotations

import asyncio
import atexit
import logging
import subprocess
import time
from datetime import datetime
from pathlib import Path

from discord.ext import commands

from cogs import schedule
from core import account, config, shared_state

log = logging.getLogger(__name__)

config.register_fields(schedule.FIELDS)

COG_NAME = "Accounts"
STOP_TIMEOUT_SECS = 10.0
STOP_KILL_WAIT_SECS = 2.0
MAX_PENDING_EXITS = 100
SCHEDULE_RETRY_NOTICE_SECS = 3600.0


def repo_root() -> Path:
    """Return the directory that holds ``main.py``."""
    return Path(__file__).resolve().parent.parent


def _cfg_bool(path: str, default: bool) -> bool:
    """Read one boolean setting."""
    value = config.get(path, default)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def _cfg_int(path: str, default: int, minimum: int, maximum: int) -> int:
    """Read one integer setting and clamp it to the given range."""
    try:
        value = int(config.get(path, default))
    except (TypeError, ValueError):
        value = default
    return max(minimum, min(maximum, value))



class Accounts(commands.Cog):
    """Start, stop and report one ``main.py`` child process per profile."""

    def __init__(self, bot) -> None:
        self.bot = bot
        self._procs: dict[str, subprocess.Popen] = {}
        self._exit_codes: dict[str, int] = {}
        self._pending_exits: list[tuple[str, int]] = []
        self._atexit_ready = False
        self._schedule_task: asyncio.Task | None = None
        self._autostart_task: asyncio.Task | None = None
        self._schedule_lock = asyncio.Lock()
        self._last_attempt: dict[str, float] = {}
        self._last_failure_notice: dict[str, float] = {}


    async def cog_load(self) -> None:
        """Start the timetable watcher when this process owns the accounts."""
        if not schedule.is_manager():
            log.info(
                "accounts: managed child process, the timetable stays with the parent"
            )
            return
        if self._schedule_task is None or self._schedule_task.done():
            self._schedule_task = asyncio.create_task(
                self._schedule_loop(), name="account-schedule"
            )
        if _cfg_bool("accounts.autostart", True) and (
            self._autostart_task is None or self._autostart_task.done()
        ):
            self._autostart_task = asyncio.create_task(
                self._autostart(), name="account-autostart"
            )

    async def cog_unload(self) -> None:
        """Stop the timetable watcher before the cog leaves."""
        auto_task, self._autostart_task = self._autostart_task, None
        if auto_task is not None:
            auto_task.cancel()
            await asyncio.gather(auto_task, return_exceptions=True)
        task, self._schedule_task = self._schedule_task, None
        if task is None:
            return
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def _autostart(self) -> None:
        """Start every enabled profile once, with a short gap between them."""
        await asyncio.sleep(2.0)
        try:
            profiles = account.load()
        except Exception:
            log.exception("accounts: could not read the profiles for autostart")
            return
        main_token = config.token("TOKEN") or ""
        for profile in profiles:
            if not profile.enabled:
                continue
            if main_token and profile.token == main_token:
                log.info(
                    "accounts: autostart skipped %s: its token belongs to the "
                    "main process",
                    profile.name,
                )
                continue
            current = self._procs.get(profile.name)
            if current is not None and current.poll() is None:
                continue
            result = self.start(profile.name)
            if not result.get("ok"):
                log.warning(
                    "accounts: autostart skipped %s: %s",
                    profile.name,
                    result.get("error"),
                )
            await asyncio.sleep(3.0)


    async def _schedule_loop(self) -> None:
        """Check the timetable on an interval.  Never raise."""
        await asyncio.sleep(2.0)
        while True:
            try:
                await self.check_schedule()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("accounts: schedule check failed")
            delay = _cfg_int("schedule.check_secs", 20, 5, 300)
            await asyncio.sleep(delay)

    async def check_schedule(self, now: datetime | None = None) -> list[dict]:
        """Apply the timetable once.  Return the actions that ran."""
        async with self._schedule_lock:
            return await self._check_schedule(now)

    async def _check_schedule(self, now: datetime | None) -> list[dict]:
        """Read the timetable and start or stop the accounts it covers."""
        if not schedule.is_manager():
            return []
        if not _cfg_bool("schedule.enabled", False):
            return []
        weeks = schedule.load()
        if not weeks:
            return []
        profiles = account.load()
        if not profiles:
            return []
        running = {
            str(row.get("name")): bool(row.get("running"))
            for row in self.status()
        }
        mode = str(config.get("schedule.mode", "full") or "full")
        cooldown = float(_cfg_int("schedule.restart_delay_secs", 300, 60, 3600))
        if now is None:
            timezone_name = config.timezone()
            now = schedule.now_for(timezone_name)
        stamp = time.time()
        actions: list[dict] = []

        for profile in profiles:
            if not profile.enabled:
                continue
            name = profile.name
            week = weeks.get(name)
            if week is None or not week.enabled:
                continue
            is_running = running.get(name, False)
            action = schedule.decision(
                week,
                now,
                running=is_running,
                enabled=True,
                mode=mode,
                last_attempt=self._last_attempt.get(name, 0.0),
                now_ts=stamp,
                cooldown_secs=cooldown,
            )
            if action == "start":
                self._last_attempt[name] = stamp
                result = await asyncio.to_thread(self.start, name)
                if result.get("ok"):
                    actions.append({"account": name, "action": "started"})
                    await self._schedule_event(
                        f"schedule started {name}", "ok", name
                    )
                else:
                    log.warning(
                        "accounts: schedule could not start %s: %s",
                        name,
                        result.get("error", "unknown error"),
                    )
                    await self._schedule_failure(name)
            elif action == "stop":
                result = await asyncio.to_thread(self.stop, name)
                if result.get("ok"):
                    actions.append({"account": name, "action": "stopped"})
                    await self._schedule_event(
                        f"schedule stopped {name}", "info", name
                    )
                else:
                    log.warning(
                        "accounts: schedule could not stop %s: %s",
                        name,
                        result.get("error", "unknown error"),
                    )
        return actions

    async def _schedule_event(self, text: str, priority: str, name: str) -> None:
        """Emit one timetable event.  A failure here stays local."""
        try:
            await shared_state.add_event(
                "system",
                text,
                priority,
                {"account": name, "source": "schedule"},
            )
        except Exception:
            log.debug("accounts: schedule event failed", exc_info=True)

    async def _schedule_failure(self, name: str) -> None:
        """Emit at most one start-failure event per account per hour."""
        stamp = time.time()
        last = self._last_failure_notice.get(name, 0.0)
        if stamp - last < SCHEDULE_RETRY_NOTICE_SECS:
            return
        self._last_failure_notice[name] = stamp
        await self._schedule_event(
            f"schedule could not start {name}", "warn", name
        )


    def start(self, name: str) -> dict:
        """Start one profile.  Return ``{"ok": True, "pid": pid}`` or a reason."""
        key = str(name or "").strip()
        profiles = account.load()
        profile = next((item for item in profiles if item.name == key), None)
        if profile is None:
            return {"ok": False, "error": f"unknown account {key!r}"}
        if not profile.enabled:
            return {"ok": False, "error": f"account {key!r} is disabled"}

        others = [item for item in profiles if item.name != key]
        errors = account.validate(profile, others)
        if errors:
            return {"ok": False, "error": "invalid profile: " + "; ".join(errors)}

        self._reap()
        current = self._procs.get(key)
        if current is not None and current.poll() is None:
            return {"ok": False, "error": f"account {key!r} is already running"}

        try:
            proc = subprocess.Popen(
                account.command_for(profile),
                cwd=str(repo_root()),
                env=account.env_for(profile),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except Exception as exc:
            log.warning(
                "accounts: could not start %s: %s: %s",
                key,
                type(exc).__name__,
                exc,
            )
            return {"ok": False, "error": "the account could not start"}

        self._procs[key] = proc
        self._exit_codes.pop(key, None)
        if not self._atexit_ready:
            atexit.register(self.stop_all)
            self._atexit_ready = True
        log.info("accounts: started %s (pid %s)", key, proc.pid)
        return {"ok": True, "pid": proc.pid}

    def stop(self, name: str) -> dict:
        """Terminate one profile, wait up to 10 seconds, then kill it."""
        key = str(name or "").strip()
        self._reap()
        proc = self._procs.get(key)
        if proc is None:
            return {"ok": False, "error": f"account {key!r} is not running"}
        try:
            proc.terminate()
            try:
                proc.wait(timeout=STOP_TIMEOUT_SECS)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=STOP_KILL_WAIT_SECS)
                except subprocess.TimeoutExpired:
                    log.warning(
                        "accounts: %s is still running after kill", key
                    )
                    return {
                        "ok": False,
                        "error": (
                            f"account {key!r} is still running "
                            "after terminate and kill"
                        ),
                    }
        except Exception as exc:
            log.warning(
                "accounts: could not stop %s: %s: %s",
                key,
                type(exc).__name__,
                exc,
            )
            return {"ok": False, "error": "the account could not stop"}

        if proc.poll() is None:
            return {
                "ok": False,
                "error": (
                    f"account {key!r} is still running "
                    "after terminate and kill"
                ),
            }

        self._procs.pop(key, None)
        code = proc.poll()
        if code is not None:
            self._exit_codes[key] = int(code)
        log.info("accounts: stopped %s", key)
        return {"ok": True}

    def status(self) -> list[dict]:
        """Return one row per profile with a masked token and the live state."""
        self._reap()
        rows: list[dict] = []
        for profile in account.load():
            proc = self._procs.get(profile.name)
            running = False
            if proc is not None:
                try:
                    running = proc.poll() is None
                except Exception:
                    running = False
            rows.append({
                "name": profile.name,
                "token": account.mask(profile.token),
                "running": bool(running),
                "pid": proc.pid if running else None,
                "exit_code": None if running else self._exit_codes.get(profile.name),
                "enabled": bool(profile.enabled),
                "dashboard_port": profile.dashboard_port,
            })
        return rows

    async def tick(self, channel=None) -> None:
        """Reap exited processes and emit one event per exit.  Never raise."""
        try:
            self._reap()
            pending, self._pending_exits = self._pending_exits, []
            for name, code in pending:
                text = f"account {name} exited with code {code}"
                try:
                    await shared_state.add_event(
                        "system",
                        text,
                        "warn" if code else "info",
                        {"account": name, "exit_code": code},
                    )
                except Exception:
                    log.debug("accounts: event failed", exc_info=True)
        except Exception:
            log.exception("accounts: tick failed")

    def stop_all(self) -> None:
        """Stop every running profile.  Used at shutdown."""
        for name in list(self._procs):
            try:
                self.stop(name)
            except Exception:
                log.debug(
                    "accounts: stop_all failed for %s", name, exc_info=True
                )


    def _reap(self) -> list[tuple[str, int]]:
        """Collect exited processes and queue one event per exit."""
        exited: list[tuple[str, int]] = []
        for name, proc in list(self._procs.items()):
            try:
                code = proc.poll()
            except Exception:
                code = None
            if code is None:
                continue
            self._procs.pop(name, None)
            value = int(code)
            self._exit_codes[name] = value
            self._pending_exits.append((name, value))
            exited.append((name, value))
        del self._pending_exits[:-MAX_PENDING_EXITS]
        return exited
