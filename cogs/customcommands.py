"""cogs/customcommands.py — owner-defined timed commands.

The owner edits the list from the Commands page.  Each entry sends one
command on its own interval, with an optional random delay.  A restart
re-seeds every schedule from the current time.

``custom_commands.entries`` uses config type ``json``.  The value is a list
of entry objects; this module parses and validates it before a send.
"""

from __future__ import annotations

import json
import logging
import random
import time

from discord.ext import commands

from core import config, shared_state

log = logging.getLogger(__name__)

SECTION = "Custom commands"

MIN_INTERVAL_SECS = 30
MAX_INTERVAL_SECS = 86400
MAX_JITTER_SECS = 3600
MAX_COMMAND_LEN = 200
MAX_ENTRIES = 50
MAX_ENTRIES_JSON = 20000

FIELDS = [
    dict(path="custom_commands.enabled", type="bool", default=False,
         label="Custom commands", section=SECTION,
         help="Send owner-defined commands on a timer."),
    dict(path="custom_commands.dry_run", type="bool", default=True,
         label="Dry run", section=SECTION,
         help="Log the command and send nothing."),
    dict(path="custom_commands.shuffle_extra", type="bool", default=True,
         label="Shuffle command order", section=SECTION,
         help="Randomize the due order so the send pattern is not fixed."),
    dict(path="custom_commands.entries", type="json", default=[],
         label="Entries", section=SECTION,
         editor_label="Edit on the Commands page",
         help="One row per command: text, send interval, jitter and "
              "on/off. Edit it on the Commands page."),
    dict(path="custom_commands.max_per_cycle", type="int", default=2,
         min=1, max=10, label="Maximum sends per cycle", section=SECTION,
         help="Cap on commands sent in one main-loop cycle."),
]

config.register_fields(FIELDS)


def _number(item: dict, name: str, default: int, index: int) -> int:
    """Read one integer field from a submitted entry."""
    value = item.get(name, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"entry {index}: {name} must be a number")
    if isinstance(value, float) and not value.is_integer():
        raise ValueError(f"entry {index}: {name} must be a whole number")
    return int(value)


def validate_entries(payload: object) -> list[dict]:
    """Validate a submitted entry list.  Raises ValueError with a message."""
    if not isinstance(payload, list):
        raise ValueError("entries must be a JSON array")
    if len(payload) > MAX_ENTRIES:
        raise ValueError(f"too many entries (maximum {MAX_ENTRIES})")
    result: list[dict] = []
    for index, item in enumerate(payload, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"entry {index} must be an object")
        command = item.get("command")
        if not isinstance(command, str):
            raise ValueError(f"entry {index}: command must be text")
        command = command.strip()
        if not command:
            raise ValueError(f"entry {index}: command is empty")
        if len(command) >= MAX_COMMAND_LEN:
            raise ValueError(
                f"entry {index}: command must be under {MAX_COMMAND_LEN} characters"
            )
        if command.startswith("!"):
            raise ValueError(f"entry {index}: command must not start with '!'")
        interval = _number(item, "interval_secs", 1800, index)
        if not MIN_INTERVAL_SECS <= interval <= MAX_INTERVAL_SECS:
            raise ValueError(
                f"entry {index}: interval_secs must be "
                f"{MIN_INTERVAL_SECS}..{MAX_INTERVAL_SECS}"
            )
        jitter = _number(item, "jitter_secs", 0, index)
        if not 0 <= jitter <= MAX_JITTER_SECS:
            raise ValueError(
                f"entry {index}: jitter_secs must be 0..{MAX_JITTER_SECS}"
            )
        enabled = item.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ValueError(f"entry {index}: enabled must be true or false")
        result.append({
            "command": command,
            "interval_secs": interval,
            "jitter_secs": jitter,
            "enabled": enabled,
        })
    return result


