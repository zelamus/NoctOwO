"""
cogs/giveaway.py — OWO Giveaway Auto-Joiner
Designed for the discord.py-self selfbot project.

Drop this file in your cogs/ folder and add the following to on_ready():
    from cogs.giveaway import Giveaway
    await self.add_cog(Giveaway(self))

Configure the section below before running.
"""

import asyncio
import json
import logging
import os
import random
import threading

import discord
from discord.ext import commands

from core import config, shared_state
from core.atomic import write_atomic

log = logging.getLogger(__name__)


DEFAULT_CHANNEL_IDS: list[int] = [
    1168797827464429618,
    1099453684691243098,
    1168797748343099444,
]
DEFAULT_CLICK_DELAY_MS = (20100, 240200)
DEFAULT_HISTORY_SCAN_LIMIT = 30

GIVEAWAY_CHANNEL_IDS: list[int] = list(DEFAULT_CHANNEL_IDS)
HISTORY_SCAN_LIMIT = DEFAULT_HISTORY_SCAN_LIMIT
CLICK_COOLDOWN_MS = DEFAULT_CLICK_DELAY_MS

OWO_BOT_ID = 408785106942164992

DB_PATH = "giveaway_db.json"

_SAVE_LOCK = threading.Lock()



def _jitter_range(min_ms: float, max_ms: float) -> float:
    """Return a random sleep duration (seconds) between min_ms and max_ms."""
    return random.uniform(min_ms, max_ms) / 1000.0


def clean_channel_ids(values) -> list[int]:
    """Return a clean list of positive channel ids from a config value."""
    if not isinstance(values, (list, tuple, set)):
        return list(DEFAULT_CHANNEL_IDS)
    result: list[int] = []
    for item in values:
        if isinstance(item, bool):
            continue
        try:
            channel_id = int(item)
        except (TypeError, ValueError):
            continue
        if channel_id > 0:
            result.append(channel_id)
    return result


def click_delay_bounds(value=None) -> tuple[int, int]:
    """Return a valid (min_ms, max_ms) click delay pair."""
    raw = (
        config.get("giveaway.click_delay_ms", list(DEFAULT_CLICK_DELAY_MS))
        if value is None else value
    )
    try:
        low, high = int(raw[0]), int(raw[1])
    except (TypeError, ValueError, IndexError, KeyError):
        low, high = DEFAULT_CLICK_DELAY_MS
    low = max(0, low)
    high = max(0, high)
    if low > high:
        low, high = high, low
    return low, high


def giveaway_title(message) -> str:
    """Return the giveaway embed title, else its author name, else ''."""
    for embed in getattr(message, "embeds", None) or []:
        title = getattr(embed, "title", None)
        if title:
            return str(title)
        author = getattr(embed, "author", None)
        name = getattr(author, "name", None)
        if name:
            return str(name)
    return ""


def _load_db() -> set[int]:
    """Load the set of already-joined message IDs from disk."""
    if not os.path.exists(DB_PATH):
        return set()
    try:
        with open(DB_PATH) as f:
            data = json.load(f)
        return set(data.get("joined", []))
    except Exception as e:
        log.warning("giveaway: could not read db (%s), starting fresh.", e)
        return set()


def _save_db(joined) -> None:
    """Persist joined message IDs to disk.

    ``joined`` is a set or a zero-argument callable that returns one.
    The snapshot runs inside the lock so an older copy cannot win last.
    """
    try:
        with _SAVE_LOCK:
            snapshot = joined() if callable(joined) else joined
            write_atomic(
                DB_PATH,
                lambda handle: json.dump({"joined": list(snapshot)}, handle),
            )
    except Exception as e:
        log.warning("giveaway: could not save db: %s", e)


def _is_giveaway_embed(message: discord.Message) -> bool:
    """Return True if the message looks like an OWO giveaway."""
    if message.author.id != OWO_BOT_ID:
        return False
    if not message.embeds:
        return False
    for embed in message.embeds:
        author_name = getattr(embed.author, "name", None) or ""
        if "A New Giveaway Appeared!" in author_name:
            return True
    return False


def _get_join_button(message: discord.Message):
    """
    Return the first non-disabled button in the action rows, or None.
    discord.py-self exposes message.components as a list of ActionRow-like objects,
    each with a .children list of Component objects.
    """
    try:
        for row in message.components:
            for btn in row.children or []:
                if btn is not None and not btn.disabled:
                    return btn
    except (IndexError, AttributeError):
        pass
    return None


