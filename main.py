"""
Discord Selfbot - wh/wb Command Replicator
DISCLAIMER: Selfbots violate Discord's ToS. Use at your own risk.
"""

import asyncio
import collections
import contextlib
import importlib
import json
import logging
import os
import random
import re
import sys
import time
from asyncio import Queue
from typing import ClassVar

import aiohttp
import discord
from discord.ext import commands
from dotenv import load_dotenv

from cogs import analytics, humanizer
from cogs import captcha as captcha_feature
from cogs.autoquest import AutoQuest, quest_rows
from cogs.bossbattle import Boss
from cogs.dashboard import Dashboard
from cogs.giveaway import Giveaway
from cogs.huntBotSolver import solveHbCaptcha
from cogs.owo_captcha_solver import solve_letterword
from core import account, config, logformat, setup_checks, shared_state

EXTRA_COG_MODULES = (
    ("cogs.accounts", "Accounts"),
    ("cogs.autoenhance", "AutoEnhance"),
    ("cogs.gambling", "Gambling"),
    ("cogs.customcommands", "CustomCommands"),
    ("cogs.economy", "Economy"),
    ("cogs.level", "LevelGrind"),
)
EXTRA_COG_NAMES = tuple(name for _, name in EXTRA_COG_MODULES)
load_dotenv()
logformat.configure()
log = logging.getLogger(__name__)

_LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")


def apply_log_level() -> int:
    """Apply general.log_level to the root logger and return the level in use."""
    root = logging.getLogger()
    try:
        name = str(config.get("general.log_level") or "").strip().upper()
    except Exception:
        name = ""
    if name not in _LOG_LEVELS:
        log.warning("Invalid general.log_level %r, keeping %s.",
                    name or None, logging.getLevelName(root.level))
        return root.level
    level = getattr(logging, name)
    root.setLevel(level)
    return level


apply_log_level()

try:
    _profile_values = account.selected_values()
except Exception:
    _profile_values = None
if _profile_values is not None:
    TOKEN = _profile_values.get("TOKEN") or ""
    os.environ["TOKEN"] = TOKEN
    try:
        CHANNEL_ID = int(_profile_values.get("CHANNEL_ID") or "")
    except (TypeError, ValueError):
        CHANNEL_ID = 0
    os.environ["CHANNEL_ID"] = str(CHANNEL_ID)
else:
    TOKEN = os.getenv("TOKEN") or config.token("TOKEN")
    _channel_env = os.getenv("CHANNEL_ID")
    try:
        CHANNEL_ID = int(_channel_env)
    except (TypeError, ValueError):
        CHANNEL_ID = int(config.get("general.channel_id") or 0)
BOSS_CHANNEL_ID = config.get("boss.channel_id")
OWO_BOT_ID = 408785106942164992
LOOTBOX_ITEM_NAME = config.get("inventory.lootbox_item_name")
EVENT_CHANNEL_ID = config.get("events.channel_id")
EVENT_ANNOUNCEMENT_KEYWORDS = tuple(
    kw.strip() for kw in (config.get("events.keywords") or "").split(",") if kw.strip()
)
CRUNE_MARKER = config.get("events.crune_marker")
CRATE_OPEN_INTERVAL_S = config.get("inventory.crate_interval_secs")
BCRATE_ITEM_ID = config.get("inventory.bcrate_item_id")


WH_WB_GAPS_MS = config.get("hunting.wh_wb_gaps_ms")
CYCLE_GAPS_MS = config.get("hunting.cycle_gaps_ms")
EXTRA_CMDS = [tuple(item) for item in config.get("hunting.extra_commands")]


MESSAGE_QUEUE_MAXSIZE = 1000
message_queue: Queue = Queue(maxsize=MESSAGE_QUEUE_MAXSIZE)


def _enqueue_message_nowait(message, queue=None) -> None:
    """Put one message on the queue without blocking the caller.

    The function drops the oldest queued message when the queue is full.
    The function never raises for a full queue.
    """
    target = message_queue if queue is None else queue
    try:
        target.put_nowait(message)
        return
    except asyncio.QueueFull:
        pass
    try:
        target.get_nowait()
        dropped = True
    except Exception:
        dropped = False
    if dropped:
        log.warning("Message queue full. Dropped the oldest queued message.")
    try:
        target.put_nowait(message)
    except Exception:
        log.warning("Message queue full. Dropped the incoming message.")


inventory_cache: dict = {}
RUN_PAUSED = False
CAPTCHA_HOLD = False
active_gems: set = set()
star_gems_mode: bool = False
star_gem_active: bool = False
channel_event_active: bool = False
channel_event_ends_at: float | None = None
crate_open_mode: bool = False
crate_open_stage: str = "off"
owo_listener_lock = asyncio.Lock()

humanizer_instance = humanizer.Humanizer()

"""
wh: Hunts for animals.
wb: Battle.
wcl: Checklist.
w use: Use command, for gems.
wq: Quests.
"""

SUPERSCRIPT_MAP = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789")


def captcha_image_url_from_message(message) -> str:
    """Return the first image attachment URL, or the first embed image URL."""
    attachments = list(getattr(message, "attachments", None) or [])
    image_suffixes = (".png", ".jpg", ".jpeg", ".gif", ".webp")
    for attachment in attachments:
        ctype = (getattr(attachment, "content_type", "") or "").lower()
        filename = str(getattr(attachment, "filename", "")).lower()
        if ctype.startswith("image/") or filename.endswith(image_suffixes):
            return attachment.url
    if attachments:
        return attachments[0].url
    for embed in getattr(message, "embeds", None) or []:
        image = getattr(embed, "image", None)
        if image and getattr(image, "url", None):
            return image.url
    return ""


def captcha_letter_count_from_text(content) -> int:
    """Return the letter count stated in a captcha message, or 0 if unknown."""
    if not content:
        return 0
    match = re.search(r"(\d+)\s*(?:letters?|characters?|chars?)", content, re.IGNORECASE)
    if not match:
        match = re.search(r"(\d+)", content)
    return int(match.group(1)) if match else 0


def _captcha_pending_path() -> str:
    """Return the runtime file that stores one pending captcha per account."""
    slug = re.sub(r"[^a-zA-Z0-9_.-]+", "_", _self_account_name() or "main")
    name = f"captcha_pending_{slug}.json"
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), name)


def _write_captcha_pending(data: dict) -> None:
    """Store the pending captcha. The function never raises."""
    try:
        path = _captcha_pending_path()
        tmp_path = path + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp_path, path)
    except Exception as exc:
        log.debug("Captcha pending write skipped: %s", type(exc).__name__)