def parse_entries_with_warnings(raw: object) -> tuple[list[dict], int]:
    """Return usable entries and a dropped or changed count.

    Accepts a JSON string or a list.  Malformed entries are dropped and
    numbers are clamped, so a hand-edited setting cannot crash a tick.
    The count adds one per dropped entry and one per clamped value.
    """
    if isinstance(raw, str):
        try:
            data = json.loads(raw) if raw.strip() else []
        except json.JSONDecodeError:
            log.warning("[custom-commands] entries is not valid JSON; ignored")
            return [], 1
    elif isinstance(raw, list):
        data = raw
    else:
        return [], 1
    if not isinstance(data, list):
        return [], 1

    result: list[dict] = []
    warnings = 0
    for item in data:
        if not isinstance(item, dict):
            warnings += 1
            continue
        command = item.get("command")
        if not isinstance(command, str):
            warnings += 1
            continue
        command = command.strip()
        if not command or command.startswith("!"):
            warnings += 1
            continue
        if len(command) >= MAX_COMMAND_LEN:
            warnings += 1
            continue
        try:
            interval = int(item.get("interval_secs", 1800))
            jitter = int(item.get("jitter_secs", 0))
        except (TypeError, ValueError):
            warnings += 1
            continue
        clamped_interval = max(
            MIN_INTERVAL_SECS, min(MAX_INTERVAL_SECS, interval)
        )
        if clamped_interval != interval:
            warnings += 1
        interval = clamped_interval
        clamped_jitter = max(0, min(MAX_JITTER_SECS, jitter))
        if clamped_jitter != jitter:
            warnings += 1
        jitter = clamped_jitter
        result.append({
            "command": command,
            "interval_secs": interval,
            "jitter_secs": jitter,
            "enabled": item.get("enabled", True) is not False,
        })
    return result, warnings


parse_entries_detailed = parse_entries_with_warnings


def parse_entries(raw: object) -> list[dict]:
    """Return a usable entry list from a stored value."""
    entries, _warnings = parse_entries_with_warnings(raw)
    return entries


def entries_to_json(entries: list[dict]) -> str:
    """Serialize entries as the compact JSON string config stores."""
    return json.dumps(entries, separators=(",", ":"), ensure_ascii=False)


def pick_extra(seq):
    """Return one item from ``seq``.

    The order is shuffled first while ``custom_commands.shuffle_extra`` is
    on, so a caller never follows a fixed pattern.  An empty sequence
    returns None.
    """
    items = list(seq or ())
    if not items:
        return None
    if config.get("custom_commands.shuffle_extra", True):
        random.shuffle(items)
    return items[0]


_instance: CustomCommands | None = None


def get_instance() -> CustomCommands | None:
    """Return the loaded cog, or None before the cog is added to the bot."""
    return _instance


