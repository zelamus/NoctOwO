"""schedule.py - weekly run timetable for the managed account processes.

One timetable is a wall-clock grid: seven days by twenty-four hours.  An hour
is on or off for one account.  A day switch turns every hour of that day off
without erasing the grid.

The module is pure.  ``load`` never raises on a bad file.  The supervisor reads
the timetable with ``decision``, and the web page reads and writes it through
``load``, ``save`` and ``week_from_payload``.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import zlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import pytz

from core.atomic import write_atomic

log = logging.getLogger(__name__)

SCHEDULE_FILE = "schedule.json"
DAYS = 7
HOURS = 24
SECTION = "Schedule"

DAY_NAMES = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)
DAY_SHORT = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")

MODES = ("full", "start_only")

PALETTE = (
    "#2F9E8F",
    "#C98A2E",
    "#4F6F8F",
    "#4B8B56",
    "#8A5A7A",
    "#A85454",
    "#3A7F8F",
    "#7F8A3F",
)

_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

FIELDS = [
    dict(
        path="schedule.enabled",
        type="bool",
        default=False,
        label="Weekly schedule",
        section=SECTION,
        help="Start and stop each account on the schedule.",
    ),
    dict(
        path="schedule.mode",
        type="choice",
        default="full",
        choices=[
            {"value": "full", "label": "Start and stop"},
            {"value": "start_only", "label": "Start only"},
        ],
        label="Weekly mode",
        section=SECTION,
        help="Start and stop also stops accounts outside active hours. Start only never stops them.",
    ),
    dict(
        path="schedule.check_secs",
        type="int",
        default=20,
        min=5,
        max=300,
        label="Check interval (s)",
        section=SECTION,
        help="How often the bot checks the schedule.",
    ),
    dict(
        path="schedule.restart_delay_secs",
        type="int",
        default=300,
        min=60,
        max=3600,
        label="Restart delay (s)",
        section=SECTION,
        help="Wait this long before a start retry or a restart.",
    ),
]


@dataclass
class Week:
    """One account timetable.  ``hours[day][hour]`` is on or off."""

    enabled: bool = False
    color: str = ""
    days: list[bool] = field(default_factory=lambda: [True] * DAYS)
    hours: list[list[bool]] = field(
        default_factory=lambda: [[False] * HOURS for _ in range(DAYS)]
    )




def paths() -> Path:
    """Return the timetable file: ``schedule.json`` at the repository root."""
    return Path(__file__).resolve().parent.parent / SCHEDULE_FILE


def load(path: str | os.PathLike | None = None) -> dict[str, Week]:
    """Read the timetables.  A missing or bad file returns an empty dict.

    One malformed entry is skipped with a warning.  The warning names the
    index and the file, never the entry.
    """
    target = Path(path) if path is not None else paths()
    try:
        text = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except UnicodeDecodeError:
        log.warning("schedule: %s is not UTF-8 text", target)
        return {}
    except OSError:
        log.warning("schedule: could not read %s", target)
        return {}
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        log.warning("schedule: %s is not valid JSON", target)
        return {}
    if data is None:
        return {}
    if not isinstance(data, dict):
        log.warning("schedule: %s does not hold an object", target)
        return {}
    entries = data.get("accounts", {})
    if entries is None:
        return {}
    if not isinstance(entries, dict):
        log.warning("schedule: %s has no account object", target)
        return {}
    weeks: dict[str, Week] = {}
    for index, (name, entry) in enumerate(entries.items()):
        week = week_from_entry(entry)
        if not isinstance(name, str) or not name.strip() or week is None:
            log.warning(
                "schedule: skipped malformed entry %d in %s", index, target
            )
            continue
        weeks[name.strip()] = week
    return weeks


def save(
    weeks: Mapping[str, Week],
    path: str | os.PathLike | None = None,
) -> None:
    """Write the timetables atomically, sorted by account name."""
    target = Path(path) if path is not None else paths()
    accounts = {
        str(name): week_to_dict(week)
        for name, week in sorted(weeks.items(), key=lambda item: str(item[0]))
    }
    payload = {"version": 1, "accounts": accounts}

    def write_payload(handle) -> None:
        json.dump(payload, handle, indent=2)
        handle.write("\n")

    write_atomic(target, write_payload)


def week_to_dict(week: Week) -> dict:
    """Return one timetable as a JSON-safe dict."""
    return {
        "enabled": bool(week.enabled),
        "color": str(week.color or ""),
        "days": [bool(value) for value in week.days],
        "hours": [[bool(value) for value in row] for row in week.hours],
    }


def week_from_entry(entry: object) -> Week | None:
    """Build a Week from one JSON entry, or None when the entry is malformed."""
    if not isinstance(entry, dict):
        return None
    days = _bool_list(entry.get("days"), DAYS)
    if days is None:
        return None
    raw_hours = entry.get("hours")
    if not isinstance(raw_hours, list) or len(raw_hours) != DAYS:
        return None
    hours: list[list[bool]] = []
    for row in raw_hours:
        parsed = _bool_list(row, HOURS)
        if parsed is None:
            return None
        hours.append(parsed)
    enabled = _as_bool(entry.get("enabled", False))
    if enabled is None:
        return None
    color = entry.get("color", "")
    if color is None:
        color = ""
    if not isinstance(color, str):
        return None
    return Week(
        enabled=enabled,
        color=color if is_color(color) else "",
        days=days,
        hours=hours,
    )




def blank(color: str = "") -> Week:
    """Return a new timetable with every day on and every hour off."""
    return Week(enabled=False, color=color if is_color(color) else "")


def is_active(week: Week | None, when: datetime) -> bool:
    """Return True when the timetable runs at ``when``."""
    if week is None or not week.enabled:
        return False
    day = when.weekday()
    if not 0 <= day < DAYS or len(week.days) != DAYS:
        return False
    if not week.days[day]:
        return False
    hour = when.hour
    row = week.hours[day] if day < len(week.hours) else None
    if not isinstance(row, list) or not 0 <= hour < len(row):
        return False
    return bool(row[hour])


def next_change(
    week: Week | None,
    now: datetime,
    horizon_days: int = 8,
) -> tuple[datetime, bool] | None:
    """Return ``(when, active)`` for the next on/off change, or None.

    The scan walks hour boundaries.  It looks at ``horizon_days`` days, so a
    week with no change returns None.
    """
    if week is None:
        return None
    current = is_active(week, now)
    probe = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    for _ in range(max(1, int(horizon_days)) * HOURS):
        if probe.tzinfo is not None and now.tzinfo is not None:
            probe = probe.astimezone(now.tzinfo)
        if is_active(week, probe) != current:
            return probe, (not current)
        probe += timedelta(hours=1)
    return None


def hour_blocks(day_hours: Iterable[bool]) -> list[tuple[int, int]]:
    """Return ``[(start, end), ...]`` for the runs of on hours in one day."""
    blocks: list[tuple[int, int]] = []
    start: int | None = None
    for hour, value in enumerate(day_hours):
        if value and start is None:
            start = hour
        elif not value and start is not None:
            blocks.append((start, hour))
            start = None
    if start is not None:
        blocks.append((start, HOURS))
    return blocks


def weekly_hours(week: Week | None) -> int:
    """Return the number of on hours that the day switches allow."""
    if week is None:
        return 0
    total = 0
    for day in range(DAYS):
        if day < len(week.days) and not week.days[day]:
            continue
        row = week.hours[day] if day < len(week.hours) else []
        total += sum(1 for value in row if value)
    return total


def active_days(week: Week | None) -> int:
    """Return how many days have the day switch on."""
    if week is None:
        return 0
    return sum(1 for value in week.days if value)




def decision(
    week: Week | None,
    now: datetime,
    *,
    running: bool,
    enabled: bool,
    mode: str = "full",
    last_attempt: float = 0.0,
    now_ts: float = 0.0,
    cooldown_secs: float = 0.0,
) -> str:
    """Return ``start``, ``stop``, ``wait`` or ``none`` for one account.

    This function is pure.  The supervisor passes the live process state.
    """
    if not enabled:
        return "none"
    if week is None or not week.enabled:
        return "none"
    should_run = is_active(week, now)
    if should_run:
        if running:
            return "none"
        if now_ts - float(last_attempt or 0.0) < max(0.0, cooldown_secs):
            return "wait"
        return "start"
    if running and mode == "full":
        return "stop"
    return "none"


def is_manager(environ: Mapping[str, str] | None = None) -> bool:
    """Return True when this process owns the account supervisor.

    ``account.env_for`` sets ``OWO_ACCOUNT_NAME`` for every managed child, so a
    child never enforces the timetable a second time.
    """
    env = os.environ if environ is None else environ
    return not str(env.get("OWO_ACCOUNT_NAME", "") or "").strip()


def now_for(timezone_name: str = "") -> datetime:
    """Return the current time in ``timezone_name``, or server local time."""
    text = str(timezone_name or "").strip()
    if text:
        with contextlib.suppress(Exception):
            return datetime.now(pytz.timezone(text))
    return datetime.now()


def timezone_label(timezone_name: str = "") -> str:
    """Return a short label for the configured timezone."""
    text = str(timezone_name or "").strip()
    return text if text and valid_timezone(text) else "server time"


def valid_timezone(timezone_name: str) -> bool:
    """Return True for an empty name or a name that pytz knows."""
    text = str(timezone_name or "").strip()
    if not text:
        return True
    try:
        pytz.timezone(text)
    except Exception:
        return False
    return True


def color_for(name: str) -> str:
    """Return a stable palette colour for one account name."""
    seed = zlib.crc32(str(name or "").encode("utf-8")) & 0xFFFFFFFF
    return PALETTE[seed % len(PALETTE)]


def is_color(value: object) -> bool:
    """Return True for a ``#RRGGBB`` value."""
    return isinstance(value, str) and bool(_COLOR_RE.fullmatch(value))




