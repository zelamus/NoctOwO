"""
praybot.py — standalone OwO "wpray" streak self-bot.

DISCLAIMER: Selfbots violate Discord's ToS and can get the account banned.
Use at your own risk.

What it does
------------
Runs as its OWN process / gateway, entirely separate from main.py (it never
imports the main selfbot). It reads the pray token or the primary token
from `accounts.json` and, once told to start,
repeatedly sends the OwO prayer command::

    wpray <PRAY_TARGET_ID> x<count>

with ``count`` increasing by 1 on every post (x1, x2, x3 …). Before the first
post it scans the pray channel's recent history for the bot's own last
``wpray <target> xN`` message and resumes from N+1, so restarts never reset
the streak.

Timing / humanization
---------------------
* The delay between two prayers is drawn from a Gaussian (≈mean 5:45) and
  clamped to the required window: minimum 5:00, maximum 6:30.
* Every ~2 hours the bot takes a break of ~30 minutes (25-35 min).
* If anyone @mentions the bot or replies to one of the bot's messages, the
  prayer loop halts immediately (``!start`` can resume it later).

Settings
--------
The ``pray.*`` fields in config/settings.json override every value in this
module. The loop reads them at the point of use, so a dashboard edit applies
without a restart. Set ``pray.enabled`` to false to stop the loop.

Control
-------
The owner (OWNER_ID) can send ``!start`` / ``!stop`` in a DM to this account:
``!start`` begins praying, ``!stop`` halts it. The bot idles connected and
waits for those commands after logging in.
"""

from __future__ import annotations

import asyncio
import logging
import os
import random
import re

import discord
from dotenv import load_dotenv

from core import account, config, logformat

log = logging.getLogger("praybot")

load_dotenv()

try:
    _profile_values = account.selected_values()
except Exception:
    _profile_values = None

if _profile_values is not None:
    TOKEN = _profile_values.get("PRAY_TOKEN") or _profile_values.get("TOKEN") or ""
else:
    TOKEN = os.getenv("PRAY_TOKEN") or os.getenv("TOKEN")

PRAY_TARGET_ID = 226830006683303936
PRAY_CHANNEL_ID = 1387387918825553950
OWNER_ID = 1221080840411549708
HALT_EXEMPT_IDS = {519287796549156864}

PRAY_MIN_GAP_SEC = 5.0 * 60
PRAY_MAX_GAP_SEC = 6.5 * 60
PRAY_GAP_SIGMA_SEC = 30.0

LONG_NAP_EVERY_SEC = 2 * 60 * 60
LONG_NAP_MIN_SEC = 25 * 60
LONG_NAP_MAX_SEC = 35 * 60

START_COUNT = 1

OWO_BOT_ID = 408785106942164992

RE_PRAY = re.compile(r"wpray\s+(\d+)\s+x\s*(\d+)", re.IGNORECASE)



def _as_int(path: str, fallback: int) -> int:
    """Read an integer setting. Return the fallback when the value is bad."""
    try:
        return int(config.get(path, fallback))
    except (TypeError, ValueError):
        return fallback


def _pair(path: str, fallback: tuple[float, float]) -> tuple[float, float]:
    """Read a two-number setting. Return the fallback when the value is bad."""
    value = config.get(path, list(fallback))
    try:
        low, high = float(value[0]), float(value[1])
    except (TypeError, ValueError, IndexError, KeyError):
        return fallback
    if low > high:
        low, high = high, low
    return low, high


def pray_enabled() -> bool:
    """Return the live pray.enabled flag."""
    return bool(config.get("pray.enabled", True))


def pray_target_id() -> int:
    """Return the live wpray target ID."""
    return _as_int("pray.target_id", PRAY_TARGET_ID)


def pray_channel_id() -> int:
    """Return the live prayer channel ID."""
    return _as_int("pray.channel_id", PRAY_CHANNEL_ID)


def pray_owner_id() -> int:
    """Return the live owner ID for !start and !stop."""
    return _as_int("pray.owner_id", OWNER_ID)


def pray_start_count() -> int:
    """Return the count to use when no channel history exists."""
    return max(1, _as_int("pray.start_count", START_COUNT))


def pray_halt_exempt_ids() -> set[int]:
    """Return the IDs whose pings never halt the loop."""
    raw = config.get("pray.halt_exempt_ids", sorted(HALT_EXEMPT_IDS))
    try:
        return {int(item) for item in raw}
    except (TypeError, ValueError):
        return set(HALT_EXEMPT_IDS)


def pray_gap_window() -> tuple[float, float]:
    """Return the live minimum and maximum gap in seconds."""
    return _pair("pray.gap_secs", (PRAY_MIN_GAP_SEC, PRAY_MAX_GAP_SEC))


def pray_long_nap_every() -> float:
    """Return the live seconds between long naps."""
    return float(max(1, _as_int("pray.long_nap_every_secs", LONG_NAP_EVERY_SEC)))


def pray_long_nap_secs() -> tuple[float, float]:
    """Return the live long nap minimum and maximum in seconds."""
    return _pair("pray.long_nap_secs", (LONG_NAP_MIN_SEC, LONG_NAP_MAX_SEC))



def next_gap(rng: random.Random | None = None) -> float:
    """Gaussian gap between prayers, clamped to the configured window."""
    rng = rng or random
    low, high = pray_gap_window()
    gap = rng.gauss((low + high) / 2, PRAY_GAP_SIGMA_SEC)
    return max(low, min(high, gap))