class CustomCommands(commands.Cog):
    """Timed owner-defined commands, edited from the Commands page."""

    def __init__(self, bot) -> None:
        global _instance
        self.bot = bot
        self._next_due: dict[str, float] = {}
        self._last_warnings = 0
        self._known_entries: list[dict] = []
        self._entries_raw_key: str | None = None
        self._entries_cache: list[dict] | None = None
        self._entries_cache_warnings = 0
        _instance = self

    def cog_unload(self) -> None:
        global _instance
        if _instance is self:
            _instance = None


    def _now(self) -> float:
        """Clock used for every schedule comparison.  Tests patch it."""
        return time.monotonic()

    def _entries(self) -> list[dict]:
        """Return the parsed entries for the stored raw value.

        The cache key is the raw string from config.  A list value
        uses a canonical JSON string as the key.  The parse runs
        only when that key changes.  Callers get dict copies.  A
        caller change to one copy cannot change the cached entry.
        """
        raw = config.get("custom_commands.entries", "[]")
        if isinstance(raw, str):
            key: str | None = raw
        else:
            try:
                key = json.dumps(
                    raw, sort_keys=True, separators=(",", ":")
                )
            except (TypeError, ValueError):
                key = None
        cached = getattr(self, "_entries_cache", None)
        if (
            key is not None
            and cached is not None
            and getattr(self, "_entries_raw_key", None) == key
        ):
            self._last_warnings = int(
                getattr(self, "_entries_cache_warnings", 0)
            )
            return [dict(entry) for entry in cached]
        entries, warnings = parse_entries_with_warnings(raw)
        self._last_warnings = warnings
        if key is not None:
            self._entries_raw_key = key
            self._entries_cache = [dict(entry) for entry in entries]
            self._entries_cache_warnings = warnings
        return entries

    def warnings(self) -> int:
        """Return the dropped or changed count from the last parse."""
        return int(getattr(self, "_last_warnings", 0))

    def state(self, now: float | None = None) -> dict:
        """Return entries, the warnings count, and the next due list."""
        entries = self._entries()
        return {
            "entries": entries,
            "warnings": self._last_warnings,
            "next_due": self.next_due(now),
        }

    @staticmethod
    def _entry_key(index_or_entry, entry: dict | None = None) -> str:
        """Return a stable key for one entry.

        The key uses command, interval and jitter.  A reorder keeps the
        same key for the same row values.
        """
        if entry is None:
            entry = index_or_entry  # type: ignore[assignment]
        try:
            interval = int(entry.get("interval_secs", 1800))
        except (TypeError, ValueError, AttributeError):
            interval = 1800
        try:
            jitter = int(entry.get("jitter_secs", 0))
        except (TypeError, ValueError, AttributeError):
            jitter = 0
        command = ""
        try:
            command = str(entry.get("command", ""))
        except AttributeError:
            command = ""
        return f"{command}|{interval}|{jitter}"

    def _migrate_due(self, entry: dict, key: str) -> float | None:
        """Return a due time matched by command, interval and jitter."""
        command = str(entry.get("command", ""))
        for old in list(getattr(self, "_known_entries", [])):
            if (
                str(old.get("command", "")) == command
                and old.get("interval_secs") == entry.get("interval_secs")
                and old.get("jitter_secs") == entry.get("jitter_secs")
            ):
                old_key = str(old.get("_key", ""))
                if old_key and old_key != key and old_key in self._next_due:
                    return self._next_due.pop(old_key)
        return None

    def _migrate_stray(self, needs: list[dict], live: set[str]) -> None:
        """Migrate stray old keys for entries in ``needs``.

        Old keys hold a plain command or an index and a command.  They
        do not hold interval or jitter.  Assign the earliest stray due
        times to the smallest interval and jitter values first.
        """
        if not needs:
            return
        stray: dict[str, list[tuple[float, str]]] = {}
        for old_key, due in list(self._next_due.items()):
            if old_key in live:
                continue
            head, sep, tail = old_key.partition("|")
            if sep and head.isdigit():
                command = tail
            elif sep:
                continue
            else:
                command = old_key
            stray.setdefault(command, []).append((float(due), old_key))
        for command, candidates in stray.items():
            group = [
                entry for entry in needs
                if str(entry.get("command", "")) == command
            ]
            group.sort(
                key=lambda entry: (
                    int(entry.get("interval_secs", 1800)),
                    int(entry.get("jitter_secs", 0)),
                )
            )
            candidates.sort()
            for entry, (due, old_key) in zip(group, candidates, strict=False):
                self._next_due.pop(old_key, None)
                self._next_due[entry["_key"]] = due

    def _sync(self, entries: list[dict], now: float) -> None:
        """Seed new entries from ``now`` and drop removed ones."""
        live: set[str] = set()
        for entry in entries:
            live.add(self._entry_key(entry))
        needs: list[dict] = []
        for entry in entries:
            key = self._entry_key(entry)
            entry["_key"] = key
            if key in self._next_due:
                continue
            migrated = self._migrate_due(entry, key)
            if migrated is not None:
                self._next_due[key] = migrated
            else:
                needs.append(entry)
        self._migrate_stray(needs, live)
        for entry in entries:
            self._next_due.setdefault(
                entry["_key"], now + entry["interval_secs"]
            )
        for stale in [key for key in self._next_due if key not in live]:
            del self._next_due[stale]
        self._known_entries = [dict(entry) for entry in entries]

    def due_entries(self, now: float | None = None) -> list[dict]:
        """Return the enabled entries whose next-due time has passed."""
        now = self._now() if now is None else float(now)
        entries = self._entries()
        self._sync(entries, now)
        return [
            entry for entry in entries
            if entry["enabled"] and self._next_due[entry["_key"]] <= now
        ]

    def next_due(self, now: float | None = None) -> list[dict]:
        """Return ``[{"command", "in_secs"}]`` sorted by wait time."""
        now = self._now() if now is None else float(now)
        entries = self._entries()
        self._sync(entries, now)
        items = [
            {
                "command": entry["command"],
                "in_secs": max(
                    0, round(self._next_due[entry["_key"]] - now)
                ),
            }
            for entry in entries
            if entry["enabled"]
        ]
        items.sort(key=lambda item: item["in_secs"])
        return items

    def mark_sent(self, entry: dict, now: float | None = None) -> float:
        """Record a send and return the new next-due time."""
        now = self._now() if now is None else float(now)
        interval = max(
            MIN_INTERVAL_SECS,
            min(MAX_INTERVAL_SECS, int(entry.get("interval_secs", 1800))),
        )
        jitter = max(
            0, min(MAX_JITTER_SECS, int(entry.get("jitter_secs", 0)))
        )
        delay = random.uniform(0, jitter) if jitter > 0 else 0.0
        due = now + interval + delay
        key = entry.get("_key")
        if not key:
            key = self._entry_key({
                "command": entry.get("command", ""),
                "interval_secs": interval,
                "jitter_secs": jitter,
            })
        self._next_due[str(key)] = due
        return due


    async def tick(self, channel) -> None:
        """Send the due commands for this cycle.  Never raises."""
        try:
            if not config.get("custom_commands.enabled", False):
                return

            import main

            if getattr(main, "CAPTCHA_HOLD", False):
                return
            if getattr(main, "RUN_PAUSED", False):
                return

            now = self._now()
            due = self.due_entries(now)
            if not due:
                return

            try:
                limit = int(config.get("custom_commands.max_per_cycle", 2))
            except (TypeError, ValueError):
                limit = 2
            limit = max(1, min(10, limit))

            if config.get("custom_commands.shuffle_extra", True):
                random.shuffle(due)

            dry_run = bool(config.get("custom_commands.dry_run", True))
            for entry in due[:limit]:
                command = entry["command"]
                if dry_run:
                    log.info("[custom-commands] would send: %s", command)
                    await shared_state.add_event(
                        shared_state.EventKind.SYSTEM,
                        f"[custom-commands] would send: {command}",
                        shared_state.EventPriority.INFO,
                        {"command": command, "dry_run": True},
                    )
                    self.mark_sent(entry, now)
                    continue

                try:
                    await main.send(channel, command)
                except Exception:
                    log.exception(
                        "[custom-commands] send failed: %s", command
                    )
                    await shared_state.add_event(
                        shared_state.EventKind.SYSTEM,
                        f"[custom-commands] send failed: {command}",
                        shared_state.EventPriority.ERROR,
                        {"command": command},
                    )
                    continue

                log.info("[custom-commands] sent: %s", command)
                await shared_state.add_event(
                    shared_state.EventKind.SYSTEM,
                    f"[custom-commands] sent: {command}",
                    shared_state.EventPriority.OK,
                    {"command": command},
                )
                self.mark_sent(entry, now)
        except Exception:
            log.exception("[custom-commands] tick failed")