def _read_captcha_pending() -> dict | None:
    """Read the pending captcha file. The function returns None on any fault."""
    try:
        with open(_captcha_pending_path(), encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _clear_captcha_pending() -> None:
    """Delete the pending captcha file. The function never raises."""
    with contextlib.suppress(OSError):
        os.remove(_captcha_pending_path())


def should_type_for(content) -> bool:
    """Return True for quest and social commands that may use human typing."""
    command = (content or "").strip().lower()
    if not command:
        return False
    no_type = ("wh", "wb", "wah", "wlb", "w use", "w sell", "w cash")
    if any(command == word or command.startswith(word + " ") for word in no_type):
        return False
    chat_commands = ("wq", "owoq", "w hug", "w cookie", "w pray", "w curse", "ws ", "wcf")
    return any(command.startswith(word) for word in chat_commands)


def rand_pair(path, fallback):
    """Return a random int from a configured [low, high] pair."""
    low, high = config.get(path) or fallback
    return random.randint(int(low), int(high))


def startup_delay_secs() -> float:
    """Return general.startup_delay_secs, with a safe fallback when config fails."""
    try:
        return max(0.0, float(config.get("general.startup_delay_secs")))
    except Exception:
        return 2.0


def required_gems():
    """Return the configured set of gem numbers that must stay active."""
    return set(config.get("gems.numbers") or [1, 3, 4])


def _self_account_name() -> str:
    """Return this process account slug via the multi-account helper."""
    try:
        from cogs import multiaccount

        return multiaccount.self_name()
    except Exception:
        return str(os.getenv("OWO_ACCOUNT_NAME", "") or "").strip().lower() or "main"


def discord_identity(user) -> dict:
    """Return safe identity fields for one Discord user object."""
    name = getattr(user, "display_name", None) or getattr(user, "name", None)
    user_id = getattr(user, "id", None)
    avatar = getattr(user, "display_avatar", None) or getattr(user, "avatar", None)
    avatar_url = getattr(avatar, "url", None)
    return {
        "account_name": _self_account_name(),
        "discord_name": name if isinstance(name, str) else "",
        "discord_id": str(user_id) if isinstance(user_id, int) and not isinstance(user_id, bool) else "",
        "avatar_url": avatar_url if isinstance(avatar_url, str) else "",
    }


def event_channel_id():
    """Return the live event channel id."""
    return config.get("events.channel_id") or EVENT_CHANNEL_ID


def parse_inventory_stats(message_content):
    pattern = re.finditer(r"`(\d+)`<(a)?:(\w+):(\d+)>([⁰¹²³⁴⁵⁶⁷⁸⁹]+)", message_content)
    inventory = {}
    lb_count = 0
    crate_count = 0
    lootbox_name = config.get("inventory.lootbox_item_name") or LOOTBOX_ITEM_NAME

    for match in pattern:
        item_id = int(match.group(1))
        item_name = match.group(3)
        quantity = int(match.group(5).translate(SUPERSCRIPT_MAP))
        ext = "gif" if match.group(2) else "png"
        img = f"https://cdn.discordapp.com/emojis/{match.group(4)}.{ext}?size=64"

        inventory[item_name] = {
            "id": item_id,
            "quantity": quantity,
            "img": img,
        }

        if item_name == lootbox_name:
            lb_count = quantity
        elif item_name == "crate":
            crate_count = quantity

    return inventory, lb_count, crate_count


def parse_wh_response(message_content):
    found_gems = set()
    gem_matches = re.finditer(r"<a?:([a-z])gem(\d):\d+>", message_content)
    for match in gem_matches:
        gem_number = int(match.group(2))
        found_gems.add(gem_number)
    return found_gems


def has_gem_in_inventory(gem_num):
    """Check if any rarity of a given gem number exists in inventory cache."""
    for rarity in ["f", "l", "e", "m", "r", "u", "c"]:
        gem_key = f"{rarity}gem{gem_num}"
        if gem_key in inventory_cache and inventory_cache[gem_key]["quantity"] > 0:
            return gem_key
    return None

def has_star_gem_in_inventory():
    """Return the key of the highest-priority star gem available, or None."""
    for rarity in ["f", "l", "m", "e", "r", "u", "c"]:
        gem_key = f"{rarity}star"
        if gem_key in inventory_cache and inventory_cache[gem_key]["quantity"] > 0:
            return gem_key
    return None

def parse_wh_star_gem(message_content) -> bool:
    """Return True if any star gem emoji is present in a wh response."""
    return bool(re.search(r"<a?:[a-z]star:\d+>", message_content))

def is_event_announcement(content) -> bool:
    """Return True if any event-announcement keyword appears in content."""
    if not content:
        return False
    lowered = content.lower()
    keywords = (config.get("events.keywords") or "").split(",")
    names = [kw.strip() for kw in keywords if kw.strip()] or list(EVENT_ANNOUNCEMENT_KEYWORDS)
    return any(kw in lowered for kw in names)

def parse_event_ends_at(content) -> float | None:
    """Return the max unix timestamp found in <t:...> tags, else None."""
    if not content:
        return None
    matches = re.findall(r"<t:(\d+)(?::[a-zA-Z])?>", content)
    if not matches:
        return None
    return max(float(m) for m in matches)

def is_event_active(content, now=None) -> bool:
    """Return True if the event's end timestamp is still in the future."""
    ends_at = parse_event_ends_at(content)
    if ends_at is None:
        return False
    now = now if now is not None else time.time()
    return now < ends_at

def has_crune_marker(content) -> bool:
    """Return True if the crune marker emoji is present (case-sensitive)."""
    if content is None:
        return False
    marker = config.get("events.crune_marker") or CRUNE_MARKER
    return marker in content

def pick_event_announcement(messages) -> object | None:
    """Return the first (most recent) message whose content is an announcement."""
    for message in messages:
        if is_event_announcement(message.content):
            return message
    return None

def derive_crate_stage(inventory) -> str:
    """Return 'crate', 'bcrate', or 'off' based on the inventory snapshot."""
    bcrate_id = config.get("inventory.bcrate_item_id")
    if inventory.get("crate", {}).get("quantity", 0) > 0:
        return "crate"
    if (
        inventory.get("bcrate", {}).get("id") == bcrate_id
        and inventory.get("bcrate", {}).get("quantity", 0) > 0
    ):
        return "bcrate"
    return "off"

def crate_open_command(stage) -> str | None:
    """Return the crate-open command for a stage, or None if not openable."""
    if stage == "crate":
        return "wwc all"
    if stage == "bcrate":
        return "wbwc all"
    return None

async def apply_event_announcement(content):
    """Apply a (possibly empty) announcement content to the global event state.

    Active announcements turn on star-gems mode and (if the crune marker is
    present) crate-open mode. Empty/inactive content clears the channel
    event flags. It keeps star_gems_mode because a periodic rescan can miss
    an announcement that the live check already saw. The WCL reset path
    clears star_gems_mode. The else-branch is used by the periodic
    rescan to signal absence/expiry, not by the live on_message branch
    (which is gated by is_event_announcement).
    """
    global channel_event_active, channel_event_ends_at, crate_open_mode, crate_open_stage, star_gems_mode
    if is_event_active(content):
        channel_event_active = True
        channel_event_ends_at = parse_event_ends_at(content)
        star_gems_mode = True
        crate_open_mode = has_crune_marker(content) and bool(config.get("events.crate_open_enabled"))
        crate_open_stage = "off"
        log.info("🌟 Channel event active (ends at %s, crune=%s).", channel_event_ends_at, crate_open_mode)
        await shared_state.add_event(
            shared_state.EventKind.SYSTEM,
            "🌟 Channel event active — star gems mode ON",
            shared_state.EventPriority.OK,
            {"ends_at": channel_event_ends_at, "crate_open_mode": crate_open_mode},
        )
    else:
        channel_event_active = False
        channel_event_ends_at = None
        crate_open_mode = False
        crate_open_stage = "off"
        await shared_state.add_event(
            shared_state.EventKind.SYSTEM,
            "Channel event ended",
            shared_state.EventPriority.INFO,
        )

def clear_queue(q: Queue):
    while not q.empty():
        try:
            q.get_nowait()
        except Exception:
            break


async def clear_queue_locked(q: Queue):
    """Drain the queue while holding the listener lock for the full drain."""
    async with owo_listener_lock:
        clear_queue(q)


def pick(seq):
    return random.choice(seq)


def handle_drops(response_content: str, lootboxes_found: int, crates_found: int) -> tuple[int, int]:
    """Check a wh response for lootbox/crate drops and update counters + cache."""
    lootbox_name = config.get("inventory.lootbox_item_name") or LOOTBOX_ITEM_NAME
    if ":box:" in response_content:
        log.info("🎁 Lootbox found in wh response!")
        lootboxes_found += 1
        if lootbox_name in inventory_cache:
            inventory_cache[lootbox_name]["quantity"] += 1
        else:
            inventory_cache[lootbox_name] = {"id": 0, "quantity": 1}
    if ":crate:" in response_content:
        log.info("📦 Weapon crate found in wh response!")
        crates_found += 1
    return lootboxes_found, crates_found


def parse_wcl_reset_seconds(embed) -> int | None:
    """Parse 'Resets in XH YM ZS' from any part of a wcl embed (desc, fields, footer)."""
    texts = []
    if embed.description:
        texts.append(embed.description)
    for field in embed.fields:
        texts.append(field.name or "")
        texts.append(field.value or "")
    if embed.footer and embed.footer.text:
        texts.append(embed.footer.text)
    full = " ".join(texts)
    m = re.search(r"resets\s+in\s+(?:(\d+)H\s*)?(?:(\d+)M\s*)?(?:(\d+)S)?", full, re.IGNORECASE)
    if not m or not any(m.group(i) for i in (1, 2, 3)):
        return None
    h = int(m.group(1)) if m.group(1) else 0
    mins = int(m.group(2)) if m.group(2) else 0
    s = int(m.group(3)) if m.group(3) else 0
    return h * 3600 + mins * 60 + s


def _find_checklist_image_url(components: list) -> str | None:
    """Recursively find the first MediaGallery item URL containing 'checklist-rows' in components_v2 data."""
    for comp in components:
        if comp.get("type") == 12:
            for item in comp.get("items", []):
                url = item.get("media", {}).get("url", "")
                if "checklist-rows" in url:
                    return url
        child_url = _find_checklist_image_url(comp.get("components", []))
        if child_url:
            return child_url
    return None


def _find_checklist_claim_button(components: list) -> dict | None:
    """Recursively find the 'Claim Rewards' button (custom_id 'checklist:claim') in components_v2 data."""
    for comp in components:
        if comp.get("custom_id") == "checklist:claim":
            return comp
        child = _find_checklist_claim_button(comp.get("components", []))
        if child:
            return child
    return None


async def click_checklist_claim(bot, channel, message) -> bool:
    """Click the 'Claim Rewards' button (custom_id 'checklist:claim') on a components_v2 wcl message.

    Mirrors AutoQuest._interact — a direct POST to Discord's REST /interactions
    endpoint. Returns True when Discord accepted the interaction (HTTP 204).
    """
    session_id = getattr(getattr(bot, "ws", None), "session_id", None)
    if not session_id:
        log.error("wcl: no gateway session_id available — cannot click claim button.")
        return False

    guild_id = str(channel.guild.id) if hasattr(channel, "guild") and channel.guild else None
    req_json = {
        "type": 3,
        "application_id": str(OWO_BOT_ID),
        "channel_id": str(channel.id),
        "message_id": str(message.id),
        "session_id": session_id,
        "message_flags": message.flags.value,
        "data": {"component_type": 2, "custom_id": "checklist:claim"},
    }
    if guild_id:
        req_json["guild_id"] = guild_id

    headers = getattr(bot, "local_headers", None)
    if not headers:
        headers = {"Authorization": bot.token, "Content-Type": "application/json"}

    async with aiohttp.ClientSession() as http, http.post(
        "https://discord.com/api/v9/interactions",
        json=req_json,
        headers=headers,
    ) as resp:
        if resp.status != 204:
            log.error("wcl: claim interaction failed HTTP %d: %s", resp.status, await resp.text())
            return False
        return True


def _collect_component_texts(components: list) -> list[str]:
    """Recursively collect all TextDisplay content strings from components_v2 data."""
    texts = []
    for comp in components:
        if comp.get("type") == 10:
            texts.append(comp.get("content") or "")
        texts.extend(_collect_component_texts(comp.get("components", [])))
    return texts


def _requeue_pending_messages(pending) -> None:
    """Push drained messages back onto the shared queue in order."""
    for message in pending:
        _enqueue_message_nowait(message)


async def _drain_queue_for_match(timeout, matcher, label):
    """Drain the shared queue until the matcher accepts one message.

    The matcher returns a pair. The first item tells if the message matches.
    The second item is the value for a match. The helper returns the match
    value. The helper returns None on timeout or on error. The helper holds
    owo_listener_lock for the full drain. The helper requeues every drained
    message that does not match. The helper requeues pending messages on
    timeout and on error.
    """
    async with owo_listener_lock:
        deadline = asyncio.get_event_loop().time() + timeout
        pending = []
        try:
            while True:
                remaining = deadline - asyncio.get_event_loop().time()
                if remaining <= 0:
                    _requeue_pending_messages(pending)
                    return None
                try:
                    message = await asyncio.wait_for(message_queue.get(), timeout=remaining)
                except TimeoutError:
                    _requeue_pending_messages(pending)
                    return None

                matched, value = matcher(message)
                if matched:
                    _requeue_pending_messages(pending)
                    return value
                pending.append(message)

        except Exception as e:
            log.error("%s error: %s", label, e)
            _requeue_pending_messages(pending)
            return None


async def wait_for_wcl_response(bot, channel: discord.TextChannel, timeout: float = 15.0):
    """
    Wait for the OWO wcl response, handling both:
      - components_v2 format (new wcl — identified by a MediaGallery with checklist-rows.png)
      - embed format (legacy wcl — identified by embed containing 'checklist')
    Returns (discord.Message, raw_dict | None). raw_dict is populated for components_v2 only.
    """
    def _matches(message):
        if message.author.id == OWO_BOT_ID and message.channel.id == channel.id:
            raw = bot._raw_message_cache.get(str(message.id)) if bot else None
            if raw and _find_checklist_image_url(raw.get("components", [])):
                return True, (message, raw)

            if message.embeds:
                embed = message.embeds[0]
                searchable = " ".join(filter(None, [
                    embed.description,
                    *(f.name for f in embed.fields),
                    *(f.value for f in embed.fields),
                ]))
                if "checklist" in searchable.lower():
                    return True, (message, None)
        return False, None

    result = await _drain_queue_for_match(timeout, _matches, "wait_for_wcl_response")
    if result is None:
        return None, None
    return result


async def ocr_image_url(session: aiohttp.ClientSession, image_url: str) -> str:
    try:
        async with session.get(image_url) as img_resp:
            if img_resp.status != 200:
                log.error("OCR: failed to download checklist image (HTTP %d)", img_resp.status)
                return ""
            image_bytes = await img_resp.read()

        from cogs import quest_ocr

        loop = asyncio.get_running_loop()
        rows = await loop.run_in_executor(
            None, quest_ocr.ocr_image_bytes, image_bytes
        )
        if not rows:
            log.warning("OCR: offline engine returned no rows.")
            return ""
        items = quest_ocr.checklist_items_from_rows(rows)
        if items:
            return "\n".join(
                f"{label}\n{current}/{total}"
                for label, current, total, _done in items
            )
        return quest_ocr.rows_to_text(rows)

    except Exception as e:
        log.error("ocr_image_url error: %s", e)
        return ""


def jitter(base_ms: float, spread: float = 0.12) -> float:
    delta = base_ms * spread
    return (base_ms + random.uniform(-delta, delta)) / 1000.0


async def activate_star_gem_if_needed(channel: discord.TextChannel):
    """If star_gems_mode is on and no star gem is active, find and activate one."""
    global star_gem_active
    if not config.get("gems.star_gems_enabled"):
        return
    if not star_gems_mode or star_gem_active:
        return
    star_key = has_star_gem_in_inventory()
    if not star_key:
        log.info("🌟 Star gems mode active but no star gems found in inventory.")
        return
    log.info("🌟 Activating star gem: %s", star_key)
    await asyncio.sleep(jitter(random.uniform(800, 1500)))
    await check_inventory(channel)
    await asyncio.sleep(jitter(500))
    star_key = has_star_gem_in_inventory()
    if star_key and star_key in inventory_cache:
        item_id = inventory_cache[star_key]["id"]
        await asyncio.sleep(jitter(random.uniform(800, 1500)))
        await send(channel, f"w use {item_id}")
        inventory_cache[star_key]["quantity"] -= 1
        if inventory_cache[star_key]["quantity"] <= 0:
            del inventory_cache[star_key]
        star_gem_active = True
        await _push_gem_state()


CAPTCHA_HOLD_POLL_S = 1.0


async def wait_for_captcha_hold():
    """Block every send path until a human check clears."""
    while CAPTCHA_HOLD:
        await asyncio.sleep(CAPTCHA_HOLD_POLL_S)


def _is_non_retryable_http(exc) -> bool:
    if not isinstance(exc, discord.HTTPException):
        return False
    try:
        return int(getattr(exc, "status", None)) in (401, 403, 404)
    except (TypeError, ValueError):
        return False


async def _send_with_retries(send_once, on_success, retries: int, label: str):
    """Run one send operation with the shared retry policy.

    The send_once callable performs one attempt. The on_success callable
    runs inside the same try block after a send succeeds. The label names
    the caller in log lines. The caller keeps its own success log line.
    The caller keeps its own analytics call.
    """
    for attempt in range(1, retries + 1):
        try:
            await send_once()
            await on_success()
            return
        except (
            aiohttp.ClientConnectorError,
            aiohttp.ServerDisconnectedError,
            aiohttp.ClientOSError,
            discord.HTTPException,
            OSError,
        ) as e:
            if _is_non_retryable_http(e):
                log.error("%s failed with HTTP %s: %s", label, getattr(e, "status", None), e)
                raise
            if attempt == retries:
                log.error("%s failed after %d attempts: %s", label, retries, e)
                raise
            wait = 2 ** attempt + random.uniform(0, 1)
            log.warning("%s attempt %d/%d failed (%s), retrying in %.1fs...", label, attempt, retries, e, wait)
            await asyncio.sleep(wait)


async def send(channel: discord.TextChannel, content: str, retries: int = 5):
    await wait_for_captcha_hold()
    await humanizer_instance.wait_if_paused()
    started = time.perf_counter()

    async def _send_once():
        await channel.send(content)

    async def _on_success():
        log.info("sent: %r", content)
        await shared_state.update(
            last_command_at=time.time(),
        )
        with contextlib.suppress(Exception):
            analytics.record_command(
                str(content).split(" ", 1)[0][:40],
                (time.perf_counter() - started) * 1000,
                True,
            )

    await _send_with_retries(_send_once, _on_success, retries, "send")


async def send_chat(channel: discord.TextChannel, content: str, retries: int = 5):
    """Send a quest or social command with optional human-like typing."""
    await wait_for_captcha_hold()
    if not should_type_for(content):
        await send(channel, content, retries=retries)
        return
    await humanizer_instance.wait_if_paused()

    async def _send_once():
        await wait_for_captcha_hold()
        await humanizer_instance.type_and_send(channel, content)

    async def _on_success():
        log.info("sent (chat): %r", content)
        await shared_state.update(
            last_command_at=time.time(),
        )

    await _send_with_retries(_send_once, _on_success, retries, "send_chat")


async def wait_for_owo(channel, keyword, timeout=10.0):
    """
    Drains the shared message_queue looking for a matching OWO response.
    Since messages are queued as they arrive, nothing is ever missed.
    """
    def _matches(message):
        if (
            message.author.id == OWO_BOT_ID
            and message.channel.id == channel.id
            and keyword.lower() in message.content.lower()
        ):
            return True, message
        return False, None

    return await _drain_queue_for_match(timeout, _matches, "wait_for_owo")



async def _push_gem_state() -> None:
    lootbox_name = config.get("inventory.lootbox_item_name") or LOOTBOX_ITEM_NAME
    lb_entry = inventory_cache.get(lootbox_name)
    lb_qty = lb_entry.get("quantity", 0) if isinstance(lb_entry, dict) else 0
    crate_entry = inventory_cache.get("crate")
    crate_qty = crate_entry.get("quantity", 0) if isinstance(crate_entry, dict) else 0
    inv_copy = {
        k: dict(v) for k, v in inventory_cache.items() if isinstance(v, dict)
    }
    await shared_state.update(
        active_gems=set(active_gems),
        star_gem_active=star_gem_active,
        star_gems_mode=star_gems_mode,
        inventory_summary=inv_copy,
        lootboxes=lb_qty,
        crates=crate_qty,
    )


async def check_inventory(channel: discord.TextChannel):
    """Sends winv, waits for response, updates inventory_cache, and logs all items."""
    log.info("Checking inventory...")
    inv_listener = asyncio.ensure_future(wait_for_owo(channel, "Inventory"))
    sent = False
    try:
        await send(channel, "winv")
        sent = True
    finally:
        if not sent:
            inv_listener.cancel()

    inv_response = await inv_listener
    if inv_response:
        inventory, lb_count, crate_count = parse_inventory_stats(inv_response.content)
        inventory_cache.clear()
        inventory_cache.update(inventory)

        log.info("=== Full Inventory ===")
        for item, qty in inventory.items():
            log.info("  %s (ID: %d): %d", item, qty["id"], qty["quantity"])
        log.info("  [Summary] Lootboxes: %d, Crates: %d", lb_count, crate_count)
        await _push_gem_state()
        return True
    log.warning("OwO bot took too long to respond to 'winv'.")
    return False



async def check_cash(channel: discord.TextChannel) -> int | None:
    """Send 'w cash', parse the cowoncy balance from the response, and
    surface it to the dashboard via shared_state.

    Returns parsed balance (int) on success or None on timeout/parse failure.
    """
    log.info("Checking cash balance (w cash)...")
    cash_listener = asyncio.ensure_future(wait_for_owo(channel, "cowoncy"))
    sent = False
    try:
        await send(channel, "w cash")
        sent = True
    finally:
        if not sent:
            cash_listener.cancel()
    cash_response = await cash_listener

    if cash_response is None:
        log.warning("No response to 'w cash'.")
        return None

    content = cash_response.content
    m = re.search(r"<:cowoncy:\d+>\s*\*\*\|\s*(.+?)\*\*,\s*you currently have\s*\*\*__([\d,]+)__\s*cowoncy!\*\*", content, re.IGNORECASE)
    if not m:
        log.warning("Could not parse cowoncy from w cash response: %r", content)
        return None

    balance = int(m.group(2).replace(",", ""))
    log.info("💰 Cash balance: %d cowoncy", balance)
    await shared_state.update(
        cash_balance=balance,
        last_cash_check=time.monotonic(),
    )
    await shared_state.add_event(
        shared_state.EventKind.CASH,
        f"💰 Cash balance: {balance:,} cowoncy",
        shared_state.EventPriority.OK,
        {"balance": balance},
    )
    await shared_state.cash_history_append(balance)
    with contextlib.suppress(Exception):
        analytics.record_cash(balance)
    return balance



async def zoo_sell_all(channel: discord.TextChannel) -> int:
    """Send 'w sell all', parse the total cowoncy gained from the response,
    update shared_state, and return the gained amount (0 on failure).

    OWO's 'sell all' sells every duplicate/regular animal in your zoo and
    replies with a single text message summarising the cowoncy gained, e.g.:
        "You sold ... for **12,345** cowoncy!"
    We look for the number right before 'cowoncy' (same pattern as cash check).
    """
    log.info("🦁 Selling all zoo animals (w sell all)...")
    sell_listener = asyncio.ensure_future(wait_for_owo(channel, "sold"))
    sent = False
    try:
        await send(channel, "w sell all")
        sent = True
    finally:
        if not sent:
            sell_listener.cancel()
    sell_response = await sell_listener

    if sell_response is None:
        fallback_listener = asyncio.ensure_future(wait_for_owo(channel, "sell", timeout=3.0))
        sell_response = await fallback_listener

    if sell_response is None:
        log.warning("No response to 'w sell all'.")
        await shared_state.add_event(shared_state.EventKind.ZOO, "⚠️ Zoo sell: no response from OWO", shared_state.EventPriority.WARN)
        return 0

    content = sell_response.content
    m = re.search(r"for\s+\**([\d,]+)\**\s+cowoncy", content, re.IGNORECASE)
    if not m:
        m = re.search(r"([\d,]+)\s+cowoncy", content, re.IGNORECASE)

    gained = int(m.group(1).replace(",", "")) if m else 0
    if gained:
        log.info("🦁 Zoo sell earned %d cowoncy.", gained)
        await shared_state.add_event(
            shared_state.EventKind.ZOO,
            f"🦁 Zoo sell: +{gained:,} cowoncy",
            shared_state.EventPriority.OK,
            {"gained": gained},
        )
        state = shared_state.get_state_sync()
        if state.cash_balance is not None:
            await shared_state.cash_history_append(state.cash_balance + gained)
    else:
        log.warning("Could not parse zoo sell earnings from: %r", content)
        await shared_state.add_event(
            shared_state.EventKind.ZOO,
            f"🦁 Zoo sell: response unparsed — {content[:80]!r}",
            shared_state.EventPriority.WARN,
        )

    state_cash = shared_state.get_state_sync()
    new_total = state_cash.zoo_sold_total + gained
    await shared_state.update(
        last_zoo_sell_cowoncy=gained,
        zoo_sold_total=new_total,
    )
    return gained



FLOOTBOX_ITEM_NAME = "flootbox"

async def use_flootboxes(channel: discord.TextChannel):
    """Use all flootboxes in inventory one by one, with CYCLE_GAPS_MS delay between each,
    then refresh inventory so new gems are reflected in the cache."""
    floot = inventory_cache.get(FLOOTBOX_ITEM_NAME)
    if not floot or floot["quantity"] <= 0:
        return

    count = floot["quantity"]
    item_id = floot["id"]
    log.info("🌟 Found %d flootbox(es) (ID: %d) — using them one by one.", count, item_id)

    for i in range(count):
        log.info("🌟 Using flootbox %d/%d (ID: %d)...", i + 1, count, item_id)
        await asyncio.sleep(jitter(random.uniform(800, 1500)))
        await send(channel, f"w use {item_id}")

        if FLOOTBOX_ITEM_NAME in inventory_cache:
            inventory_cache[FLOOTBOX_ITEM_NAME]["quantity"] -= 1
            if inventory_cache[FLOOTBOX_ITEM_NAME]["quantity"] <= 0:
                del inventory_cache[FLOOTBOX_ITEM_NAME]

        if i < count - 1:
            gap = jitter(pick(config.get("hunting.cycle_gaps_ms") or CYCLE_GAPS_MS))
            log.info("  Waiting %.2fs before next flootbox...", gap)
            await asyncio.sleep(gap)

    log.info("🌟 All flootboxes used — refreshing inventory for new gems.")
    await asyncio.sleep(jitter(random.uniform(1500, 9000)))
    await check_inventory(channel)


async def open_lootboxes_if_any(channel: discord.TextChannel):
    """Open all lootboxes in inventory if any are present, then refresh inventory.

    Fires regardless of gem/hunt state so lootboxes never sit unopened. Safe
    to call every cycle: returns immediately when no lootboxes are cached."""
    lootbox_name = config.get("inventory.lootbox_item_name") or LOOTBOX_ITEM_NAME
    if not config.get("inventory.auto_open_lootboxes", True):
        return
    lb = inventory_cache.get(lootbox_name)
    if not lb or lb["quantity"] <= 0:
        return

    log.info("🎁 Opening all lootboxes in inventory (%d)...", lb["quantity"])
    await asyncio.sleep(jitter(5000))
    await send(channel, "wlb all")

    await asyncio.sleep(jitter(14000))

    await check_inventory(channel)

    await use_flootboxes(channel)


def parse_wcl_ocr_items(ocr_text: str) -> list[tuple[str, int, int, bool]]:
    """
    Parse WCL OCR text into a list of (label, current, total, done).
    Expects alternating lines: task name then X/Y progress.
    """
    items = []
    lines = [line.strip() for line in ocr_text.strip().splitlines() if line.strip()]
    i = 0
    while i < len(lines):
        same = re.match(r"^(.+?)\s+(\d{1,7})\s*/\s*(\d{1,7})$", lines[i])
        if same and not re.fullmatch(r"\d+\s*/\s*\d+", lines[i]):
            label = same.group(1).strip()
            current, total = int(same.group(2)), int(same.group(3))
            items.append((label, current, total, current >= total))
            i += 1
            continue
        if i + 1 < len(lines):
            m = re.match(r"(\d{1,7})\s*/\s*(\d{1,7})", lines[i + 1])
            if m:
                label = lines[i]
                current, total = int(m.group(1)), int(m.group(2))
                items.append((label, current, total, current >= total))
                i += 2
                continue
        i += 1
    return items



async def wait_for_owo_embed(channel, timeout=10.0, contains="") -> discord.Message | None:
    """Wait for an OWO bot message that contains at least one embed."""
    def _matches(message):
        if (
            message.author.id == OWO_BOT_ID
            and message.channel.id == channel.id
            and message.embeds
        ):
            embed = message.embeds[0]
            searchable = " ".join(filter(None, [
                embed.description,
                *(f.name for f in embed.fields),
                *(f.value for f in embed.fields),
            ]))
            if contains.lower() in searchable.lower():
                return True, message
        return False, None

    return await _drain_queue_for_match(timeout, _matches, "wait_for_owo_embed")


_topgg_vote_task: asyncio.Task | None = None


def schedule_topgg_vote(bot) -> bool:
    """Start one background top.gg vote when no vote task runs.

    Return True when the task starts. The hunt loop never waits for
    the vote. A running task blocks later schedules.
    """
    global _topgg_vote_task
    if _topgg_vote_task is not None and not _topgg_vote_task.done():
        return False
    _topgg_vote_task = asyncio.create_task(run_topgg_vote(bot))
    return True


async def _maybe_schedule_topgg_vote(bot) -> None:
    """Schedule a background vote when the checklist vote task is open."""
    if not config.get("checklist.vote_enabled", True):
        return
    log.info("Vote open in checklist — voting on top.gg in the background.")
    await asyncio.sleep(jitter(random.uniform(1000, 2500)))
    schedule_topgg_vote(bot)


async def run_topgg_vote(bot) -> bool:
    """Vote for OwO on top.gg through the voter service.

    Return True when top.gg records a vote or records a cooldown.
    The service owns settings, shared state, and the timeline event.
    """
    token = getattr(bot, "token", None) or TOKEN
    if not token:
        log.warning("top.gg vote skipped. No Discord token is configured.")
        return False
    from cogs import topggvote

    result = await topggvote.run_vote_once(token, source="checklist")
    return result.ok


async def check_checklist(channel: discord.TextChannel, bot=None):
    import time as _time
    if not config.get("checklist.enabled"):
        return None, None, 0, 0, 0, 0
    log.info("Running checklist (wcl)...")
    wcl_listener = asyncio.ensure_future(wait_for_wcl_response(bot, channel, timeout=12.0))
    sent = False
    try:
        await send(channel, "wcl")
        sent = True
    finally:
        if not sent:
            wcl_listener.cancel()
    await asyncio.sleep(jitter(1500))

    wcl_msg, raw_data = await wcl_listener

    if wcl_msg is None:
        log.warning("No wcl response received.")
        return None, None, 0, 0, 0, 0

    checklist_push: list[dict] = []
    ocr_items: list[tuple[str, int, int, bool]] = []
    if raw_data is not None and bot is not None and hasattr(bot, "session"):
        img_url = _find_checklist_image_url(raw_data.get("components", []))
        if img_url:
            log.info("OCR: parsing checklist-rows image...")
            ocr_text = await ocr_image_url(bot.session, img_url)
            if ocr_text:
                log.info("── WCL OCR Result ──\n%s\n────────────────────", ocr_text)
                print(f"\n[WCL OCR]\n{ocr_text}\n[/WCL OCR]\n", flush=True)
                ocr_items = parse_wcl_ocr_items(ocr_text)
                checklist_push = [
                    {
                        "label": str(label),
                        "current": current,
                        "total": total,
                        "done": bool(done),
                    }
                    for label, current, total, done in ocr_items
                ]
                log.info("── WCL Status ──")
                for label, current, total, done in ocr_items:
                    status = "✅ Done" if done else f"❌ Not Done ({current}/{total})"
                    log.info("  %s: %s", label, status)
            else:
                log.warning("OCR returned empty result for checklist image.")
        else:
            log.warning("No checklist-rows image URL found in components.")

    wcl_reset_secs = None
    lootboxes_in_wcl = 0
    crates_in_wcl = 0
    lootboxes_already = 0
    crates_already = 0
    for label, current, _total, _done in ocr_items:
        if "lootbox" in label.lower():
            lootboxes_already = current
        elif "crate" in label.lower():
            crates_already = current

    if raw_data is not None:
        all_text = " ".join(_collect_component_texts(raw_data.get("components", [])))

        ts_m = re.search(r"reset[^<]{0,80}?<t:(\d+):[^>]+>", all_text, re.IGNORECASE)
        if not ts_m:
            ts_m = re.search(r"<t:(\d+):[^>]+>[^<]{0,80}?reset", all_text, re.IGNORECASE)
        if ts_m:
            wcl_reset_secs = max(0, int(ts_m.group(1)) - int(_time.time()))
            log.info("WCL resets in %dh %dm %ds",
                     wcl_reset_secs // 3600, (wcl_reset_secs % 3600) // 60, wcl_reset_secs % 60)

        lb_m = re.search(r"(\d+)\s+lootbox", all_text, re.IGNORECASE)
        lootboxes_in_wcl = int(lb_m.group(1)) if lb_m else 0
        if lootboxes_in_wcl == 0:
            for label, _current, total, _done in ocr_items:
                if "lootbox" in label.lower():
                    lootboxes_in_wcl = total
                    break
        if lootboxes_in_wcl:
            log.info("Lootboxes available in WCL: %d", lootboxes_in_wcl)

        crate_m = re.search(r"(\d+)\s+weapon\s+crate", all_text, re.IGNORECASE)
        crates_in_wcl = int(crate_m.group(1)) if crate_m else 0
        if crates_in_wcl == 0:
            for label, _current, total, _done in ocr_items:
                if "crate" in label.lower():
                    crates_in_wcl = total
                    break
        if crates_in_wcl:
            log.info("Weapon crates available in WCL: %d", crates_in_wcl)

    elif wcl_msg.embeds:
        embed = wcl_msg.embeds[0]
        desc = embed.description or ""
        log.info("wcl embed:\n%s", desc)
        wcl_reset_secs = parse_wcl_reset_seconds(embed)
        wcl_full = desc + " ".join(f.value for f in embed.fields)
        lb_m = re.search(r"(\d+)\s+lootbox", wcl_full, re.IGNORECASE)
        lootboxes_in_wcl = int(lb_m.group(1)) if lb_m else 0
        crate_m = re.search(r"(\d+)\s+weapon\s+crate", wcl_full, re.IGNORECASE)
        crates_in_wcl = int(crate_m.group(1)) if crate_m else 0
        for raw_line in desc.splitlines():
            line_text = raw_line.strip()
            if not line_text:
                continue
            lower_line = line_text.lower()
            if "reset" in lower_line:
                continue
            if "checklist" in lower_line:
                continue
            done_flag = "⬛" not in line_text
            label_text = line_text.lstrip("⬛✅☐ ").strip()
            if not label_text:
                continue
            frac_matches = list(re.finditer(r"(\d+)\s*/\s*(\d+)", label_text))
            frac_m = frac_matches[-1] if frac_matches else None
            if frac_m is not None:
                cur_value = int(frac_m.group(1))
                tot_value = int(frac_m.group(2))
            else:
                cur_value = None
                tot_value = None
            checklist_push.append(
                {
                    "label": label_text,
                    "current": cur_value,
                    "total": tot_value,
                    "done": done_flag,
                }
            )
        if wcl_reset_secs:
            log.info("WCL resets in %dh %dm %ds — lootboxes: %d, crates: %d",
                     wcl_reset_secs // 3600, (wcl_reset_secs % 3600) // 60,
                     wcl_reset_secs % 60, lootboxes_in_wcl, crates_in_wcl)

    claimed_something = False
    if wcl_msg.embeds:
        embed = wcl_msg.embeds[0]
        desc = embed.description or ""

        if not checklist_push:
            for raw_line in desc.splitlines():
                line_text = raw_line.strip()
                if not line_text:
                    continue
                lower_line = line_text.lower()
                if "reset" in lower_line:
                    continue
                if "checklist" in lower_line:
                    continue
                done_flag = "⬛" not in line_text
                label_text = line_text.lstrip("⬛✅☐ ").strip()
                if not label_text:
                    continue
                frac_matches = list(re.finditer(r"(\d+)\s*/\s*(\d+)", label_text))
                frac_m = frac_matches[-1] if frac_matches else None
                if frac_m is not None:
                    cur_value = int(frac_m.group(1))
                    tot_value = int(frac_m.group(2))
                else:
                    cur_value = None
                    tot_value = None
                checklist_push.append(
                    {
                        "label": label_text,
                        "current": cur_value,
                        "total": tot_value,
                        "done": done_flag,
                    }
                )

        if "⬛" in desc and "claim your daily!" in desc.lower():
            log.info("Daily not claimed — sending 'w daily'")
            await asyncio.sleep(jitter(random.uniform(1000, 2500)))
            await send_chat(channel, "w daily")
            await asyncio.sleep(jitter(random.uniform(1500, 3000)))
            claimed_something = True

        if "⬛" in desc and "claim a quest!" in desc.lower():
            log.info("Quest claimable — sending 'wq'")
            await asyncio.sleep(jitter(random.uniform(1000, 2000)))
            await send_chat(channel, "wq")
            await asyncio.sleep(jitter(random.uniform(1500, 3000)))
            claimed_something = True

        if "⬛" in desc and "a cookie" in desc.lower():
            log.info("Cookie sendable — sending cookie")
            await asyncio.sleep(jitter(random.uniform(1000, 2000)))
            await send_chat(channel, "w cookie 1221080840411549708")
            await asyncio.sleep(jitter(random.uniform(1500, 3000)))
            claimed_something = True

        vote_line_open = any(
            "⬛" in line and "vote" in line.lower()
            for line in desc.splitlines()
        )
        if vote_line_open:
            await _maybe_schedule_topgg_vote(bot)

        if claimed_something:
            wcl_msg2 = await wait_for_owo_embed(channel, timeout=10.0, contains="checklist")
            if wcl_msg2 and wcl_msg2.embeds:
                refreshed_secs = parse_wcl_reset_seconds(wcl_msg2.embeds[0])
                if refreshed_secs:
                    wcl_reset_secs = refreshed_secs

    elif raw_data is not None:
        vote_pending = any(
            "vote" in label.lower() and not done
            for label, _current, _total, done in ocr_items
        )
        if vote_pending:
            await _maybe_schedule_topgg_vote(bot)

        claim_clicked = False
        claim_btn = _find_checklist_claim_button(raw_data.get("components", []))
        if config.get("checklist.claim_rewards") and claim_btn and not claim_btn.get("disabled", False):
            log.info("WCL 'Claim Rewards' button enabled — clicking it.")
            await asyncio.sleep(jitter(random.uniform(1000, 2500)))
            claim_clicked = await click_checklist_claim(bot, channel, wcl_msg)
            log.info("WCL claim button click result: %s", claim_clicked)
            await asyncio.sleep(jitter(random.uniform(1500, 3000)))

        for label, _current, _total, done in ocr_items:
            if done:
                continue
            label_lower = label.lower()
            if "daily" in label_lower:
                if claim_clicked:
                    log.info("Daily already claimed via checklist button — skipping 'w daily'.")
                    continue
                log.info("Daily not claimed — sending 'w daily'")
                await asyncio.sleep(jitter(random.uniform(1000, 2500)))
                await send_chat(channel, "w daily")
                await asyncio.sleep(jitter(random.uniform(1500, 3000)))
            elif "cookie" in label_lower:
                log.info("Cookie sendable — sending 'w cookie ...'")
                await asyncio.sleep(jitter(random.uniform(1000, 2000)))
                await send_chat(channel, "w cookie 1221080840411549708")
                await asyncio.sleep(jitter(random.uniform(1500, 3000)))
            elif "quest" in label_lower:
                log.info("Quest claimable — sending 'wq'")
                await asyncio.sleep(jitter(random.uniform(1000, 2000)))
                await send_chat(channel, "wq")
                await asyncio.sleep(jitter(random.uniform(1500, 3000)))

    wcl_checked_at = asyncio.get_event_loop().time()
    if wcl_msg is not None:
        await shared_state.update(checklist_items=checklist_push)
    return wcl_reset_secs, wcl_checked_at, lootboxes_in_wcl, crates_in_wcl, lootboxes_already, crates_already


async def maybe_extra(channel: discord.TextChannel):
    if not config.get("hunting.extra_commands_enabled"):
        return
    for cmd, prob in (config.get("hunting.extra_commands") or EXTRA_CMDS):
        if random.random() < prob:
            await asyncio.sleep(jitter(random.uniform(1000, 2000)))
            target = send_chat if should_type_for(cmd) else send
            await target(channel, cmd)
            await asyncio.sleep(jitter(random.uniform(1000, 6000)))
            break


boss_battle_queue: asyncio.Queue = asyncio.Queue()
boss_ticket_queue: asyncio.Queue = asyncio.Queue()


class Bot(commands.Bot):
    def __init__(self, *args, **kwargs):
        self.site = kwargs.pop("site", None)
        super().__init__(*args, command_prefix=config.get("general.command_prefix", "!"), **kwargs)
        self._ready_setup_done = False
        self._loop_task = None
        self.session = None
        self.autohunt_task = None
        self.event_check_task = None
        self.crate_opener_task = None
        self.captcha_reminder_task = None
        self.captcha_dm_channel = None
        self.captcha_kill_task = None
        self.captcha_resume_task = None
        self.captcha_balance_task = None
        self.captcha_solver_used = ""
        self.captcha_last_confidence = None
        self._yescaptcha_client = None
        self._yescaptcha_key = ""
        self.token = TOKEN
        self.random = random
        self.command_handler_status = {"captcha": False}
        self.owo_bot_id = OWO_BOT_ID
        self.settings_dict = {
            "bossBattle": {
                "enabled": True,
                "joinChancePercent": 100,
                "channelId": BOSS_CHANNEL_ID,
                "joinAllGuilds": {
                    "enabled": False,
                    "guildIdsToIgnore": []
                }
            }
        }
        class CM:
            def __init__(self, channel_id):
                self.id = channel_id
        self.cm = CM(CHANNEL_ID)
        self.local_headers = {
            'Authorization': self.token,
            'Content-Type': 'application/json'
        }

    _raw_message_cache: ClassVar[collections.OrderedDict] = collections.OrderedDict()

    async def on_socket_raw_receive(self, msg):
        """Cache raw MESSAGE_CREATE/UPDATE payloads so !details can read components_v2."""
        try:
            if isinstance(msg, str):
                data = json.loads(msg)
            elif isinstance(msg, bytes):
                import zlib
                data = json.loads(zlib.decompress(msg, 15))
            else:
                return
            if data.get("op") != 0 or data.get("t") not in ("MESSAGE_CREATE", "MESSAGE_UPDATE"):
                return
            d = data.get("d", {})
            mid = d.get("id")
            if mid:
                if mid in self._raw_message_cache:
                    self._raw_message_cache[mid] = d
                    move = getattr(self._raw_message_cache, "move_to_end", None)
                    if move is not None:
                        move(mid)
                    else:
                        self._raw_message_cache[mid] = self._raw_message_cache.pop(mid)
                else:
                    if len(self._raw_message_cache) >= 200:
                        del self._raw_message_cache[next(iter(self._raw_message_cache))]
                    self._raw_message_cache[mid] = d
        except Exception as exc:
            log.debug("raw socket parse failed: %s", exc)

    async def on_message(self, message):
        _enqueue_message_nowait(message)

        if message.author.id == OWO_BOT_ID:
            content = message.content.lower()

            if config.get("safety.human_verification_tripwire", True) and not CAPTCHA_HOLD:
                raw = self._raw_message_cache.get(str(message.id)) or {}
                labels = captcha_feature.button_labels_from_components(raw.get("components"))
                kind_hint = captcha_feature.classify_captcha(
                    message.content,
                    bool(captcha_image_url_from_message(message)),
                    labels,
                )
                legacy = "human" in content and "link" in content
                is_dm = isinstance(message.channel, discord.DMChannel)
                mentioned = is_dm or (
                    self.user is not None and self.user in (message.mentions or [])
                )
                if legacy or (kind_hint and mentioned):
                    await self.handle_human_check(message, kind_hint=kind_hint)

            if (
                isinstance(message.channel, discord.DMChannel)
                and shared_state.get_state_sync().captcha_detected
            ):
                if "👍" in message.content or "verified that you are human" in content:
                    await self.resume_captcha(proof=True)
                    log.info("Captcha resumed from OwO verification.")
                elif "wrong verification" in content:
                    state = shared_state.get_state_sync()
                    await shared_state.update(
                        captcha_wrong_answers=state.captcha_wrong_answers + 1
                    )
                    with contextlib.suppress(Exception):
                        analytics.record_captcha(
                            str(state.captcha_kind or "unknown"),
                            self.captcha_solver_used or "manual",
                            "wrong",
                        )
                    await shared_state.add_event(
                        shared_state.EventKind.CAPTCHA,
                        "Captcha answer was wrong. The bot stays paused.",
                        shared_state.EventPriority.WARN,
                    )
                    log.warning("OwO rejected the last captcha answer.")

            if re.search(r"\*{0,2}\|\*{0,2}\s*`\[\d+/10\]`", message.content):
                global star_gems_mode
                if not star_gems_mode:
                    star_gems_mode = True
                    log.info("🌟 Star gems mode ACTIVATED (event pattern detected)!")

        if (
            message.channel.id == event_channel_id()
            and message.content
            and is_event_announcement(message.content)
        ):
            await apply_event_announcement(message.content)

        if message.content.startswith("!details "):
            try:
                msg_id_str = message.content.split()[1]
                msg_id = int(msg_id_str)
                target_message = await message.channel.fetch_message(msg_id)

                COMP_TYPES = {
                    1: "ActionRow", 2: "Button", 3: "StringSelect", 4: "TextInput",
                    9: "Section", 10: "TextDisplay", 11: "Thumbnail", 12: "MediaGallery",
                    13: "File", 14: "Separator", 17: "Container",
                }

                def fmt_component(comp, depth=0):
                    pad = "  " * depth
                    t = comp.get("type")
                    name = COMP_TYPES.get(t, f"type={t}")
                    parts = [f"{pad}[{name}]"]
                    if comp.get("content"):
                        text = comp["content"].replace("-# ", "").strip()
                        parts.append(f"{pad}  text: {text!r}")
                    if comp.get("label"):
                        parts.append(f"{pad}  label: {comp['label']!r}  custom_id: {comp.get('custom_id')!r}  disabled: {comp.get('disabled', False)}")
                    elif comp.get("custom_id"):
                        parts.append(f"{pad}  custom_id: {comp['custom_id']!r}  disabled: {comp.get('disabled', False)}")
                    if comp.get("placeholder"):
                        parts.append(f"{pad}  placeholder: {comp['placeholder']!r}")
                    if comp.get("options"):
                        parts.extend(
                            f"{pad}    option: {opt.get('label')!r} (value: {opt.get('value')!r})"
                            for opt in comp["options"]
                        )
                    if comp.get("accessory"):
                        parts.append(f"{pad}  accessory → custom_id: {comp['accessory'].get('custom_id')!r}")
                    if comp.get("items"):
                        for item in comp["items"]:
                            url = item.get("media", {}).get("url", "")
                            parts.append(f"{pad}  media: {url}")
                    for child in comp.get("components", []):
                        parts.extend(fmt_component(child, depth + 1))
                    return parts

                raw = self._raw_message_cache.get(msg_id_str)
                lines = []
                lines.append(f"{'─'*50}")
                lines.append(f"  {target_message.author}  |  #{target_message.channel}  |  {target_message.created_at.strftime('%Y-%m-%d %H:%M:%S UTC')}")
                lines.append(f"  flags={target_message.flags.value}  type={target_message.type}")

                if target_message.content:
                    lines.append(f"\n  content: {target_message.content!r}")

                if target_message.embeds:
                    lines.append(f"\n  embeds ({len(target_message.embeds)}):")
                    for _i, e in enumerate(target_message.embeds, 1):
                        if e.title:
                            lines.append(f"    title: {e.title}")
                        if e.description:
                            lines.append(f"    desc:  {e.description}")
                        lines.extend(f"    [{f.name}]: {f.value}" for f in e.fields)
                        if e.footer and e.footer.text:
                            lines.append(f"    footer: {e.footer.text}")

                if raw:
                    comps = raw.get("components", [])
                    if comps:
                        lines.append(f"\n  components_v2 ({len(comps)} top-level):")
                        for comp in comps:
                            lines.extend(fmt_component(comp, depth=2))
                else:
                    lines.append("\n  [!] not in raw cache — run !details again after seeing the message live")

                lines.append(f"{'─'*50}")
                log.info("\n%s", "\n".join(lines))
                await send(message.channel, f"✅ Details for `{msg_id}` → console")

            except (ValueError, IndexError):
                await send(message.channel, "Usage: !details <message_id>")
            except discord.NotFound:
                await send(message.channel, "Message not found.")
            except discord.Forbidden:
                await send(message.channel, "No permission to access that message.")
            except Exception as e:
                log.error("Error in !details: %s", e)
                await send(message.channel, "Error — check console.")


    async def _apply_captcha_hold(
        self, *, kind, image_url, letter_count, dm_channel, detected_at, restored=False
    ):
        """Pause every send path for one human check episode."""
        expire_secs = int(config.get("captcha.panel_expire_secs", 600) or 600)
        panel_on = bool(config.get("captcha.panel_enabled", True))

        global CAPTCHA_HOLD
        CAPTCHA_HOLD = True
        pending_resume = getattr(self, "captcha_resume_task", None)
        if pending_resume is not None and not pending_resume.done():
            pending_resume.cancel()
            self.captcha_resume_task = None
        await shared_state.update(
            captcha_detected=True,
            captcha_panel_enabled=panel_on,
            captcha_kind=kind,
            captcha_image_url=image_url if panel_on else "",
            captcha_letter_count=letter_count if panel_on else 0,
            captcha_answers_tried=0,
            captcha_detected_at=detected_at,
            captcha_last_reminder_at=None,
            captcha_resume_at=detected_at + expire_secs if panel_on else None,
            captcha_solver_used="",
            captcha_wrong_answers=0,
            captcha_hcaptcha_sitekey=(
                captcha_feature.HCAPTCHA_SITEKEY if kind == "hcaptcha" else ""
            ),
            humanizer_state="paused",
        )
        self.captcha_dm_channel = dm_channel
        self.captcha_solver_used = ""
        self.captcha_last_confidence = None
        self.command_handler_status["captcha"] = True
        if not restored:
            _write_captcha_pending(
                {
                    "kind": kind,
                    "image_url": image_url,
                    "letter_count": letter_count,
                    "detected_at": detected_at,
                }
            )
            with contextlib.suppress(Exception):
                analytics.record_captcha(kind, "detect", "detected")
        log.warning("Human verification detected. Captcha kind: %s.", kind)
        await shared_state.add_event(
            shared_state.EventKind.CAPTCHA,
            "⚠️ Human verification detected — bot paused",
            shared_state.EventPriority.WARN,
            {"kind": kind, "letter_count": letter_count},
        )
        self._alert_captcha_async("on_captcha", kind=kind)
        self._start_captcha_kill_timer(detected_at, restored=restored)

    async def handle_human_check(self, message, kind_hint=""):
        """Hold the bot, alert the owner, and try the matching solver."""
        if CAPTCHA_HOLD:
            log.debug("Human check seen again during a hold. The bot ignores it.")
            return
        image_url = captcha_image_url_from_message(message)
        expected_count = captcha_letter_count_from_text(message.content)
        kind = kind_hint or captcha_feature.classify_captcha(
            message.content, bool(image_url), []
        ) or "letterword"
        await self._apply_captcha_hold(
            kind=kind,
            image_url=image_url,
            letter_count=expected_count,
            dm_channel=message.channel,
            detected_at=time.time(),
        )

        if kind == "hcaptcha":
            if config.get("captcha.hcaptcha_enabled", False):
                await self._auto_solve_hcaptcha()
        elif config.get("captcha.letterword_enabled", False):
            await self._auto_solve_letterword(message, image_url, expected_count)

        log.info("Captcha hold is active. The bot resumes only after OwO verification.")

    def _alert_captcha_async(self, event, kind=""):
        """Send one captcha alert without blocking the hold."""

        def _done(task):
            with contextlib.suppress(asyncio.CancelledError, Exception):
                if not task.cancelled() and task.exception() is not None:
                    log.debug("Captcha alert task failed.")

        task = asyncio.ensure_future(self._send_captcha_alert(event, kind=kind))
        task.add_done_callback(_done)

    async def _send_captcha_alert(self, event, kind=""):
        """Post one templated captcha alert. The function never raises."""
        try:
            if not config.get("captcha.alerts_enabled", True) or self.session is None:
                return
            env_name = config.get("captcha.webhook_env") or "CAPTCHA_WEBHOOK_URL"
            url = os.getenv(env_name, "")
            if not captcha_feature.valid_webhook_url(url):
                return
            state = shared_state.get_state_sync()
            payload = captcha_feature.build_alert_payload(
                event,
                account=_self_account_name(),
                username=str(self.user) if self.user else "",
                user_id=str(self.user.id) if self.user else "",
                kind=kind or str(state.captcha_kind or ""),
                ping_user_id=str(config.get("captcha.alert_ping_user_id") or ""),
                jump_url=captcha_feature.OWOBOT_CAPTCHA_URL,
            )
            if payload:
                await captcha_feature.send_alert(self.session, url, payload)
        except Exception as exc:
            log.debug("Captcha alert skipped: %s", type(exc).__name__)

    def _start_captcha_kill_timer(self, detected_at, restored=False):
        """Stop the process if the hold stays unresolved past the deadline."""
        if self.captcha_kill_task is not None and not self.captcha_kill_task.done():
            self.captcha_kill_task.cancel()
            self.captcha_kill_task = None
        if not config.get("safety.exit_on_captcha", True):
            log.info("Exit on human check is off. The bot holds until solved.")
            return
        try:
            secs = int(config.get("captcha.kill_after_secs", 590) or 0)
        except (TypeError, ValueError):
            secs = 590
        if secs <= 0:
            log.info("Captcha kill timer is off. The bot holds until solved.")
            return
        remaining = float(secs) if restored else max(0.0, detected_at + secs - time.time())
        self.captcha_kill_task = asyncio.ensure_future(
            self._captcha_kill_timer(remaining, detected_at)
        )

    async def _captcha_kill_timer(self, remaining, detected_at):
        """Exit the process when one hold exceeds its deadline."""
        try:
            await asyncio.sleep(remaining)
        except asyncio.CancelledError:
            return
        state = shared_state.get_state_sync()
        if not state.captcha_detected or state.captcha_detected_at != detected_at:
            return
        log.error("Captcha stayed unresolved past the deadline. Stopping the bot.")
        with contextlib.suppress(Exception):
            analytics.record_captcha(
                str(state.captcha_kind or "unknown"),
                self.captcha_solver_used or "auto",
                "timeout",
            )
            analytics.flush()
        await self._send_captcha_alert("on_captcha_solve_fail", kind=str(state.captcha_kind or ""))
        sys.stdout.flush()
        os._exit(0)

    async def _auto_solve_letterword(self, message, image_url, expected_count):
        """Try the ONNX solver and send each valid answer to OwO."""
        if not image_url or self.session is None:
            log.warning("Auto solve skipped. No captcha image or HTTP session.")
            return

        attempts = int(config.get("captcha.max_retries", 2) or 0)
        model_path = config.get("captcha.model_path") or None
        for attempt in range(1, attempts + 1):
            try:
                async with self.session.get(image_url) as response:
                    if response.status != 200:
                        log.warning("Captcha image download failed (HTTP %d).", response.status)
                        return
                    image_bytes = await response.read()
            except Exception as e:
                log.warning("Captcha image download failed: %s", e)
                return

            try:
                result = await solve_letterword(
                    image_bytes,
                    expected_count,
                    model_path=model_path,
                    conf_threshold=float(
                        config.get("captcha.letterword_min_confidence", 0.3) or 0.3
                    ),
                    min_mean_conf=float(
                        config.get("captcha.letterword_mean_confidence", 0.5) or 0.5
                    ),
                )
            except Exception as e:
                log.warning("Captcha solver failed: %s", e)
                return

            answer = result.get("text") or ""
            if not result.get("ok") or not answer:
                log.warning(
                    "Captcha attempt %d/%d rejected: %s",
                    attempt, attempts, result.get("reason", "unknown"),
                )
                with contextlib.suppress(Exception):
                    analytics.record_captcha(
                        "letterword", "onnx", "rejected",
                        confidence=result.get("confidence"),
                    )
                return

            if await self._deliver_captcha_answer(
                message.channel, answer,
                solver="onnx", confidence=result.get("confidence"),
            ):
                log.info("Captcha answer sent by the auto solver.")
                return

        log.warning("Captcha auto solve failed after %d attempts.", attempts)

    async def _deliver_captcha_answer(self, channel, answer, solver="manual", confidence=None) -> bool:
        """Send one answer to OwO and count the attempt."""
        try:
            await channel.send(answer)
        except Exception as e:
            log.warning("Could not send the captcha answer: %s", e)
            return False
        self.captcha_solver_used = solver
        if confidence is not None:
            self.captcha_last_confidence = confidence
        state = shared_state.get_state_sync()
        await shared_state.update(
            captcha_answers_tried=state.captcha_answers_tried + 1,
            captcha_solver_used=solver,
            last_command_at=time.time(),
        )
        await shared_state.add_event(
            shared_state.EventKind.CAPTCHA,
            "Captcha answer sent",
            shared_state.EventPriority.INFO,
        )
        with contextlib.suppress(Exception):
            analytics.record_captcha(
                str(state.captcha_kind or "unknown"), solver, "sent",
                confidence=confidence,
            )
        return True

    def _yescaptcha(self):
        """Return the cached YesCaptcha client, or None without a key."""
        try:
            key = str(config.token("YESCAPTCHA_API_KEY") or "").strip()
        except Exception:
            key = ""
        if not key:
            return None
        if self._yescaptcha_client is None or self._yescaptcha_key != key:
            self._yescaptcha_client = captcha_feature.YesCaptchaClient(key)
            self._yescaptcha_key = key
        return self._yescaptcha_client

    async def _update_captcha_balance(self, balance):
        """Store one YesCaptcha balance in shared state. None keeps the old value."""
        if balance is None:
            return
        await shared_state.update(
            captcha_balance=int(balance),
            captcha_solves_left=max(0, int(balance) // captcha_feature.POINTS_PER_SOLVE),
            captcha_balance_checked_at=time.time(),
        )

    async def refresh_captcha_balance(self) -> dict:
        """Fetch the YesCaptcha balance now. The page calls this method."""
        client = self._yescaptcha()
        if client is None or self.session is None:
            return {"ok": False, "message": "YESCAPTCHA_API_KEY is not set."}
        balance = await client.get_balance(self.session)
        if balance is None:
            return {"ok": False, "message": "Balance check failed."}
        await self._update_captcha_balance(balance)
        return {
            "ok": True,
            "balance": int(balance),
            "solves_left": max(0, int(balance) // captcha_feature.POINTS_PER_SOLVE),
        }

    async def _auto_solve_hcaptcha(self):
        """Try the YesCaptcha solver for one owobot.com hCaptcha."""
        client = self._yescaptcha()
        if client is None or self.session is None:
            log.warning("hCaptcha solver skipped. No YesCaptcha key or HTTP session.")
            with contextlib.suppress(Exception):
                analytics.record_captcha("hcaptcha", "yescaptcha", "failed")
            return
        balance = await client.get_balance(self.session)
        await self._update_captcha_balance(balance)
        try:
            min_balance = int(config.get("captcha.hcaptcha_min_balance", 30) or 30)
        except (TypeError, ValueError):
            min_balance = 30
        if balance is not None and balance < min_balance:
            log.warning("YesCaptcha balance %s is below the minimum %s.", balance, min_balance)
            with contextlib.suppress(Exception):
                analytics.record_captcha("hcaptcha", "yescaptcha", "no_credits")
            await shared_state.add_event(
                shared_state.EventKind.CAPTCHA,
                "YesCaptcha balance is too low. Manual solve is required.",
                shared_state.EventPriority.WARN,
            )
            self._alert_captcha_async("on_captcha_no_credits", kind="hcaptcha")
            return
        try:
            retries = int(config.get("captcha.hcaptcha_retries", 3) or 3)
        except (TypeError, ValueError):
            retries = 3
        ok = await client.solve_owobot_captcha(
            dict(self.local_headers or {}),
            str(self.user.id) if self.user else "",
            retries=retries,
            min_balance=min_balance,
        )
        await self._update_captcha_balance(client.balance)
        if not ok:
            with contextlib.suppress(Exception):
                analytics.record_captcha("hcaptcha", "yescaptcha", "failed")
            await shared_state.add_event(
                shared_state.EventKind.CAPTCHA,
                "hCaptcha auto solve failed. Manual solve is required.",
                shared_state.EventPriority.WARN,
            )
            self._alert_captcha_async("on_captcha_solve_fail", kind="hcaptcha")
            return
        self.captcha_solver_used = "yescaptcha"
        await shared_state.update(captcha_solver_used="yescaptcha")
        with contextlib.suppress(Exception):
            analytics.record_captcha("hcaptcha", "yescaptcha", "submitted")
        await shared_state.add_event(
            shared_state.EventKind.CAPTCHA,
            "hCaptcha token accepted. Waiting for OwO verification.",
            shared_state.EventPriority.INFO,
        )

    async def submit_captcha_hcaptcha_token(self, token: str) -> dict:
        """Verify one manual hCaptcha token from the passthrough widget."""
        text = str(token or "").strip()
        if not text:
            return {"ok": False, "message": "Token is empty."}
        if len(text) > 4000:
            return {"ok": False, "message": "Token is too long."}
        state = shared_state.get_state_sync()
        if not state.captcha_detected:
            return {"ok": False, "message": "No captcha is active."}
        if state.captcha_kind != "hcaptcha":
            return {"ok": False, "message": "The active captcha is not an hCaptcha."}
        if not config.get("captcha.passthrough_enabled", True):
            return {"ok": False, "message": "Manual passthrough is off."}
        client = self._yescaptcha() or captcha_feature.YesCaptchaClient("")
        ok = await client.verify_token(
            dict(self.local_headers or {}),
            str(self.user.id) if self.user else "",
            text,
        )
        await self._update_captcha_balance(client.balance)
        if not ok:
            with contextlib.suppress(Exception):
                analytics.record_captcha("hcaptcha", "manual", "failed")
            return {"ok": False, "message": "owobot.com rejected the token."}
        self.captcha_solver_used = "manual"
        await shared_state.update(captcha_solver_used="manual")
        with contextlib.suppress(Exception):
            analytics.record_captcha("hcaptcha", "manual", "submitted")
        await shared_state.add_event(
            shared_state.EventKind.CAPTCHA,
            "Manual hCaptcha token accepted. Waiting for OwO verification.",
            shared_state.EventPriority.INFO,
        )
        return {"ok": True, "message": "Token accepted. Waiting for OwO verification."}

    async def submit_captcha_answer(self, answer: str) -> dict:
        """Send a manually supplied answer to the active captcha DM."""
        text = str(answer or "").strip()
        if not text:
            return {"ok": False, "message": "Answer is empty."}
        if len(text) > 100:
            return {"ok": False, "message": "Answer is too long."}

        state = shared_state.get_state_sync()
        if not state.captcha_detected:
            return {"ok": False, "message": "No captcha is active."}
        if not config.get("captcha.passthrough_enabled", True):
            return {"ok": False, "message": "Manual passthrough is off."}
        if state.captcha_kind == "letterword" and not re.fullmatch(r"[a-zA-Z]+", text):
            return {"ok": False, "message": "Use letters only."}

        channel = self.captcha_dm_channel
        if channel is None:
            return {"ok": False, "message": "No captcha DM is available."}
        if not await self._deliver_captcha_answer(channel, text, solver="manual"):
            return {"ok": False, "message": "Could not send the answer."}
        return {"ok": True, "message": "Answer sent."}

    async def resume_captcha(self, proof=False, force=False, _internal=False) -> dict:
        """Clear the captcha hold. The bot needs OwO proof or an admin force."""
        if not (proof or force):
            log.warning("Captcha resume refused. OwO has not verified this account.")
            await shared_state.add_event(
                shared_state.EventKind.CAPTCHA,
                "Resume refused. OwO has not verified this account.",
                shared_state.EventPriority.WARN,
            )
            return {"ok": False, "message": "Captcha is not verified. Solve it first."}
        if proof and not force and not _internal:
            try:
                delay = float(config.get("captcha.resume_delay_secs", 5.0) or 0)
            except (TypeError, ValueError):
                delay = 0.0
            if delay > 0:
                pending_resume = getattr(self, "captcha_resume_task", None)
                if pending_resume is not None and not pending_resume.done():
                    pending_resume.cancel()
                detected_at = shared_state.get_state_sync().captcha_detected_at
                self.captcha_resume_task = asyncio.ensure_future(
                    self._delayed_resume(detected_at, delay)
                )
                await shared_state.add_event(
                    shared_state.EventKind.CAPTCHA,
                    f"Captcha verified. Resuming in {delay:g}s.",
                    shared_state.EventPriority.INFO,
                )
                return {"ok": True, "delayed": True, "message": "Resume scheduled."}
        state = shared_state.get_state_sync()
        kind = str(state.captcha_kind or "unknown")
        solver = self.captcha_solver_used or str(state.captcha_solver_used or "manual")
        with contextlib.suppress(Exception):
            analytics.record_captcha(
                kind, solver, "solved" if proof else "resumed_unverified",
                confidence=self.captcha_last_confidence,
            )
        if self.captcha_kill_task is not None and not self.captcha_kill_task.done():
            self.captcha_kill_task.cancel()
            self.captcha_kill_task = None
        pending_resume = getattr(self, "captcha_resume_task", None)
        if pending_resume is not None and not pending_resume.done():
            if pending_resume is not asyncio.current_task():
                pending_resume.cancel()
            self.captcha_resume_task = None
        _clear_captcha_pending()
        global CAPTCHA_HOLD
        CAPTCHA_HOLD = False
        await shared_state.update(
            captcha_detected=False,
            captcha_image_url="",
            captcha_last_reminder_at=None,
            captcha_resume_at=None,
            captcha_solver_used="",
            captcha_wrong_answers=0,
            captcha_hcaptcha_sitekey="",
            humanizer_state="running",
            schedule_active=True,
        )
        self.captcha_dm_channel = None
        self.captcha_solver_used = ""
        self.captcha_last_confidence = None
        self.command_handler_status["captcha"] = False
        await shared_state.add_event(
            shared_state.EventKind.CAPTCHA,
            "✅ Captcha resolved — bot resumed",
            shared_state.EventPriority.OK,
        )
        if proof:
            self._alert_captcha_async("on_captcha_solve", kind=kind)
        return {"ok": True}

    async def _delayed_resume(self, detected_at, delay):
        """Clear the hold after the resume delay. A new episode cancels this."""
        try:
            await asyncio.sleep(float(delay))
        except asyncio.CancelledError:
            return
        state = shared_state.get_state_sync()
        if state.captcha_detected and state.captcha_detected_at == detected_at:
            await self.resume_captcha(proof=True, _internal=True)

    async def _refresh_captcha_balance_quiet(self):
        """Refresh the YesCaptcha balance at startup. The function never raises."""
        with contextlib.suppress(Exception):
            await self.refresh_captcha_balance()

    async def _restore_captcha_pending(self):
        """Restore one persisted hold after a process restart."""
        if CAPTCHA_HOLD and shared_state.get_state_sync().captcha_detected:
            return
        data = _read_captcha_pending()
        if not data:
            return
        try:
            detected_at = float(data.get("detected_at") or time.time())
            letter_count = int(data.get("letter_count") or 0)
        except (TypeError, ValueError):
            return
        kind = str(data.get("kind") or "letterword")
        dm_channel = self.captcha_dm_channel
        if dm_channel is None:
            with contextlib.suppress(Exception):
                owo_user = self.get_user(OWO_BOT_ID)
                if owo_user is not None:
                    dm_channel = getattr(owo_user, "dm_channel", None)
                    if dm_channel is None:
                        dm_channel = await owo_user.create_dm()
        await self._apply_captcha_hold(
            kind=kind,
            image_url=str(data.get("image_url") or ""),
            letter_count=letter_count,
            dm_channel=dm_channel,
            detected_at=detected_at,
            restored=True,
        )
        log.warning("Restored an unresolved captcha hold from before the restart.")

    async def _run_captcha_reminder_loop(self):
        """Remind the owner while a captcha stays unresolved."""
        while True:
            try:
                interval = max(1, int(config.get("captcha.remind_secs", 600) or 600))
            except (TypeError, ValueError):
                interval = 600
            await asyncio.sleep(interval)

            try:
                state = shared_state.get_state_sync()
                if not state.captcha_detected:
                    continue

                _expire_secs = int(config.get("captcha.panel_expire_secs", 600) or 600)
                if (
                    state.captcha_resume_at is not None
                    and time.time() >= state.captcha_resume_at
                    and state.captcha_image_url
                ):
                    await shared_state.update(captcha_image_url="")
                    log.info("Captcha panel expired. The bot stays paused.")

                log.warning("Captcha still pending. Manual action is required.")
                await shared_state.update(captcha_last_reminder_at=time.time())
                if config.get("captcha.desktop_alerts", True):
                    self._windows_toast("OwO captcha", "Manual action is required.")
                await self._send_captcha_alert("on_captcha_reminder")
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("Captcha reminder loop error: %s", e)

    def _windows_toast(self, title, message):
        """Show a best-effort Windows alert. Never raise."""
        try:
            import ctypes
            import threading

            def show():
                with contextlib.suppress(Exception):
                    ctypes.windll.user32.MessageBoxTimeoutW(
                        0, message, title, 0x40, 0x1000, 8000
                    )

            threading.Thread(target=show, daemon=True).start()
        except Exception as e:
            log.debug("Desktop alert skipped: %s", e)

    async def on_reaction_add(self, reaction, user):
        """Resume the captcha panel when OwO reacts with a thumbs up."""
        if getattr(user, "id", None) != OWO_BOT_ID:
            return
        if str(reaction.emoji) not in ("👍", "👍🏻", "👍🏼", "👍🏽", "👍🏾", "👍🏿"):
            return
        if not shared_state.get_state_sync().captcha_detected:
            return
        await self.resume_captcha(proof=True)
        log.info("Captcha resumed from a thumbs-up reaction.")

    async def on_ready(self):
        import aiohttp
        old_session = getattr(self, "session", None)
        if old_session is not None and not old_session.closed:
            await old_session.close()
        self.session = aiohttp.ClientSession()
        if self.captcha_reminder_task is None or self.captcha_reminder_task.done():
            self.captcha_reminder_task = asyncio.ensure_future(
                self._run_captcha_reminder_loop()
            )
            self.captcha_reminder_task.add_done_callback(
                self._log_task_result("captcha reminder")
            )
        log.info("Logged in as %s", self.user)
        await shared_state.update(**discord_identity(self.user))
        await shared_state.add_event(shared_state.EventKind.SYSTEM, f"🟢 Bot online — {self.user}", shared_state.EventPriority.OK, {"user_id": str(self.user.id)})
        if getattr(self, "_ready_setup_done", False):
            return
        channel = self.get_channel(CHANNEL_ID)
        if channel is None:
            log.error("Channel %d not found — check CHANNEL_ID and that you're in that server.", CHANNEL_ID)
            return
        if self.site is not None:
            self.site.bot = self
            self.site._channel = channel
        await shared_state.update(channel_name=str(getattr(channel, "name", "") or ""))
        self._ready_setup_done = True
        if self.get_cog("Boss") is None:
            await self.add_cog(Boss(self))
        if self.get_cog("Giveaway") is None:
            await self.add_cog(Giveaway(self))
        if self.get_cog("AutoQuest") is None:
            await self.add_cog(AutoQuest(self))
        if (
            self.site is None
            and config.get("dashboard.enabled", True)
            and self.get_cog("Dashboard") is None
        ):
            await self.add_cog(Dashboard(self))
        for module_name, class_name in EXTRA_COG_MODULES:
            if self.get_cog(class_name) is not None:
                continue
            try:
                module = importlib.import_module(module_name)
            except ModuleNotFoundError:
                continue
            except Exception:
                log.exception("feature cog %s failed to import", module_name)
                continue
            try:
                await self.add_cog(getattr(module, class_name)(self))
            except Exception:
                log.exception("feature cog %s failed to load", class_name)
        if getattr(self, "watchdog", None) is None:
            try:
                from cogs import watchdog as watchdog_module

                self.watchdog = watchdog_module.Watchdog(self)
                await self.watchdog.start()
            except Exception:
                log.exception("watchdog failed to start")
                self.watchdog = None
        try:
            analytics.configure()
            self._analytics_session = analytics.start_session(
                account=_self_account_name(),
                version=getattr(self, "_version", "") or "",
            )
        except Exception:
            log.exception("analytics failed to start")
            self._analytics_session = 0
        try:
            await self._restore_captcha_pending()
        except Exception:
            log.exception("captcha restore failed")
        if config.get("captcha.hcaptcha_enabled", False):
            self.captcha_balance_task = asyncio.ensure_future(
                self._refresh_captcha_balance_quiet()
            )
        if self._loop_task is None or self._loop_task.done():
            self._loop_task = asyncio.create_task(self.run_loop(channel))
            self._loop_task.add_done_callback(self._log_task_result("run loop"))

            def _clear_ready_after_loop(task):
                self._ready_setup_done = False

            self._loop_task.add_done_callback(_clear_ready_after_loop)

    async def close(self):
        """Stop the watchdog and the captcha reminder task before closing."""
        try:
            session = getattr(self, "_analytics_session", 0)
            if session:
                analytics.end_session(session)
            analytics.close()
        except Exception:
            log.exception("analytics failed to close")
        dog = getattr(self, "watchdog", None)
        if dog is not None:
            with contextlib.suppress(Exception):
                await dog.stop()
            self.watchdog = None
        task = self.captcha_reminder_task
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        loop_task = getattr(self, "_loop_task", None)
        if loop_task is not None and not loop_task.done():
            loop_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await loop_task
            self._loop_task = None
        for name in ("autohunt_task", "event_check_task", "crate_opener_task"):
            child = getattr(self, name, None)
            if child is not None and not child.done():
                child.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await child
            setattr(self, name, None)
        await super().close()

    def log(self, message, color="#FFFFFF"):
        """Log a message with optional color"""
        log.info(message)

    def calc_time(self):
        """Return seconds until next boss battle reset (midnight PST)"""
        import datetime

        import pytz
        try:
            pst = pytz.timezone('US/Pacific')
            now = datetime.datetime.now(pst)
            midnight = now.replace(hour=0, minute=0, second=0, microsecond=0) + datetime.timedelta(days=1)
            return (midnight - now).total_seconds()
        except Exception:
            return 86400

    def pst_midnight_timestamp(self):
        """Return today's midnight PST timestamp"""
        import datetime
        import time
        try:
            import pytz
            pst = pytz.timezone('US/Pacific')
            now = datetime.datetime.now(pst)
            midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
            return midnight.timestamp()
        except Exception:
            return time.time() - (time.time() % 86400)

    def reset_boss_ticket(self, empty=False):
        """Reset boss tickets to 3 (or 0 if empty=True)"""
        if hasattr(self, 'boss_ticket_queue'):
            while not self.boss_ticket_queue.empty():
                try:
                    self.boss_ticket_queue.get_nowait()
                except Exception:
                    break
            self.boss_ticket_queue.put(0 if empty else 3)
        if not hasattr(self, '_boss_tickets'):
            self._boss_tickets = 0 if empty else 3

    def consume_boss_ticket(self, revert=False):
        """Consume or restore a boss ticket"""
        if not hasattr(self, '_boss_tickets'):
            self._boss_tickets = 3

        if revert:
            self._boss_tickets = min(3, self._boss_tickets + 1)
        else:
            self._boss_tickets = max(0, self._boss_tickets - 1)

        if hasattr(self, 'boss_ticket_queue'):
            while not self.boss_ticket_queue.empty():
                try:
                    self.boss_ticket_queue.get_nowait()
                except Exception:
                    break
            self.boss_ticket_queue.put(self._boss_tickets)

    def update_stats_db(self, stat_type, timestamp):
        """Update boss statistics in database"""
        log.info("Updating stats db: %s at %s", stat_type, timestamp)

    async def fetch_boss_stats(self):
        """Fetch boss stats (last reset timestamp and ticket count)"""
        import time
        return (time.time() - 86400, 3)

    def parse_be_back_seconds(self, text: str):
        """Parse 'I WILL BE BACK IN XH YM' and return total seconds, or None."""
        match = re.search(r"i will be back in\s+(?:(\d+)h\s*)?(?:(\d+)m)?", text, re.IGNORECASE)
        if not match:
            return None
        hours = int(match.group(1)) if match.group(1) else 0
        minutes = int(match.group(2)) if match.group(2) else 0
        return hours * 3600 + minutes * 60

    @staticmethod
    def _log_task_result(name):
        """Build a done callback that logs task exceptions instead of hiding them."""
        def _done(task):
            if task.cancelled():
                return
            exc = task.exception()
            if exc is not None:
                log.error("%s task failed: %s", name, exc, exc_info=exc)
        return _done

    async def run_autohunt(self, channel: discord.TextChannel):
        """Full autohunt cycle: wah → wah x → wah x ans → wait → repeat."""
        while True:
            log.info("── Autohunt cycle: sending wah ──")
            await clear_queue_locked(message_queue)
            await send(channel, "wah")
            await asyncio.sleep(jitter(1500))

            wah_message = await wait_for_owo_embed(channel, timeout=15.0, contains="HUNTBOT")
            if not wah_message or not wah_message.embeds:
                log.warning("No wah embed received — retrying in 600s.")
                await asyncio.sleep(600)
                continue

            embed = wah_message.embeds[0]
            desc = embed.description or ""
            full_text = desc
            for field in embed.fields:
                full_text += "\n" + field.value
            if wah_message.content:
                full_text += "\n" + wah_message.content

            log.info("wah embed text:\n%s", full_text)

            wait_secs = self.parse_be_back_seconds(full_text)
            if wait_secs is not None:
                buffer = random.randint(10, 60)
                total_wait = wait_secs + buffer
                log.info("Autohunt already running. Waiting %dh %dm %ds (+%ds buffer)...",
                         total_wait // 3600, (total_wait % 3600) // 60, total_wait % 60, buffer)
                await shared_state.update(
                    autohunt_running=True, autohunt_remaining=total_wait,
                    autohunt_deadline=time.time() + total_wait,
                )
                await shared_state.add_event(
                    shared_state.EventKind.AUTOHUNT,
                    f"🤖 Autohunt already running — waiting {total_wait // 3600}h"
                    f" {(total_wait % 3600) // 60}m",
                    shared_state.EventPriority.INFO,
                    {"wait_total_s": total_wait},
                )
                await asyncio.sleep(total_wait)
                await shared_state.update(autohunt_running=False, autohunt_remaining=0.0, autohunt_deadline=None)
                continue

            match = re.search(r"for\s+([\d,]+)\s+cowoncy", full_text, re.IGNORECASE)
            if not match:
                log.warning("Could not find 'for X cowoncy' in wah embed — retrying in 60s.")
                await asyncio.sleep(60)
                continue

            amount = match.group(1).replace(",", "")
            log.info("Autohunt amount: %s cowoncy", amount)
            essence_match = re.search(r"animal\s+essence\s*-\s*`?([\d,]+)`?", full_text, re.IGNORECASE)
            if essence_match:
                essence_count = int(essence_match.group(1).replace(",", ""))
                log.info("Parsed Huntbot Essence: %d", essence_count)

                if essence_count > 0:
                    log.info("Essence > 0 detected! Sending upgrade command...")
                    await asyncio.sleep(jitter(random.uniform(1000, 2000)))
                    await send(channel, "w sac all")
                    await asyncio.sleep(jitter(random.uniform(1000, 2000)))
                    await send(channel, "w upgrade gain all")
                    await asyncio.sleep(jitter(random.uniform(1500, 2500)))
            else:
                log.warning("Could not parse Animal Essence from wah embed.")
            await asyncio.sleep(jitter(random.uniform(1000, 2000)))
            await clear_queue_locked(message_queue)
            await send(channel, f"wah {amount}")

            captcha_timeout = float(config.get("hunting.captcha_timeout_secs") or 20)
            deadline = asyncio.get_event_loop().time() + captcha_timeout
            password_message = None
            pending_wah = []
            async with owo_listener_lock:
                while asyncio.get_event_loop().time() < deadline:
                    remaining = deadline - asyncio.get_event_loop().time()
                    try:
                        msg = await asyncio.wait_for(message_queue.get(), timeout=remaining)
                    except TimeoutError:
                        break
                    if (
                        msg.author.id == OWO_BOT_ID
                        and msg.channel.id == channel.id
                        and "password" in msg.content.lower()
                        and msg.attachments
                    ):
                        password_message = msg
                        break
                    pending_wah.append(msg)
                _requeue_pending_messages(pending_wah)

            if not password_message:
                retry_secs = config.get("hunting.captcha_retry_secs") or 60
                log.warning("No password message with image received — retrying in %ss.", retry_secs)
                await asyncio.sleep(retry_secs)
                continue

            log.info("Got password message. Solving Captcha...")
            image_url = password_message.attachments[0].url
            ans = await solveHbCaptcha(image_url, self.session)

            if not ans:
                retry_secs = config.get("hunting.captcha_retry_secs") or 60
                log.warning("solveHbCaptcha returned no answer — retrying in %ss.", retry_secs)
                with contextlib.suppress(Exception):
                    analytics.record_captcha("huntbot", "huntbot-template", "failed")
                await asyncio.sleep(retry_secs)
                continue

            log.info(
                "Captcha solved by %s (%d characters).",
                "huntbot-solver",
                len(str(ans)),
            )

            await asyncio.sleep(jitter(random.uniform(800, 1500)))
            await clear_queue_locked(message_queue)
            await send(channel, f"wah {amount} {ans}")
            with contextlib.suppress(Exception):
                analytics.record_captcha("huntbot", "huntbot-template", "sent")

            deadline = asyncio.get_event_loop().time() + 15.0
            confirm_message = None
            pending_confirm = []
            async with owo_listener_lock:
                while asyncio.get_event_loop().time() < deadline:
                    remaining = deadline - asyncio.get_event_loop().time()
                    try:
                        msg = await asyncio.wait_for(message_queue.get(), timeout=remaining)
                    except TimeoutError:
                        break
                    if (
                        msg.author.id == OWO_BOT_ID
                        and msg.channel.id == channel.id
                        and "will be back" in msg.content.lower()
                    ):
                        confirm_message = msg
                        break
                    pending_confirm.append(msg)
                _requeue_pending_messages(pending_confirm)

            if confirm_message:
                with contextlib.suppress(Exception):
                    analytics.record_captcha("huntbot", "huntbot-template", "solved")
                wait_secs = self.parse_be_back_seconds(confirm_message.content)
                total_wait = 4 * 3600
                if wait_secs is not None:
                    buf_range = config.get("hunting.autohunt_buffer_secs") or [7200, 14400]
                    buffer = random.randint(int(buf_range[0]), int(buf_range[1]))
                    total_wait = wait_secs + buffer
                    log.info("Autohunt running! Waiting %dh %dm %ds (+%.1fh buffer)...",
                             total_wait // 3600, (total_wait % 3600) // 60, total_wait % 60, buffer / 3600)
                await shared_state.update(
                    autohunt_running=True, autohunt_remaining=total_wait,
                    autohunt_deadline=time.time() + total_wait,
                    autohunt_return_at=time.time() + (wait_secs if wait_secs is not None else total_wait),
                )
                await shared_state.add_event(
                    shared_state.EventKind.AUTOHUNT,
                    f"🤖 Autohunt launched — sleeping {total_wait // 3600}h"
                    f" {(total_wait % 3600) // 60}m",
                    shared_state.EventPriority.OK,
                    {"sleep_total_s": total_wait},
                )
                await asyncio.sleep(total_wait)
                post_range = config.get("hunting.autohunt_post_delay_secs") or [1800, 10800]
                extra_delay = random.uniform(post_range[0], post_range[1])
                log.info("Adding post-autohunt delay of %.1fh before restarting...", extra_delay / 3600)
                await shared_state.update(autohunt_running=False, autohunt_remaining=extra_delay, autohunt_deadline=time.time() + extra_delay, autohunt_return_at=None)
                await asyncio.sleep(extra_delay)
                await shared_state.update(autohunt_running=False, autohunt_remaining=0.0, autohunt_deadline=None, autohunt_return_at=None)
                continue

            log.warning("Could not parse timer from confirmation — waiting 4h as fallback.")
            await shared_state.update(
                autohunt_running=True, autohunt_remaining=4 * 3600,
                autohunt_deadline=time.time() + 4 * 3600,
                autohunt_return_at=time.time() + 4 * 3600,
            )
            await asyncio.sleep(4 * 3600)
            post_range = config.get("hunting.autohunt_post_delay_secs") or [1800, 10800]
            extra_delay = random.uniform(post_range[0], post_range[1])
            log.info("Adding post-autohunt delay of %.1fh before restarting...", extra_delay / 3600)
            await shared_state.update(autohunt_running=False, autohunt_remaining=extra_delay, autohunt_deadline=time.time() + extra_delay, autohunt_return_at=None)
            await asyncio.sleep(extra_delay)
            await shared_state.update(autohunt_running=False, autohunt_remaining=0.0, autohunt_deadline=None, autohunt_return_at=None)

    async def _run_event_check_loop(self):
        """Periodically re-scan the event announcement channel (newest-first)."""
        await self.wait_until_ready()
        while True:
            await self._check_event_channel()
            await asyncio.sleep(jitter(3600 * 1000))

    async def _check_event_channel(self):
        """Scan the last 10 messages of the event channel; most recent announcement wins."""
        channel_id = event_channel_id()
        chan = self.get_channel(channel_id)
        if chan is None:
            try:
                chan = await self.fetch_channel(channel_id)
            except Exception:
                log.warning("Event channel %s unavailable: could not fetch", channel_id)
                return
        try:
            msgs = [m async for m in chan.history(limit=10)]
        except Exception:
            log.warning("Event channel %s scan failed (history)", channel_id, exc_info=True)
            return
        try:
            ann = pick_event_announcement(msgs)
            await apply_event_announcement(ann.content if ann else "")
        except Exception:
            log.warning("Event channel %s apply failed", channel_id, exc_info=True)
            return

    async def _run_crate_opener(self, channel):
        """Two-stage weapon-crate opener: wwc all -> bcrate id 99 -> wbwc all."""
        global crate_open_stage
        await self.wait_until_ready()
        while True:
            if not config.get("inventory.crates_enabled"):
                await asyncio.sleep(60)
                continue
            if not crate_open_mode:
                await shared_state.update(crate_open_mode=False, crate_open_stage="off")
                await asyncio.sleep(60)
                continue
            stage = derive_crate_stage(inventory_cache)
            cmd = crate_open_command(stage)
            if cmd is None:
                await asyncio.sleep(60)
                continue
            try:
                await send(channel, cmd)
                await asyncio.sleep(jitter(random.uniform(3000, 5000)))
                await check_inventory(channel)
                prev_stage = crate_open_stage
                crate_open_stage = derive_crate_stage(inventory_cache)
                if crate_open_stage != prev_stage:
                    await shared_state.add_event(
                        shared_state.EventKind.SYSTEM,
                        f"Crate opener stage: {prev_stage} -> {crate_open_stage}",
                        shared_state.EventPriority.INFO,
                    )
                await shared_state.update(crate_open_stage=crate_open_stage)
            except Exception:
                log.exception("Crate opener failed")
            interval_s = config.get("inventory.crate_interval_secs") or CRATE_OPEN_INTERVAL_S
            await asyncio.sleep(jitter(interval_s * 1000))

    async def run_loop(self, channel: discord.TextChannel):
        try:
            await Bot._run_loop_inner(self, channel)
        finally:
            self._ready_setup_done = False

    async def _run_loop_inner(self, channel: discord.TextChannel):
        global star_gems_mode, star_gem_active
        log.info("Starting wh/wb loop on #%s", channel.name)
        cycle = 0
        lootboxes_found = 0
        crates_found = 0
        next_routine_inv_check = random.randint(12, 33)
        next_wcl_cycle_check   = rand_pair("checklist.recheck_cycles", [30, 50])
        next_cash_check        = rand_pair("inventory.cash_check_cycles", [30, 60])
        ZOO_SELL_EVERY_CYCLES  = config.get("inventory.zoo_sell_every_cycles") or 200
        await asyncio.sleep(startup_delay_secs())
        await check_inventory(channel)

        log.info("Running initial cash check at startup...")
        await asyncio.sleep(jitter(random.uniform(1000, 2000)))
        await check_cash(channel)

        await asyncio.sleep(jitter(2000))
        wcl_reset_secs, wcl_checked_at, lootboxes_in_wcl, crates_in_wcl, lootboxes_already, crates_already = await check_checklist(channel, self)
        lootboxes_found = lootboxes_already
        crates_found    = crates_already
        if lootboxes_already:
            log.info("Seeding lootboxes_found=%d from WCL OCR.", lootboxes_already)
        if crates_already:
            log.info("Seeding crates_found=%d from WCL OCR.", crates_already)
        log.info("Checking active gems at startup via wh...")
        wh_startup_response = None
        for wh_attempt in range(1, 6):
            await asyncio.sleep(jitter(1500))
            await clear_queue_locked(message_queue)
            wh_startup_listener = asyncio.ensure_future(wait_for_owo(channel, "gained"))
            sent = False
            try:
                await send(channel, "wh")
                sent = True
            finally:
                if not sent:
                    wh_startup_listener.cancel()
            wh_startup_response = await wh_startup_listener
            if wh_startup_response:
                break
            log.warning("No wh response received during startup gem check (attempt %d/5). Retrying in ~3s...", wh_attempt)
            await asyncio.sleep(jitter(3000))
        wh_data_confirmed = wh_startup_response is not None
        if wh_startup_response:
            lootboxes_found, crates_found = handle_drops(wh_startup_response.content, lootboxes_found, crates_found)
            startup_active_gems = parse_wh_response(wh_startup_response.content)
            active_gems.update(startup_active_gems)
            star_gem_active = parse_wh_star_gem(wh_startup_response.content)
            log.info("Startup active gems: %s", startup_active_gems)
            missing_gems = required_gems() - startup_active_gems
            if not config.get("gems.auto_activate"):
                missing_gems = set()
            if missing_gems:
                log.info("Missing gems at startup: %s — attempting to activate.", missing_gems)
                gem_ids_to_use = []
                newly_activated = set()
                for gem_num in sorted(missing_gems):
                    gem_key = has_gem_in_inventory(gem_num)
                    if gem_key:
                        log.info("Found gem for activation at startup: %s", gem_key)
                        item_id = inventory_cache[gem_key]["id"]
                        gem_ids_to_use.append(str(item_id))
                        newly_activated.add(gem_num)
                        inventory_cache[gem_key]["quantity"] -= 1
                        if inventory_cache[gem_key]["quantity"] <= 0:
                            del inventory_cache[gem_key]
                    else:
                        log.warning("No gem%d in inventory to activate at startup.", gem_num)
                if gem_ids_to_use:
                    await asyncio.sleep(jitter(random.uniform(800, 1500)))
                    await send(channel, f"w use {' '.join(gem_ids_to_use)}")
                    active_gems.update(newly_activated)
                    await _push_gem_state()
            else:
                log.info("All 3 gems already active at startup.")
            await activate_star_gem_if_needed(channel)
        else:
            log.warning("No wh response received during startup gem check.")

        lootbox_name = config.get("inventory.lootbox_item_name") or LOOTBOX_ITEM_NAME
        lb = inventory_cache.get(lootbox_name)

        if lb and lb["quantity"] > 0:
            log.info("Opening all lootboxes (%d)...", lb["quantity"])
            await asyncio.sleep(jitter(5000))
            await send(channel, "wlb all")

            await asyncio.sleep(jitter(14000))

            await check_inventory(channel)

        await use_flootboxes(channel)

        await asyncio.sleep(jitter(2000))


        if config.get("hunting.autohunt_enabled"):
            self.autohunt_task = asyncio.ensure_future(self.run_autohunt(channel))
            self.autohunt_task.add_done_callback(self._log_task_result("autohunt"))
        self.event_check_task = asyncio.ensure_future(self._run_event_check_loop())
        self.event_check_task.add_done_callback(self._log_task_result("event check"))
        self.crate_opener_task = asyncio.ensure_future(self._run_crate_opener(channel))
        self.crate_opener_task.add_done_callback(self._log_task_result("crate opener"))
        while True:
            try:
                config.maybe_reload()
                while CAPTCHA_HOLD:
                    await shared_state.update(humanizer_state="paused")
                    await asyncio.sleep(1)
                while RUN_PAUSED:
                    await shared_state.update(loop_paused=True)
                    await asyncio.sleep(1)
                await shared_state.update(loop_paused=False)
                cycle += 1
                log.info("── Cycle %d ──", cycle)

                await humanizer_instance.wait_if_paused()
                if not humanizer.in_schedule():
                    await shared_state.update(
                        humanizer_state="schedule",
                        schedule_active=False,
                    )
                    log.info("Outside the active schedule. Waiting 60s.")
                    await asyncio.sleep(60)
                    continue
                await shared_state.update(
                    humanizer_state="running",
                    schedule_active=True,
                )
                break_secs = await humanizer_instance.maybe_break()
                if break_secs > 0:
                    await shared_state.update(humanizer_state="break")

                await open_lootboxes_if_any(channel)

                if wcl_checked_at is not None and wcl_reset_secs is not None:
                    elapsed = asyncio.get_event_loop().time() - wcl_checked_at
                    timer_expired = elapsed >= wcl_reset_secs
                    cycle_due     = cycle >= next_wcl_cycle_check
                    if timer_expired or cycle_due:
                        reason = "timer elapsed" if timer_expired else f"cycle {cycle} hit cycle-check threshold"
                        log.info("Checklist re-check triggered (%s).", reason)
                        if timer_expired and star_gems_mode and not channel_event_active:
                            star_gems_mode = False
                            star_gem_active = False
                            log.info("🌟 Star gems mode DEACTIVATED (WCL reset elapsed).")
                        old_lootboxes_in_wcl = lootboxes_in_wcl
                        old_crates_in_wcl    = crates_in_wcl
                        wcl_reset_secs, wcl_checked_at, lootboxes_in_wcl, crates_in_wcl, lootboxes_already, crates_already = await check_checklist(channel, self)
                        if timer_expired:
                            lootboxes_found = lootboxes_already
                            crates_found    = crates_already
                            if lootboxes_in_wcl != old_lootboxes_in_wcl:
                                log.info("WCL lootbox total changed (%d → %d) after reset.",
                                         old_lootboxes_in_wcl, lootboxes_in_wcl)
                            if crates_in_wcl != old_crates_in_wcl:
                                log.info("WCL crate total changed (%d → %d) after reset.",
                                         old_crates_in_wcl, crates_in_wcl)
                        else:
                            lootboxes_found = max(lootboxes_found, lootboxes_already)
                            crates_found    = max(crates_found,    crates_already)
                        log.info("Counters after WCL sync — lootboxes: %d/%d, crates: %d/%d",
                                 lootboxes_found, lootboxes_in_wcl, crates_found, crates_in_wcl)
                        next_wcl_cycle_check = cycle + rand_pair("checklist.recheck_cycles", [30, 50])
                        log.info("Next cycle-based wcl check at cycle %d.", next_wcl_cycle_check)
                elif wcl_checked_at is None or wcl_reset_secs is None:
                    wcl_reset_secs, wcl_checked_at, lootboxes_in_wcl, crates_in_wcl, lootboxes_already, crates_already = await check_checklist(channel, self)
                    lootboxes_found = lootboxes_already
                    crates_found    = crates_already
                    next_wcl_cycle_check = cycle + rand_pair("checklist.recheck_cycles", [30, 50])
                    log.info("Next cycle-based wcl check at cycle %d.", next_wcl_cycle_check)


                need_lootbox_hunt = lootboxes_in_wcl > 0 and lootboxes_found < lootboxes_in_wcl
                need_crate_hunt   = crates_in_wcl   > 0 and crates_found   < crates_in_wcl
                need_hunt         = need_lootbox_hunt or need_crate_hunt

                gate_missing_gems = {
                    gem_num
                    for gem_num in required_gems()
                    if gem_num not in active_gems and not has_gem_in_inventory(gem_num)
                }
                missing_reason = "+".join(f"gem{gem_num}" for gem_num in sorted(gate_missing_gems))
                if (
                    gate_missing_gems
                    and not need_hunt
                    and config.get("gems.gem_gate_enabled")
                    and wh_data_confirmed
                ):
                    await _push_gem_state()
                    if wcl_reset_secs is not None:
                        buffer_pair = config.get("gems.reset_buffer_secs") or [1800, 10800]
                        extra = random.uniform(buffer_pair[0], buffer_pair[1])
                        elapsed_since_wcl = (
                            asyncio.get_event_loop().time() - wcl_checked_at
                            if wcl_checked_at is not None else 0.0
                        )
                        total_sleep = max(0.0, wcl_reset_secs - elapsed_since_wcl) + extra
                        log.warning(
                            "⏸️  No %s available. Sleeping until WCL reset + %.1fh (total %.1fh)...",
                            missing_reason, extra / 3600, total_sleep / 3600
                        )
                        await asyncio.sleep(total_sleep)
                    else:
                        log.warning("⏸️  No %s and no WCL reset parsed — sleeping 4h then restarting.", missing_reason)
                        await asyncio.sleep(4 * 3600)
                    log.info("🔄 Restarting loop after gem1 sleep...")
                    await check_inventory(channel)
                    await asyncio.sleep(jitter(2000))
                    wcl_reset_secs, wcl_checked_at, lootboxes_in_wcl, crates_in_wcl, lootboxes_already, crates_already = await check_checklist(channel, self)
                    lootboxes_found = max(lootboxes_found, lootboxes_already)
                    crates_found    = max(crates_found,    crates_already)
                    await asyncio.sleep(jitter(1500))
                    await clear_queue_locked(message_queue)
                    wh_restart_listener = asyncio.ensure_future(wait_for_owo(channel, "gained"))
                    sent = False
                    try:
                        await send(channel, "wh")
                        sent = True
                    finally:
                        if not sent:
                            wh_restart_listener.cancel()
                    wh_restart_resp = await wh_restart_listener
                    if wh_restart_resp:
                        lootboxes_found, crates_found = handle_drops(wh_restart_resp.content, lootboxes_found, crates_found)
                        restart_gems = parse_wh_response(wh_restart_resp.content)
                        active_gems.clear()
                        active_gems.update(restart_gems)
                        star_gem_active = parse_wh_star_gem(wh_restart_resp.content)
                        log.info("Post-restart active gems: %s", restart_gems)
                        missing_gems = required_gems() - restart_gems
                        if not config.get("gems.auto_activate"):
                            missing_gems = set()
                        if missing_gems:
                            gem_ids_to_use = []
                            newly_activated = set()
                            for gem_num in sorted(missing_gems):
                                gem_key = has_gem_in_inventory(gem_num)
                                if gem_key:
                                    await asyncio.sleep(jitter(random.uniform(800, 1500)))
                                    await check_inventory(channel)
                                    await asyncio.sleep(jitter(500))
                                    gem_key = has_gem_in_inventory(gem_num) or gem_key
                                    if gem_key not in inventory_cache:
                                        log.warning("Gem %s no longer in inventory after refresh.", gem_key)
                                        continue
                                    item_id = inventory_cache[gem_key].get("id", 0)
                                    gem_ids_to_use.append(str(item_id))
                                    newly_activated.add(gem_num)
                                    inventory_cache[gem_key]["quantity"] -= 1
                                    if inventory_cache[gem_key]["quantity"] <= 0:
                                        del inventory_cache[gem_key]
                            if gem_ids_to_use:
                                await asyncio.sleep(jitter(random.uniform(800, 1500)))
                                await send(channel, f"w use {' '.join(gem_ids_to_use)}")
                                active_gems.update(newly_activated)
                                await _push_gem_state()
                        await activate_star_gem_if_needed(channel)
                        continue
                    continue

                wh_listener = None
                if config.get("hunting.enabled", True):
                    await clear_queue_locked(message_queue)
                    wh_listener = asyncio.ensure_future(wait_for_owo(channel, "gained"))
                    sent_both = False
                    try:
                        await send(channel, "wh")
                        await asyncio.sleep(jitter(pick(config.get("hunting.wh_wb_gaps_ms") or WH_WB_GAPS_MS)))
                        await send(channel, "wb")
                        sent_both = True
                    finally:
                        if not sent_both:
                            wh_listener.cancel()

                wh_response = await wh_listener if wh_listener is not None else None
                if wh_response:
                    wh_data_confirmed = True
                    log.info("wh response: %s", wh_response.content)

                    lootboxes_found, crates_found = handle_drops(wh_response.content, lootboxes_found, crates_found)

                    current_active = parse_wh_response(wh_response.content)
                    active_gems.clear()
                    active_gems.update(current_active)
                    star_gem_active = parse_wh_star_gem(wh_response.content)
                    log.info("Active gems: %s", active_gems)

                    missing_gems = required_gems() - active_gems
                    if not config.get("gems.auto_activate"):
                        missing_gems = set()

                    if missing_gems:
                        gem_ids_to_use = []
                        newly_activated = set()
                        for gem_num in sorted(missing_gems):
                            gem_key = has_gem_in_inventory(gem_num)
                            if gem_key:
                                log.info("Activating missing gem: %s — checking inventory first", gem_key)
                                await asyncio.sleep(jitter(random.uniform(800, 1500)))
                                await check_inventory(channel)
                                await asyncio.sleep(jitter(random.uniform(500, 1000)))
                                gem_key = has_gem_in_inventory(gem_num) or gem_key
                                if gem_key not in inventory_cache:
                                    log.warning("Gem %s no longer in inventory after refresh.", gem_key)
                                    continue
                                lootbox_name = config.get("inventory.lootbox_item_name") or LOOTBOX_ITEM_NAME
                                lb_now = inventory_cache.get(lootbox_name, {}).get("quantity", 0)
                                if lb_now > 0:
                                    log.info("Opening %d lootbox(es) before using gem...", lb_now)
                                    await asyncio.sleep(jitter(3000))
                                    await send(channel, "wlb all")
                                    await asyncio.sleep(jitter(14000))
                                    await check_inventory(channel)
                                gem_key = has_gem_in_inventory(gem_num) or gem_key
                                if gem_key not in inventory_cache:
                                    log.warning("Gem %s no longer in inventory after refresh.", gem_key)
                                    continue
                                item_id = inventory_cache[gem_key].get("id", 0)
                                gem_ids_to_use.append(str(item_id))
                                newly_activated.add(gem_num)
                                inventory_cache[gem_key]["quantity"] -= 1
                                if inventory_cache[gem_key]["quantity"] <= 0:
                                    del inventory_cache[gem_key]

                        if gem_ids_to_use:
                            await asyncio.sleep(jitter(random.uniform(800, 1500)))
                            await send(channel, f"w use {' '.join(gem_ids_to_use)}")
                            active_gems.update(newly_activated)
                            await _push_gem_state()

                        await activate_star_gem_if_needed(channel)

                    else:
                        log.info("All 3 gems active, no activation needed.")

                        await activate_star_gem_if_needed(channel)

                        if cycle >= next_routine_inv_check:
                            log.info("Routine inventory check at cycle %d.", cycle)
                            await asyncio.sleep(jitter(random.uniform(1000, 2000)))
                            await check_inventory(channel)
                            await asyncio.sleep(jitter(random.uniform(500, 1000)))
                            await use_flootboxes(channel)
                            next_routine_inv_check = cycle + random.randint(20, 50)
                            log.info("Next routine inventory check at cycle %d.", next_routine_inv_check)

                    if need_hunt:
                        if need_lootbox_hunt:
                            log.info("🎁 Lootbox hunt mode: found %d/%d so far.", lootboxes_found, lootboxes_in_wcl)
                        if need_crate_hunt:
                            log.info("📦 Crate hunt mode: found %d/%d so far.", crates_found, crates_in_wcl)

                        if need_lootbox_hunt and lootboxes_found >= lootboxes_in_wcl and lootboxes_in_wcl > 0:
                            log.info("✅ All %d lootboxes found! Opening them...", lootboxes_in_wcl)
                            await asyncio.sleep(jitter(3000))
                            await send(channel, "wlb all")
                            await asyncio.sleep(jitter(14000))
                            await check_inventory(channel)

                        if need_crate_hunt and crates_found >= crates_in_wcl and crates_in_wcl > 0:
                            log.info("✅ All %d weapon crates found!", crates_in_wcl)

                else:
                    log.warning("No wh response received in time.")

                await maybe_extra(channel)

                quest_cog = self.get_cog("AutoQuest")
                if quest_cog:
                    try:
                        await quest_cog.tick(channel)
                    except Exception:
                        log.exception("AutoQuest tick failed")

                for feature_name in EXTRA_COG_NAMES:
                    feature_cog = self.get_cog(feature_name)
                    if feature_cog is None or not hasattr(feature_cog, "tick"):
                        continue
                    try:
                        await feature_cog.tick(channel)
                    except Exception:
                        log.exception("%s tick failed", feature_name)

                lb_inv = inventory_cache.get(config.get("inventory.lootbox_item_name") or LOOTBOX_ITEM_NAME, {}).get("quantity", 0)
                crate_inv = inventory_cache.get("crate", {}).get("quantity", 0)
                inv_copy = {k: dict(v) for k, v in inventory_cache.items()}
                quest_summary: list[str] = []
                if quest_cog and getattr(quest_cog, "quests", None):
                    quest_summary.extend(str(q) for q in quest_cog.quests)
                quest_rows_data = (
                    quest_rows(quest_cog.quests)
                    if quest_cog and getattr(quest_cog, "quests", None)
                    else []
                )
                boss_cog = self.get_cog("Boss")
                boss_tickets = getattr(boss_cog, "boss_tickets", 0) if boss_cog else 0
                await shared_state.update(
                    **discord_identity(self.user),
                    cycle=cycle,
                    active_gems=set(active_gems),
                    star_gem_active=star_gem_active,
                    star_gems_mode=star_gems_mode,
                    lootboxes=lb_inv,
                    crates=crate_inv,
                    inventory_summary=inv_copy,
                    wcl_reset_secs=wcl_reset_secs,
                    lootboxes_wcl=lootboxes_in_wcl,
                    crates_wcl=crates_in_wcl,
                    lootboxes_found_wcl=lootboxes_found,
                    crates_found_wcl=crates_found,
                    quests=quest_summary,
                    quests_count=len(quest_summary),
                    quest_rows=quest_rows_data,
                    boss_tickets=boss_tickets,
                    channel_event_active=channel_event_active,
                    channel_event_ends_at=channel_event_ends_at,
                    crate_open_mode=crate_open_mode,
                    crate_open_stage=crate_open_stage,
                )

                if cycle >= next_cash_check:
                    log.info("Cash check due at cycle %d.", cycle)
                    await asyncio.sleep(jitter(random.uniform(1000, 2000)))
                    await check_cash(channel)
                    next_cash_check = cycle + rand_pair("inventory.cash_check_cycles", [30, 60])
                    log.info("Next cash check at cycle %d.", next_cash_check)

                zoo_interval = config.get("inventory.zoo_sell_every_cycles") or ZOO_SELL_EVERY_CYCLES
                if config.get("inventory.zoo_sell_enabled") and cycle % zoo_interval == 0 and cycle > 0:
                    log.info("🦁 Zoo auto-sell triggered at cycle %d.", cycle)
                    await shared_state.add_event(
                        shared_state.EventKind.ZOO,
                        f"🦁 Zoo auto-sell triggered at cycle {cycle}",
                        shared_state.EventPriority.INFO,
                        {"cycle": cycle},
                    )
                    await asyncio.sleep(jitter(random.uniform(1500, 3000)))
                    await zoo_sell_all(channel)
                    await shared_state.update(last_zoo_sell_cycle=cycle)

                gap = jitter(pick(config.get("hunting.cycle_gaps_ms") or CYCLE_GAPS_MS))
                log.info("Sleeping %.2fs until next cycle", gap)
                await asyncio.sleep(gap)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("run_loop cycle failed")
                await asyncio.sleep(1)



_start_lock = asyncio.Lock()


def _refresh_settings() -> None:
    """Reload the values that the setup page may have written."""
    global TOKEN, CHANNEL_ID
    try:
        profile_values = account.selected_values()
    except Exception:
        profile_values = None
    if profile_values is not None:
        TOKEN = profile_values.get("TOKEN") or ""
        try:
            CHANNEL_ID = int(profile_values.get("CHANNEL_ID") or "")
        except (TypeError, ValueError):
            CHANNEL_ID = 0
        return
    TOKEN = os.getenv("TOKEN") or config.token("TOKEN")
    try:
        CHANNEL_ID = int(
            os.getenv("CHANNEL_ID") or config.get("general.channel_id") or 0
        )
    except (TypeError, ValueError):
        CHANNEL_ID = 0


def configured() -> bool:
    """True when a real token and channel are stored.

    A sample value from `.env.example` counts as unset, so a fresh copy of the
    file still opens the setup page.
    """
    _refresh_settings()
    return setup_checks.is_configured()


async def start_bot(site) -> None:
    """Create the client and connect it, after the setup page passes."""
    async with _start_lock:
        _refresh_settings()
        if not TOKEN:
            raise RuntimeError("a token is required")
        if CHANNEL_ID <= 0:
            raise RuntimeError("a channel is required")
        current = getattr(site, "bot_task", None)
        if current is not None and not current.done():
            raise RuntimeError("the bot is already running")
        old = getattr(site, "bot", None)
        if old is not None:
            site.bot = None
            with contextlib.suppress(Exception):
                await old.close()
        bot = Bot(enable_debug_events=True, site=site)
        site.bot = bot
        try:
            await bot.login(TOKEN)
        except Exception:
            site.bot = None
            with contextlib.suppress(Exception):
                await bot.close()
            raise
        site.bot_task = asyncio.create_task(bot.connect())
        log.info("Bot login accepted. Connecting to Discord...")


async def amain(*, headless: bool = False) -> None:
    """Serve the dashboard, then connect the bot in the same process."""
    from cogs.dashboard import DASHBOARD_HOST, DASHBOARD_PORT, DashboardServer

    _refresh_settings()
    site = DashboardServer()
    site.start_bot = lambda: start_bot(site)
    await site.start()
    log.info(
        "Dashboard: http://%s:%d/ (setup page: /welcome)",
        DASHBOARD_HOST,
        DASHBOARD_PORT,
    )
    if configured():
        try:
            await start_bot(site)
        except Exception:
            log.exception("The bot could not start. Open /welcome to retry.")
    else:
        log.info("Setup is needed. Open http://%s:%d/welcome", DASHBOARD_HOST, DASHBOARD_PORT)
        if not headless:
            import webbrowser

            with contextlib.suppress(Exception):
                await asyncio.to_thread(
                    webbrowser.open,
                    f"http://{DASHBOARD_HOST}:{DASHBOARD_PORT}/welcome",
                )
    try:
        await asyncio.Event().wait()
    finally:
        task = getattr(site, "bot_task", None)
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        bot = getattr(site, "bot", None)
        if bot is not None:
            site.bot = None
            with contextlib.suppress(Exception):
                await bot.close()
        await site.stop()


def run(argv: list[str] | None = None) -> int:
    """Run the site from the command line. Used by `main.py` and `bootstrap.py`."""
    import argparse

    parser = argparse.ArgumentParser(description="Run the NoctOwo site and bot.")
    parser.add_argument("--headless", action="store_true", help="Do not open a browser.")
    parser.add_argument("--no-browser", action="store_true", help="Do not open a browser.")
    parser.add_argument("--port", type=int, default=0, help="Dashboard port.")
    parser.add_argument("--delay", type=float, default=0.0, help="Seconds to wait before starting.")
    parser.add_argument("--check", action="store_true", help="Print the setup state.")
    args = parser.parse_args(argv)
    if args.port:
        os.environ["DASHBOARD_PORT"] = str(args.port)
        import cogs.dashboard as dashboard_module

        dashboard_module.DASHBOARD_PORT = args.port
    if args.check:
        _refresh_settings()
        print("configured" if configured() else "setup needed")
        return 0 if configured() else 1
    if args.delay and args.delay > 0:
        time.sleep(args.delay)
    try:
        asyncio.run(amain(headless=args.headless or args.no_browser))
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