def week_from_payload(
    payload: object,
    base: Week | None = None,
) -> tuple[Week | None, str]:
    """Build a Week from a JSON body.  Return ``(week, error)``.

    A missing key keeps the value from ``base``.  ``error`` is empty on success.
    """
    if not isinstance(payload, dict):
        return None, "Invalid schedule data."
    week = Week(
        enabled=bool(base.enabled) if base is not None else False,
        color=str(base.color or "") if base is not None else "",
        days=list(base.days) if base is not None else [True] * DAYS,
        hours=(
            [list(row) for row in base.hours]
            if base is not None
            else [[False] * HOURS for _ in range(DAYS)]
        ),
    )
    if "enabled" in payload:
        enabled = _as_bool(payload.get("enabled"))
        if enabled is None:
            return None, "enabled must be true or false"
        week.enabled = enabled
    if "color" in payload:
        color = payload.get("color")
        if not is_color(color):
            return None, "color must look like #RRGGBB"
        week.color = str(color)
    if "days" in payload:
        days = _bool_list(payload.get("days"), DAYS)
        if days is None:
            return None, f"days must hold {DAYS} true or false values"
        week.days = days
    if "hours" in payload:
        rows = payload.get("hours")
        if not isinstance(rows, list) or len(rows) != DAYS:
            return None, f"hours must hold {DAYS} rows"
        hours: list[list[bool]] = []
        for row in rows:
            parsed = _bool_list(row, HOURS)
            if parsed is None:
                return None, f"each hours row must hold {HOURS} values"
            hours.append(parsed)
        week.hours = hours
    return week, ""




def _blank_hours() -> list[list[bool]]:
    return [[False] * HOURS for _ in range(DAYS)]


def _bool_list(value: object, length: int) -> list[bool] | None:
    """Return a bool list of ``length``, or None when the shape is wrong."""
    if not isinstance(value, list) or len(value) != length:
        return None
    items: list[bool] = []
    for entry in value:
        parsed = _as_bool(entry)
        if parsed is None:
            return None
        items.append(parsed)
    return items


def _as_bool(value: object) -> bool | None:
    """Return ``value`` as a bool, or None when it is not a bool value."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off"):
            return False
    return None