def resume_count(entries: list[tuple[int, str]], target_id: int, own_id: int) -> int:
    """Highest x<count> the account (own_id) already used for target_id.

    ``entries`` are (author_id, content) pairs so other people's prayers to
    the same target don't inflate the resume point. Returns 0 when nothing
    matches, so the caller can fall back to START_COUNT.
    """
    best = 0
    for author_id, content in entries:
        if author_id != own_id:
            continue
        m = RE_PRAY.search(content or "")
        if m and int(m.group(1)) == target_id:
            best = max(best, int(m.group(2)))
    return best


def pray_command(count: int) -> str:
    """Build the wpray command for the live target ID."""
    return f"wpray {pray_target_id()} x{count}"



class PrayerBot(discord.Client):
    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.stop_ev = asyncio.Event()
        self.pray_task: asyncio.Task | None = None
        self.sent_ids: set[int] = set()


    async def on_ready(self) -> None:
        log.info(
            "Prayer bot logged in as %s — waiting for !start from owner %d",
            self.user, pray_owner_id(),
        )

    async def on_message(self, msg: discord.Message) -> None:
        if msg.author.id == self.user.id:
            return

        if isinstance(msg.channel, discord.DMChannel) and msg.author.id == pray_owner_id():
            cmd = (msg.content or "").strip()
            if cmd == "!start":
                await self._cmd_start(msg)
            elif cmd == "!stop":
                await self._cmd_stop(msg)
            return

        if msg.author.id == OWO_BOT_ID:
            return
        if msg.author.id in pray_halt_exempt_ids():
            return
        pinged = (msg.mentions and self.user in msg.mentions) or getattr(msg, "mention_everyone", False)
        replied = bool(msg.reference) and (msg.reference.message_id or None) in self.sent_ids
        if pinged or replied:
            await self._halt(f"{msg.author} {'pinged' if pinged else 'replied'} me")


    async def _cmd_start(self, msg: discord.Message) -> None:
        if self.pray_task and not self.pray_task.done():
            await msg.channel.send("already praying — all good.")
            return
        self.stop_ev.clear()
        self.sent_ids.clear()
        self.pray_task = asyncio.create_task(self._pray_driver(msg.channel))
        await msg.channel.send("started praying.")

    async def _cmd_stop(self, msg: discord.Message) -> None:
        await self._halt("owner sent !stop")
        await msg.channel.send("stopped.")

    async def _halt(self, why: str) -> None:
        log.warning("Halting prayer loop: %s", why)
        self.stop_ev.set()


    async def _fetch_pray_channel(self) -> discord.TextChannel:
        channel_id = pray_channel_id()
        ch = self.get_channel(channel_id)
        if ch is None:
            ch = await self.fetch_channel(channel_id)
        return ch

    async def _pray_driver(self, control_dm) -> None:
        if not pray_enabled():
            log.info("pray.enabled is false — prayer loop stopped")
            return
        channel_id = pray_channel_id()
        try:
            channel = await self._fetch_pray_channel()
        except Exception:
            log.exception("cannot open pray channel %d — aborting", channel_id)
            return
        try:
            count = await self._resume_count(channel)
            log.info("next prayer starts at x%d", count)
            await self._pray_forever(channel, count)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("prayer loop died unexpectedly")

    async def _resume_count(self, channel: discord.TextChannel) -> int:
        start = pray_start_count()
        entries = []
        try:
            entries.extend(
                (m.author.id, m.content or "") async for m in channel.history(limit=200)
            )
        except discord.Forbidden:
            log.warning("no history access — starting at x%d", start)
            return start
        found = resume_count(entries, pray_target_id(), self.user.id)
        return found + 1 if found else start

    async def _pray_forever(self, channel: discord.TextChannel, start_count: int) -> None:
        count = start_count
        last_nap = asyncio.get_running_loop().time()
        while not self.stop_ev.is_set():
            if not pray_enabled():
                log.info("pray.enabled is false — prayer loop stopped")
                return
            cmd = pray_command(count)
            try:
                sent = await channel.send(cmd)
                self.sent_ids.add(sent.id)
            except Exception:
                log.exception("failed to send %r — retrying in 60s", cmd)
                if await self._sleep(60):
                    return
                continue
            log.info("sent %s", cmd)

            elapsed = asyncio.get_running_loop().time() - last_nap
            if elapsed >= pray_long_nap_every():
                low, high = pray_long_nap_secs()
                nap = random.uniform(low, high)
                log.info("long nap: ~%.1f min", nap / 60)
                if await self._sleep(nap):
                    return
                last_nap = asyncio.get_running_loop().time()

            gap = next_gap()
            log.info("next prayer x%d in %.0f s", count + 1, gap)
            if await self._sleep(gap):
                return
            count += 1

    async def _sleep(self, seconds: float) -> bool:
        """Sleep by 1.2s slices; returns True if a stop ("! stop") happened."""
        end = asyncio.get_running_loop().time() + seconds
        while asyncio.get_running_loop().time() < end:
            if self.stop_ev.is_set():
                return True
            await asyncio.sleep(min(1.2, end - asyncio.get_running_loop().time()))
        return self.stop_ev.is_set()



if __name__ == "__main__":
    logformat.configure()
    logging.getLogger("discord").setLevel(logging.WARNING)
    if not TOKEN:
        raise SystemExit("TOKEN is missing from .env — cannot start praybot")
    PrayerBot(enable_debug_events=False).run(TOKEN, log_handler=None)
