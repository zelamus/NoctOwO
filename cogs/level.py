"""cogs/level.py — chat-XP grind with random lowercase lines.

OwO awards XP for an ordinary chat message.  This cog sends one short
lowercase line on a wide random gap, up to a session cap, so the account
gains XP without repeating a fixed command.  An optional rich presence
rotates the same kind of line.

Every line is generated from the local alphabet.  No API is called and no
message content is fetched from anywhere.
"""

from __future__ import annotations

import logging
import random
import string
import time

import discord
from discord.ext import commands

from core import config, shared_state

log = logging.getLogger(__name__)

SECTION = "Level"

MIN_LINE_LEN = 8
MAX_LINE_LEN = 24
ALPHABET = string.ascii_lowercase
MAX_PRESENCE_LEN = 128

FIELDS = [
    dict(path="level.enabled", type="bool", default=False,
         label="Level grind", section=SECTION,
         help="Send one short random line on a timer to gain chat XP."),
    dict(path="level.min_gap_secs", type="int", default=90, min=30, max=3600,
         label="Minimum gap (s)", section=SECTION,
         help="Shortest wait between two lines."),
    dict(path="level.jitter_secs", type="int", default=30, min=0, max=600,
         label="Jitter (s)", section=SECTION,
         help="Random extra wait added to each gap."),
    dict(path="level.max_lines", type="int", default=50, min=1, max=1000,
         label="Maximum lines per session", section=SECTION,
         help="Stop after this many lines until the next restart."),
    dict(path="level.target_level", type="int", default=0, min=0, max=500,
         label="Target level", section=SECTION,
         help="Level to aim for. 0 means no target. The grind does not stop "
              "at this value."),
    dict(path="level.presence_enabled", type="bool", default=False,
         label="Rich presence", section=SECTION,
         help="Show a short random line as the Discord activity."),
    dict(path="level.presence_text", type="str", default="",
         label="Presence text", section=SECTION,
         help="Fixed activity text. Empty means a random line."),
    dict(path="level.presence_rotate_secs", type="int", default=1800,
         min=300, max=21600,
         label="Presence rotation (s)", section=SECTION,
         help="How often the activity changes."),
]

config.register_fields(FIELDS)


def _int(value, default, low=None, high=None):
    """Coerce one setting to int and clamp it.  Never raises."""
    try:
        result = int(value)
    except (TypeError, ValueError):
        result = int(default)
    if low is not None:
        result = max(low, result)
    if high is not None:
        result = min(high, result)
    return result


def random_line(rng=None) -> str:
    """Return a random lowercase line of 8 to 24 letters.

    The result has no space, digit, quote, dot, or slash, so it cannot form
    a URL.  ``rng`` accepts a ``random.Random`` for a repeatable test.
    """
    source = rng if rng is not None else random
    length = source.randint(MIN_LINE_LEN, MAX_LINE_LEN)
    return "".join(source.choice(ALPHABET) for _ in range(length))


def should_send(now, last_sent, settings, lines_sent) -> bool:
    """Return True when one line is due.

    ``settings`` holds the flat ``level.*`` keys: ``enabled``,
    ``min_gap_secs``, and ``max_lines``.  The function is pure: it reads no
    clock and no config.
    """
    if not isinstance(settings, dict):
        return False
    if not bool(settings.get("enabled", False)):
        return False
    limit = _int(settings.get("max_lines", 50), 50, 1)
    try:
        sent = int(lines_sent)
    except (TypeError, ValueError):
        sent = 0
    if sent >= limit:
        return False
    gap = _int(settings.get("min_gap_secs", 90), 90, 0)
    if last_sent is None:
        return True
    try:
        last = float(last_sent)
        current = float(now)
    except (TypeError, ValueError):
        return False
    return current - last >= gap