class Giveaway(commands.Cog):
    """Automatically joins OWO giveaways in configured channels."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.joined: set[int] = _load_db()
        self.last_joined_title = ""
        self._backfill_task: asyncio.Task | None = None
        self._join_tasks: set[asyncio.Task] = set()
        self._pending: set[int] = set()

    def snapshot(self) -> dict:
        """Return a read-only view of the join state for the page."""
        return {
            "watched_channels": clean_channel_ids(
                config.get("giveaway.channel_ids", list(DEFAULT_CHANNEL_IDS))
            ),
            "joined_count": len(self.joined),
            "last_joined_title": self.last_joined_title,
        }


    async def cog_load(self):
        """Kick off the history backfill once the bot is ready."""
        if not config.get("giveaway.enabled", True):
            return
        self._backfill_task = asyncio.create_task(self._run_backfill())

    async def cog_unload(self):
        if self._backfill_task and not self._backfill_task.done():
            self._backfill_task.cancel()
        for task in list(self._join_tasks):
            task.cancel()
        self._pending.clear()


    async def _run_backfill(self):
        """Wait until ready, then scan channel history for unjoinable giveaways."""
        await self.bot.wait_until_ready()
        await asyncio.sleep(random.uniform(3, 7))

        channel_ids = clean_channel_ids(
            config.get("giveaway.channel_ids", list(DEFAULT_CHANNEL_IDS))
        )
        scan_limit = config.get("giveaway.history_scan_limit", HISTORY_SCAN_LIMIT)
        for channel_id in channel_ids:
            channel = self.bot.get_channel(channel_id)
            if channel is None:
                try:
                    channel = await self.bot.fetch_channel(channel_id)
                except Exception as e:
                    log.warning("giveaway: cannot fetch channel %d — %s", channel_id, e)
                    continue

            log.info("giveaway: scanning history in #%s (last %d messages)…",
                     channel.name, scan_limit)

            try:
                async for message in channel.history(limit=scan_limit):
                    if (
                        _is_giveaway_embed(message)
                        and message.id not in self.joined
                        and message.id not in self._pending
                    ):
                        btn = _get_join_button(message)
                        if btn:
                            self._pending.add(message.id)
                            try:
                                await self._click_and_record(btn, message)
                            finally:
                                self._pending.discard(message.id)
                        else:
                            log.info(
                                "giveaway: no join button for msg %d in #%s, "
                                "skipping.",
                                message.id, channel.name,
                            )
            except discord.Forbidden:
                log.warning("giveaway: no read-history permission in #%s.", channel.name)
            except Exception as e:
                log.error("giveaway: backfill error in channel %d — %s", channel_id, e)

        log.info("giveaway: backfill complete.")


    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        """Intercept live giveaway announcements."""
        if not config.get("giveaway.enabled", True):
            return
        channel_ids = clean_channel_ids(
            config.get("giveaway.channel_ids", list(DEFAULT_CHANNEL_IDS))
        )
        if message.channel.id not in channel_ids:
            return
        if not _is_giveaway_embed(message):
            return
        if message.id in self.joined or message.id in self._pending:
            return

        self._pending.add(message.id)
        task = asyncio.create_task(self._handle_giveaway(message))
        self._join_tasks.add(task)
        task.add_done_callback(self._join_tasks.discard)

    async def _handle_giveaway(self, message: discord.Message):
        try:
            delay = _jitter_range(*click_delay_bounds())
            log.info(
                "giveaway: new giveaway in #%s — waiting %.1fs before clicking…",
                message.channel.name, delay
            )
            await asyncio.sleep(delay)

            try:
                message = await message.channel.fetch_message(message.id)
            except Exception as e:
                log.warning("giveaway: could not re-fetch message %d — %s", message.id, e)
                return

            btn = _get_join_button(message)
            if btn:
                await self._click_and_record(btn, message)
            else:
                log.info("giveaway: button already disabled in #%s, skipping.",
                         message.channel.name)
        finally:
            self._pending.discard(message.id)


    async def _click_and_record(self, button, message: discord.Message):
        try:
            if shared_state.get_state_sync().captcha_detected:
                log.info("giveaway: captcha hold, skip click in #%s.",
                         message.channel.name)
                return
            await button.click()
            self.joined.add(message.id)
            self.last_joined_title = giveaway_title(message)
            await asyncio.to_thread(_save_db, lambda: set(self.joined))
            log.info(
                "giveaway: ✅ joined giveaway (msg %d) in #%s",
                message.id, message.channel.name
            )
        except discord.Forbidden:
            log.warning("giveaway: forbidden — can't click button in #%s.",
                        message.channel.name)
        except discord.HTTPException as e:
            log.error("giveaway: HTTP error clicking button — %s", e)
        except Exception as e:
            log.error("giveaway: unexpected error clicking button — %s", e)


async def setup(bot: commands.Bot):
    await bot.add_cog(Giveaway(bot))