class LevelGrind(commands.Cog):
    """Random lowercase lines for chat XP, plus an optional presence."""

    def __init__(self, bot) -> None:
        self.bot = bot
        self._lines_sent = 0
        self._last_sent = 0.0
        self._jitter_delay = 0.0
        self._presence_at = 0.0
        self._presence_name = ""

    def _now(self) -> float:
        """Clock used for every gap.  Tests patch it."""
        return time.monotonic()

    def _settings(self) -> dict:
        """Read the level settings from config on every tick."""
        return {
            "enabled": bool(config.get("level.enabled", False)),
            "min_gap_secs": _int(
                config.get("level.min_gap_secs", 90), 90, 30, 3600
            ),
            "jitter_secs": _int(
                config.get("level.jitter_secs", 30), 30, 0, 600
            ),
            "max_lines": _int(
                config.get("level.max_lines", 50), 50, 1, 1000
            ),
        }

    def status(self) -> dict:
        """Return the live values the Level page shows."""
        now = self._now()
        last = self._last_sent
        return {
            "enabled": bool(config.get("level.enabled", False)),
            "lines_sent": self._lines_sent,
            "last_sent_ago": None if last <= 0 else max(0, int(now - last)),
            "presence": bool(config.get("level.presence_enabled", False)),
            "presence_text": self._presence_name or str(
                config.get("level.presence_text", "") or ""
            ),
        }

    def record_manual_send(self) -> None:
        """Count one manual send in the lines-sent counter.

        The page sends the line.  This method records it with the same
        fields ``tick`` updates after a send.
        """
        settings = self._settings()
        self._last_sent = self._now()
        self._jitter_delay = (
            random.uniform(0, settings["jitter_secs"])
            if settings["jitter_secs"] > 0
            else 0.0
        )
        self._lines_sent += 1

    async def tick(self, channel) -> None:
        """Send one line when due.  Never raises."""
        try:
            import main

            if getattr(main, "RUN_PAUSED", False):
                return
            if getattr(main, "CAPTCHA_HOLD", False):
                return

            await self.apply_presence()

            settings = self._settings()
            now = self._now()
            last = self._last_sent + self._jitter_delay
            if not should_send(now, last, settings, self._lines_sent):
                return

            line = random_line()
            try:
                await main.send(channel, line)
            except Exception:
                log.exception("[level] send failed: %s", line)
                await shared_state.add_event(
                    shared_state.EventKind.SYSTEM,
                    "[level] send failed",
                    shared_state.EventPriority.ERROR,
                    {"line": line},
                )
                return

            self._last_sent = now
            self._jitter_delay = (
                random.uniform(0, settings["jitter_secs"])
                if settings["jitter_secs"] > 0
                else 0.0
            )
            self._lines_sent += 1
            log.info("[level] sent line %d: %s", self._lines_sent, line)
            await shared_state.add_event(
                shared_state.EventKind.SYSTEM,
                f"[level] sent line {self._lines_sent}",
                shared_state.EventPriority.OK,
                {"line": line, "lines_sent": self._lines_sent},
            )
        except Exception:
            log.exception("[level] tick failed")

    async def apply_presence(self, force: bool = False) -> None:
        """Set or rotate the rich presence.  Every failure is logged."""
        try:
            if not bool(config.get("level.presence_enabled", False)):
                if self._presence_name:
                    self._presence_name = ""
                    self._presence_at = 0.0
                    try:
                        await self.bot.change_presence(activity=None)
                    except Exception:
                        log.exception("[level] could not clear the presence")
                return
            now = self._now()
            rotate = _int(
                config.get("level.presence_rotate_secs", 1800),
                1800,
                300,
                21600,
            )
            if (
                not force
                and self._presence_at > 0
                and now - self._presence_at < rotate
            ):
                return
            self._presence_at = now
            text = str(config.get("level.presence_text", "") or "").strip()
            name = text[:MAX_PRESENCE_LEN] if text else random_line()
            try:
                await self.bot.change_presence(
                    activity=discord.Game(name=name)
                )
            except Exception:
                log.exception("[level] presence update failed")
                return
            self._presence_name = name
        except Exception:
            log.exception("[level] presence check failed")
