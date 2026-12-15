"""
cogs/autoquest.py — OWO Auto-Quest Handler
Designed for the discord.py-self selfbot project.

── Wiring into main.py (3 changes) ────────────────────────────────────────────
1. Top of file, with the other cog imports:
       from cogs.autoquest import AutoQuest

2. In on_ready(), after add_cog(Giveaway(self)):
       await self.add_cog(AutoQuest(self))

3. In run_loop(), right after `await maybe_extra(channel)` (before the sleep):
       quest_cog = self.get_cog("AutoQuest")
       if quest_cog:
           await quest_cog.tick(channel)
────────────────────────────────────────────────────────────────────────────────

Quest kind reference
────────────────────
  gamble          → ws 1 + wcf 1 each cycle, tracked locally
  owo             → sends "owo" each cycle, tracked locally
  action_give     → sends "w hug <ACTION_TARGET>" each cycle, tracked locally
  curse           ┐
  cookie          ├─ social: a single "owoq" covers all of them
  action_received ┘
  xp              ┐
  hunt_passive    ├─ passive: wh/wb is enough; wq checked every 20-40 cycles
  battle_passive  ┘
  unknown         → logged, no action taken

── Response format (components_v2) ─────────────────────────────────────────────
  wq now sends a components_v2 message (flags=32768) containing:
    • MediaGallery with a URL that includes "quest-rows" — this image is OCR'd
    • TextDisplay with the reset timestamp: <t:UNIX:R>
  The quest image runs through the offline glyph engine.
  Parsed rows become Quest objects with reward pills attached.
  This mirrors how wcl is handled in main.py.
"""

import asyncio
import contextlib
import datetime
import json
import logging
import os
import random
import re
import time

import aiohttp
import discord
from discord.ext import commands

from core import config, shared_state

log = logging.getLogger(__name__)


OWO_BOT_ID = 408785106942164992

ENABLED_DEFAULT = True
HELP_CHANNEL_ID_DEFAULT = 0
REROLL_UNKNOWN_DEFAULT = True
CLAIM_ENABLED_DEFAULT = True
DRY_RUN_DEFAULT = True

PLANNED_LIMIT = 20

SECTION = "Quests"

FIELDS = [
    dict(path="quests.dry_run", type="bool", default=DRY_RUN_DEFAULT,
         label="Dry run", section=SECTION,
         help="Log the quest commands instead of sending them."),
]

config.register_fields(FIELDS)


ACTION_TARGET = config.get("quests.action_target")

SOCIAL_CHECK_INTERVAL_SECS_MIN, SOCIAL_CHECK_INTERVAL_SECS_MAX = \
    config.get("quests.social_interval_secs")

PASSIVE_CHECK_CYCLE_MIN, PASSIVE_CHECK_CYCLE_MAX = config.get("quests.passive_cycles")

GAMBLES_PER_TICK = config.get("quests.gambles_per_tick")

INTRA_TICK_GAP_MS  = (1_200, 2_800)
PRE_TICK_DELAY_MS  = (2_000, 4_500)

RESET_BUFFER_SECS = (30, 120)

WQ_RESPONSE_TIMEOUT = 15.0
WQ_CACHE_POLL_TIMEOUT = 2.0
WQ_CACHE_POLL_INTERVAL = 0.05
INTERACT_TIMEOUT_SECONDS = 15

_INTERACT_SESSION = None
_INTERACT_SESSION_LOOP = None


REROLL_LIST: list[str] = [
    "Battle with a friend"
]

REROLL_CMD = "wq rr"

UNKNOWN_QUESTS_FILE = "unknownquests.txt"
REROLL_STATE_FILE   = "reroll_state.json"


SOCIAL_KINDS  = {"curse", "cookie", "prayer", "action_received"}

PASSIVE_KINDS = {"xp", "hunt_passive", "battle_passive", "defeat_bosses"}

ACTIVE_KINDS  = {"gamble", "owo", "action_give"}

PROGRESS_PER_TICK: dict[str, int] = {
    "gamble":      GAMBLES_PER_TICK,
    "owo":         1,
    "action_give": 1,
}



def _jitter(min_ms: float, max_ms: float) -> float:
    return random.uniform(min_ms, max_ms) / 1000.0


def _fmt(s: int) -> str:
    return f"{s // 3600}h {(s % 3600) // 60}m {s % 60}s"


def _pacific_today() -> str:
    """Return today in US/Pacific. The game resets at Pacific midnight."""
    with contextlib.suppress(Exception):
        import pytz

        tz = pytz.timezone("US/Pacific")
        return datetime.datetime.now(tz).date().isoformat()
    try:
        from zoneinfo import ZoneInfo

        return datetime.datetime.now(ZoneInfo("US/Pacific")).date().isoformat()
    except Exception:
        return datetime.date.today().isoformat()



def quest_rows(quests) -> list[dict]:
    """Return one JSON-safe row per quest, sorted by slot."""
    rows: list[dict] = []
    for quest in quests or ():
        try:
            index = int(getattr(quest, "index", 0) or 0)
        except (TypeError, ValueError):
            index = 0
        try:
            progress = int(getattr(quest, "effective_progress", 0) or 0)
        except (TypeError, ValueError):
            progress = 0
        try:
            target = int(getattr(quest, "target", 0) or 0)
        except (TypeError, ValueError):
            target = 0
        rewards = []
        for item in getattr(quest, "rewards", []) or []:
            try:
                rewards.append({
                    "amount": int(item.get("amount", 0)),
                    "icon": str(item.get("icon", "unknown") or "unknown"),
                })
            except (AttributeError, TypeError, ValueError):
                continue
        rows.append({
            "index": index,
            "text": str(getattr(quest, "text", "") or ""),
            "kind": str(getattr(quest, "kind", "unknown") or "unknown"),
            "progress": progress,
            "target": target,
            "remaining": max(0, target - progress),
            "done": bool(getattr(quest, "done", target > 0 and progress >= target)),
            "rewards": rewards,
            "completed": bool(getattr(quest, "completed", False)),
        })
    rows.sort(key=lambda row: row["index"])
    return rows


def reroll_summary(date: str, slots) -> dict:
    """Return the daily reroll counters as JSON-safe data."""
    values: set[int] = set()
    for slot in slots or ():
        try:
            values.add(int(slot))
        except (TypeError, ValueError):
            continue
    ordered = sorted(values)
    return {"date": str(date or ""), "slots": ordered, "count": len(ordered)}


def empty_snapshot() -> dict:
    """Return the snapshot shape for a cog that is not loaded."""
    return {
        "quests": [],
        "reroll": {"date": "", "slots": [], "count": 0},
        "claim_pending": False,
        "loaded": False,
        "waiting_for_reset": False,
        "next_quest_secs": None,
        "ticks": 0,
        "last_check": None,
        "planned": [],
    }



class Quest:
    def __init__(self, index: int, text: str, current: int, target: int, rewards=None, completed: bool = False):
        self.index        = index
        self.text         = text
        self.current      = current
        self.target       = target
        self.session_ticks = 0
        self.rewards      = list(rewards or [])
        self.completed    = bool(completed)

    @property
    def kind(self) -> str:
        t = self.text.lower()
        if "gamble" in t:
            return "gamble"
        if "say" in t and "owo" in t:
            return "owo"
        if "send an action" in t or (
            "action" in t and "send" in t
        ) or (
            "use an action" in t and "receive" not in t
        ):
            return "action_give"
        if "receive" in t and "action" in t:
            return "action_received"
        if "curse" in t:
            return "curse"
        if "cookie" in t:
            return "cookie"
        if "prayer" in t or ("pray" in t and "receive" in t):
            return "prayer"
        if "defeat" in t and "boss" in t:
            return "defeat_bosses"
        if ("earn" in t or "gain" in t) and ("xp" in t or "experience" in t):
            return "xp"
        if "manual" in t and "hunt" in t:
            return "hunt_passive"
        if "manual" in t and "battl" in t:
            return "battle_passive"
        if t.strip() == "battle":
            return "battle_passive"
        if t.strip() == "hunt":
            return "hunt_passive"
        return "unknown"

    @property
    def session_progress(self) -> int:
        per_tick = PROGRESS_PER_TICK.get(self.kind, 0)
        if self.kind == "gamble":
            per_tick = config.get("quests.gambles_per_tick", per_tick)
        return self.session_ticks * per_tick

    @property
    def effective_progress(self) -> int:
        return self.current + self.session_progress

    @property
    def remaining(self) -> int:
        return max(0, self.target - self.effective_progress)

    @property
    def done(self) -> bool:
        return self.remaining <= 0

    def __str__(self):
        text = (
            f"[{self.index}] ({self.kind}) {self.text!r} "
            f"{self.effective_progress}/{self.target}"
        )
        if self.completed:
            text += " COMPLETED"
        if self.rewards:
            parts = ", ".join(
                f"+{r.get('amount', 0)} {r.get('icon', 'unknown')}"
                for r in self.rewards
                if isinstance(r, dict)
            )
            if parts:
                text += f" rewards: {parts}"
        return text



def _find_quest_image_url(components: list) -> str | None:
    """
    Recursively find the first MediaGallery item URL containing 'quest-rows'
    in a components_v2 payload.  Mirrors _find_checklist_image_url in main.py.
    """
    for comp in components:
        if comp.get("type") == 12:
            for item in comp.get("items", []):
                url = item.get("media", {}).get("url", "")
                if "quest-rows" in url:
                    return url
        child_url = _find_quest_image_url(comp.get("components", []))
        if child_url:
            return child_url
    return None


def _collect_text_displays(components: list) -> list[str]:
    """Recursively collect all TextDisplay content strings."""
    texts = []
    for comp in components:
        if comp.get("type") == 10:
            texts.append(comp.get("content") or "")
        texts.extend(_collect_text_displays(comp.get("components", [])))
    return texts


def _is_wq_components_v2(raw: dict) -> bool:
    """Return True if this raw payload is a wq components_v2 response."""
    return bool(_find_quest_image_url(raw.get("components", [])))


async def _wait_for_raw_cache(bot, message_id: int, timeout: float = WQ_CACHE_POLL_TIMEOUT):
    """Poll the raw cache until an entry appears or the timeout passes."""
    deadline = time.monotonic() + timeout
    while True:
        raw = getattr(bot, "_raw_message_cache", {}).get(str(message_id))
        if raw:
            return raw
        if time.monotonic() >= deadline:
            return None
        await asyncio.sleep(WQ_CACHE_POLL_INTERVAL)


def _get_interact_session():
    """Return the shared interaction session for the running loop."""
    global _INTERACT_SESSION, _INTERACT_SESSION_LOOP
    loop = asyncio.get_running_loop()
    if (
        _INTERACT_SESSION is None
        or _INTERACT_SESSION.closed
        or _INTERACT_SESSION_LOOP is not loop
    ):
        _INTERACT_SESSION = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=INTERACT_TIMEOUT_SECONDS)
        )
        _INTERACT_SESSION_LOOP = loop
    return _INTERACT_SESSION



async def _ocr_image_url(
    session: aiohttp.ClientSession, image_url: str,
) -> tuple[list[dict], str]:
    try:
        async with session.get(image_url) as img_resp:
            if img_resp.status != 200:
                log.error("autoquest OCR: failed to download image (HTTP %d)", img_resp.status)
                return [], ""
            image_bytes = await img_resp.read()

        from cogs import quest_ocr

        loop = asyncio.get_running_loop()
        rows = await loop.run_in_executor(
            None, quest_ocr.ocr_image_bytes, image_bytes
        )
        if rows:
            log.info("autoquest OCR: %d offline row(s) parsed.", len(rows))
            return rows, quest_ocr.rows_to_text(rows)
        log.warning("autoquest OCR: offline engine returned no rows.")
        return [], ""

    except Exception as e:
        log.error("autoquest _ocr_image_url error: %s", e)
        return [], ""


def _is_title_token(tok: str) -> bool:
    """Return True if *tok* looks like a meaningful quest-title word."""
    if tok.strip(".,!?:").lower() in {"a", "an", "to", "of", "in", "on"}:
        return True
    if len(tok) < 3:
        return False
    if not re.search(r"[a-zA-Z]", tok):
        return False
    if not re.search(r"[aeiouyAEIOUY]", tok):
        return False
    if re.fullmatch(r"\d+", tok):
        return False
    return not re.fullmatch(r"[\W_]+", tok)


def _row_rewards(row: dict) -> list[dict]:
    """Return reward pills from an offline row or from row text."""
    pills = row.get("pills") or []
    if pills:
        out = []
        for pill in pills:
            try:
                out.append({
                    "amount": int(pill.get("amount", 0)),
                    "icon": str(pill.get("icon", "unknown") or "unknown"),
                })
            except (AttributeError, TypeError, ValueError):
                continue
        return out
    out = []
    for m in re.finditer(r"\+\s*(\d[\d,]*)", row.get("text", "") or ""):
        out.append({
            "amount": int(m.group(1).replace(",", "")),
            "icon": "unknown",
        })
    return out


def _assign_row_rewards(quests_acc: list[dict], infos: list[dict]) -> None:
    """Attach each reward row to the nearest quest row above it.

    A banner between the quest row and the reward row blocks the
    attachment. Reward rows before every quest row stay unattached.
    """
    for info in infos:
        rewards = info.get("rewards") or []
        if not rewards:
            continue
        cand = None
        for q in quests_acc:
            if q["idx"] < info["idx"] and (cand is None or q["idx"] > cand["idx"]):
                cand = q
        if cand is None:
            continue
        between = infos[cand["idx"] + 1:info["idx"]]
        if any(b.get("banner") for b in between):
            continue
        cand.setdefault("rewards", []).extend(rewards)


def _mark_completed(quests_acc: list[dict], infos: list[dict]) -> None:
    """Mark quests whose block contains a COMPLETED badge row."""
    starts = sorted(q["idx"] for q in quests_acc)
    for q in quests_acc:
        nxt = len(infos)
        for start in starts:
            if start > q["idx"]:
                nxt = start
                break
        q["completed"] = any(
            info.get("completed") for info in infos[q["idx"] + 1:nxt]
        )


def _parse_quests_from_rows(rows: list[dict], positional: bool = False) -> list[Quest]:
    """
    Parse Quest objects from visual rows.

    rows: [{"top": float, "left": float, "text": str}, ...] in top→bottom order.

    positional=True  → rows come from the overlay (real coordinates): each quest
        block is title / progress / rewards stacked vertically, so a fraction
        binds to the nearest title row above it (band association).
    positional=False → rows are synthetic (ParsedText reading order):
        column-grouped text can scatter fractions far from their titles, so
        association uses explicit slot markers and order-zip instead.
    """
    quests: list[Quest] = []
    if not rows:
        return quests

    for r in rows:
        r["text"] = " ".join(r["text"].split())

    NOISE_SUBSTRINGS = [
        "completion rewards",
        "you can claim a new quest",
        "free a slot to receive it",
    ]
    NOISE_RE = re.compile(
        r"^[+·•x]\s*\d+"
        r"|^x\s*\d+$"
        r"|^\d+\s*(cowoncy|box|crate|gem|token|essence|candy|lootbox|currency)$",
        re.IGNORECASE,
    )
    SLOT_RE = re.compile(r"^(\d{1,2})\s*\.\s*(?!\d)(.*)$")
    FRAC_RE = re.compile(r"(\d{1,7})\s*/\s*(\d{1,7})")

    infos: list[dict] = []
    for idx, r in enumerate(rows):
        text = r["text"]
        low = text.lower()
        slot_m = SLOT_RE.match(text)
        infos.append({
            "idx": idx,
            "top": float(r["top"]),
            "text": text,
            "slot": int(slot_m.group(1)) if slot_m and int(slot_m.group(1)) <= 12 else None,
            "fracs": [(int(c), int(t)) for c, t in FRAC_RE.findall(text)],
            "tokens": [t for t in text.split() if _is_title_token(t)],
            "noise": (
                any(ns in low for ns in NOISE_SUBSTRINGS)
                or bool(NOISE_RE.match(text))
                or (FRAC_RE.search(text) is None
                    and re.search(r"\+\s*[\dOo]", text) is not None)
                or bool(r.get("completed"))
                or text.strip().upper() == "COMPLETED"
            ),
            "rewards": _row_rewards(r),
            "completed": bool(r.get("completed")) or text.strip().upper() == "COMPLETED",
            "banner": (
                ("you can claim" in low)
                or ("free a slot" in low)
                or low.startswith("free ")
            ),
        })

    parsed = _parse_quests_positional(infos) if positional else _parse_quests_reading_order(infos)
    parsed.sort(key=lambda q: q.index)
    return parsed


def _parse_quests_reading_order(infos: list[dict]) -> list[Quest]:
    """
    Reading-order mode (synthetic rows from ParsedText): quests are anchored on
    explicit slot markers ("1." / "2."), titles are assembled from continuation
    rows, and leftover fractions are assigned in top→bottom order (order-zip).
    """
    quest_idx = [
        info["idx"]
        for info in infos
        if (info["slot"] is not None and not info["noise"]) or (info["tokens"] and info["fracs"] and not info["noise"])
    ]

    if not quest_idx:
        return []

    titles: dict[int, str] = {}
    for idx in quest_idx:
        info = infos[idx]
        parts = list(info["tokens"])
        for j in range(idx + 1, len(infos)):
            if j in quest_idx:
                break
            rj = infos[j]
            if rj["banner"]:
                break
            if rj["noise"] or not rj["tokens"]:
                continue
            parts.extend(rj["tokens"])
        title = " ".join(parts).strip()
        if not title:
            log.warning("autoquest OCR: dropped quest slot %d — illegible title.", info["slot"] or 0)
            continue
        titles[idx] = title

    ordered = sorted((idx for idx in quest_idx if idx in titles), key=lambda i: infos[i]["top"])
    used: set[int] = set()
    next_free = 1
    quests_acc: list[dict] = []
    for idx in ordered:
        slot = infos[idx]["slot"]
        if slot is not None and slot not in used:
            index = slot
        else:
            while next_free in used:
                next_free += 1
            index = next_free
            next_free += 1
        used.add(index)
        quests_acc.append({"index": index, "title": titles[idx], "cur": 0, "tgt": 0, "idx": idx, "rewards": []})

    for q in quests_acc:
        if infos[q["idx"]]["fracs"]:
            q["cur"], q["tgt"] = infos[q["idx"]]["fracs"][0]
    _assign_row_rewards(quests_acc, infos)
    _mark_completed(quests_acc, infos)

    remaining = [
        (info["idx"], cur, tgt)
        for info in infos
        if info["idx"] not in quest_idx
        for cur, tgt in info["fracs"]
    ]

    unbound = [q for q in quests_acc if q["tgt"] == 0]
    if remaining and unbound:
        if len(remaining) == len(unbound):
            rem_sorted = sorted(remaining, key=lambda x: infos[x[0]]["top"])
            unbound_sorted = sorted(unbound, key=lambda q: infos[q["idx"]]["top"])
            for q, (_ri, cur, tgt) in zip(unbound_sorted, rem_sorted, strict=True):
                q["cur"], q["tgt"] = cur, tgt
        else:
            for ri, cur, tgt in sorted(remaining, key=lambda x: infos[x[0]]["top"]):
                cand = None
                for q in sorted(unbound, key=lambda q: infos[q["idx"]]["top"], reverse=True):
                    if infos[q["idx"]]["idx"] < ri:
                        cand = q
                        break
                if cand:
                    cand["cur"], cand["tgt"] = cur, tgt
                    unbound = [q for q in quests_acc if q["tgt"] == 0]

    return [
        Quest(index=q["index"], text=q["title"], current=q["cur"], target=q["tgt"], rewards=q.get("rewards", []), completed=bool(q.get("completed", False)))
        for q in quests_acc
    ]


def _parse_quests_positional(infos: list[dict]) -> list[Quest]:
    """
    Positional mode (overlay rows with real coordinates): every non-noise row
    with a slot marker or title tokens is a quest row.  A fraction binds to the
    nearest quest row above it (band association), refusing to cross a banner.
    Quest rows that end up with no progress are dropped — a transient OCR miss
    is cheaper to re-check next cycle than to act on a target-less quest.
    """
    quest_idx = [
        i["idx"] for i in infos
        if not i["noise"] and (i["slot"] is not None or i["tokens"])
    ]
    if not quest_idx:
        return []

    titles = {i: " ".join(infos[i]["tokens"]).strip() for i in quest_idx}
    quest_idx = [i for i in quest_idx if titles[i]]
    for idx in quest_idx:
        if not titles[idx]:
            log.warning("autoquest OCR: dropped quest row %d — illegible title.", idx)

    used: set[int] = set()
    next_free = 1
    quests_acc: list[dict] = []
    for idx in sorted(quest_idx, key=lambda i: infos[i]["top"]):
        slot = infos[idx]["slot"]
        if slot is not None and slot not in used:
            index = slot
        else:
            while next_free in used:
                next_free += 1
            index = next_free
            next_free += 1
        used.add(index)
        quests_acc.append({"index": index, "title": titles[idx], "cur": 0, "tgt": 0, "idx": idx, "rewards": []})

    for q in quests_acc:
        if infos[q["idx"]]["fracs"]:
            q["cur"], q["tgt"] = infos[q["idx"]]["fracs"][0]
    _assign_row_rewards(quests_acc, infos)
    _mark_completed(quests_acc, infos)

    remaining = [
        (info["idx"], info["top"], cur, tgt)
        for info in infos
        if info["idx"] not in quest_idx
        for cur, tgt in info["fracs"]
    ]
    unbound = [q for q in quests_acc if q["tgt"] == 0]
    for _ri, rtop, cur, tgt in sorted(remaining, key=lambda x: x[1]):
        cand = None
        for q in sorted(unbound, key=lambda q: infos[q["idx"]]["top"], reverse=True):
            if infos[q["idx"]]["top"] < rtop:
                between = [infos[j] for j in range(q["idx"] + 1, _ri)]
                if any(b["banner"] for b in between):
                    break
                cand = q
                break
        if cand:
            cand["cur"], cand["tgt"] = cur, tgt
            unbound = [q for q in quests_acc if q["tgt"] == 0]

    complete = []
    for q in quests_acc:
        if q["tgt"] == 0:
            if q.get("completed"):
                log.info("autoquest OCR: keeping completed quest row %d (badge found).", q["idx"])
                complete.append(q)
                continue
            log.warning("autoquest OCR: dropped quest row %d — no progress found.", q["idx"])
            continue
        complete.append(q)
    return [
        Quest(index=q["index"], text=q["title"], current=q["cur"], target=q["tgt"], rewards=q.get("rewards", []), completed=bool(q.get("completed", False)))
        for q in complete
    ]


def _parse_timer_from_texts(texts: list[str]) -> int | None:
    """
    Parse the reset timer from TextDisplay content strings.
    OWO embeds the timestamp as a Discord tag: <t:UNIX:R>
    Returns seconds until that timestamp, or None.
    """
    combined = " ".join(texts)
    m = re.search(r"<t:(\d+):[^>]+>", combined)
    if m:
        epoch = int(m.group(1))
        return max(0, epoch - int(time.time()))
    m2 = re.search(
        r"next quest(?:\s+in)?:?\s*(?:(\d+)H\s*)?(?:(\d+)M\s*)?(?:(\d+)S)?",
        combined, re.IGNORECASE,
    )
    if m2 and any(m2.groups()):
        return (
            (int(m2.group(1)) if m2.group(1) else 0) * 3600 +
            (int(m2.group(2)) if m2.group(2) else 0) * 60  +
            (int(m2.group(3)) if m2.group(3) else 0)
        )
    return None



_instance: "AutoQuest | None" = None


def get_instance() -> "AutoQuest | None":
    """Return the loaded cog, or None before the cog is added to the bot."""
    return _instance


class AutoQuest(commands.Cog):
    def __init__(self, bot: commands.Bot):
        global _instance
        self.bot = bot

        self.quests: list[Quest]     = []
        self.next_quest_secs: int | None = None

        self._reset_at: float | None = None
        self._reset_deadline: float | None = None
        self._waiting_for_reset      = False
        self._refresh_lock = asyncio.Lock()

        self._owoq_posted = False

        self._loaded  = False
        self._channel: discord.TextChannel | None = None

        self._tick_count             = 0
        passive_low, passive_high = config.get(
            "quests.passive_cycles",
            (PASSIVE_CHECK_CYCLE_MIN, PASSIVE_CHECK_CYCLE_MAX),
        )
        self._next_passive_check_at  = random.randint(passive_low, passive_high)

        self._social_task: asyncio.Task | None = None

        self._last_wq_msg: discord.Message | None = None
        self._last_wq_raw: dict | None = None

        self._claim_pending = False
        self._last_check_at: float | None = None

        self._planned: list[str] = []

        self._rerolled_today: set[int] = set()
        self._reroll_date:    str      = ""
        self._load_reroll_state()
        _instance = self


    async def cog_load(self):
        self._social_task = asyncio.create_task(self._social_check_loop())

    async def cog_unload(self):
        global _instance
        if _instance is self:
            _instance = None
        if self._social_task and not self._social_task.done():
            self._social_task.cancel()


    async def _social_check_loop(self):
        """
        Every 6 hours, refresh wq to see if friends finished social quests.
        If they're done and new ones appeared, post owoq for the new ones.
        """
        await self.bot.wait_until_ready()
        while self._channel is None:
            await asyncio.sleep(60)

        while True:
            low, high = config.get(
                "quests.social_interval_secs",
                (SOCIAL_CHECK_INTERVAL_SECS_MIN, SOCIAL_CHECK_INTERVAL_SECS_MAX),
            )
            sleep_time = random.randint(low, high)
            log.info("autoquest: next social check in ~%s", _fmt(sleep_time))
            await asyncio.sleep(sleep_time)

            if not config.get("quests.enabled", ENABLED_DEFAULT):
                log.info("autoquest: disabled — skipping social check.")
                continue

            if self._waiting_for_reset:
                log.info("autoquest: 6h social check skipped (in reset-wait).")
                continue

            log.info("autoquest: 6h social check...")
            ok = await self._refresh(self._channel)
            if not ok:
                continue

            if not self.quests:
                self._enter_reset_wait()
                continue

            social_outstanding = [
                q for q in self.quests
                if q.kind in SOCIAL_KINDS and not q.done
            ]
            if social_outstanding:
                if not self._owoq_posted:
                    await self._post_owoq(self._channel)
                else:
                    log.info(
                        "autoquest: %d social quest(s) still active — "
                        "owoq already posted this cycle.",
                        len(social_outstanding),
                    )
            else:
                log.info("autoquest: all social quests resolved at 6h check.")


    async def _send(self, channel: discord.TextChannel, content: str) -> bool:
        try:
            import main

            main_send = getattr(main, "send", None)
            if callable(main_send):
                await main_send(channel, content)
            else:
                hold = getattr(main, "wait_for_captcha_hold", None)
                if callable(hold):
                    await hold()
                await channel.send(content)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("autoquest: send failed for %r — %s", content, e)
            return False
        log.info("autoquest: sent %r", content)
        return True

    async def _quest_send(
        self,
        channel: discord.TextChannel,
        content: str,
        dry_run: bool | None = None,
    ) -> bool:
        """Send one value-spending quest command, or log it in a dry run."""
        if dry_run is None:
            dry_run = bool(config.get("quests.dry_run", DRY_RUN_DEFAULT))
        if dry_run:
            self._planned.append(content)
            del self._planned[:-PLANNED_LIMIT]
            log.info("autoquest: dry run — would send %r", content)
            try:
                await shared_state.add_event(
                    "quest",
                    f"dry run — would send {content}",
                    "info",
                    {"command": content},
                )
            except Exception:
                log.warning("autoquest: could not record the dry-run event")
            return True
        return await self._send(channel, content)

    async def _wait_for_wq_response(
        self, channel: discord.TextChannel, timeout: float = WQ_RESPONSE_TIMEOUT
    ) -> tuple[discord.Message | None, dict | None]:
        """
        Wait for the OWO wq response, handling both:
          - components_v2 format (new wq — MediaGallery with quest-rows image)
          - embed format (legacy wq — embed containing 'quest')

        Returns (discord.Message | None, raw_dict | None).
        raw_dict is populated for components_v2 only.

        Detection strategy
        ──────────────────
        The wait_for check predicate runs SYNCHRONOUSLY at dispatch time, before
        on_socket_raw_receive has had a chance to populate _raw_message_cache.
        Reading the cache inside the predicate therefore always returns None for
        new messages.

        Instead we use Discord's IS_COMPONENTS_V2 message flag (value 32768),
        which is already present on the parsed Message object, to identify the
        new wq format.  After the message is accepted we yield briefly so that
        on_socket_raw_receive can complete, then inspect the cached component
        tree.  A components-v2 reply that does not contain the quest-rows image
        belongs to another command such as wcl or wlb, so we keep waiting.
        """
        IS_COMPONENTS_V2_FLAG = 32768

        def _is_v2(m: discord.Message) -> bool:
            flags_value = getattr(getattr(m, "flags", None), "value", 0)
            if not isinstance(flags_value, int):
                flags_value = 0
            return bool(flags_value & IS_COMPONENTS_V2_FLAG)

        seen_ids: set[int] = set()
        deadline = time.monotonic() + timeout

        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                log.warning("autoquest: wq timed out waiting for response.")
                return None, None

            def _check(m: discord.Message, seen=seen_ids) -> bool:
                if m.author.id != OWO_BOT_ID or m.channel.id != channel.id:
                    return False
                if m.id in seen:
                    return False
                if _is_v2(m):
                    return True
                if m.embeds:
                    desc = m.embeds[0].description or ""
                    return "quest" in desc.lower()
                return False

            try:
                msg = await self.bot.wait_for(
                    "message", check=_check, timeout=remaining
                )
            except TimeoutError:
                log.warning("autoquest: wq timed out waiting for response.")
                return None, None

            if _is_v2(msg):
                poll_timeout = min(
                    WQ_CACHE_POLL_TIMEOUT,
                    max(0.0, deadline - time.monotonic()),
                )
                raw = await _wait_for_raw_cache(
                    self.bot, msg.id, timeout=poll_timeout
                )
                if raw and _is_wq_components_v2(raw):
                    return msg, raw
                if raw:
                    log.info(
                        "autoquest: ignored unrelated components-v2 message %s.",
                        msg.id,
                    )
                    seen_ids.add(msg.id)
                    continue
            return msg, None

    async def _process_wq_components(self, channel: discord.TextChannel, msg: discord.Message, raw: dict):
        texts = _collect_text_displays(raw.get("components", []))
        combined_text = " ".join(texts).lower()
        self._set_reset_timer(_parse_timer_from_texts(texts))

        if "finished all of your quests" in combined_text:
            log.info("autoquest: All quests are finished! Waiting for reset.")
            self.quests = []
            self._claim_pending = False
            return

        claim_btn = self._find_component(raw.get("components", []), "quests:claim")
        self._claim_pending = bool(
            claim_btn and not claim_btn.get("disabled", False)
        )
        dry_run = bool(config.get("quests.dry_run", DRY_RUN_DEFAULT))
        if (
            dry_run
            and self._claim_pending
            and config.get("quests.claim_enabled", CLAIM_ENABLED_DEFAULT)
        ):
            log.info("autoquest: dry run — would claim completed quests.")
            try:
                await shared_state.add_event(
                    "quest",
                    "dry run — would claim completed quests",
                    "info",
                    {"action": "quests:claim"},
                )
            except Exception:
                log.warning("autoquest: could not record the dry-run claim")
            self._claim_pending = False
        if (
            config.get("quests.claim_enabled", CLAIM_ENABLED_DEFAULT)
            and self._claim_pending
        ):
            log.info("autoquest: quests:claim button is available! Clicking it...")
            claimed = await self._interact(
                channel, msg.id, msg.flags.value, 2, "quests:claim"
            )
            if claimed:
                self._claim_pending = False
                await asyncio.sleep(2.0)
                log.info(
                    "autoquest: Quests claimed, setting all quests to done (empty list)."
                )
                self.quests = []
                return
            log.warning("autoquest: claim failed — keeping the current quest list.")

        img_url = _find_quest_image_url(raw.get("components", []))
        if img_url:
            session  = getattr(self.bot, "session", None)

            if session:
                log.info("autoquest OCR: parsing quest-rows image...")
                rows, _ocr_text = await _ocr_image_url(session, img_url)
                if rows:
                    log.info("── WQ OCR Rows ──")
                    for r in rows:
                        log.info("  (top=%s,left=%s) %r", r["top"], r["left"], r["text"])
                    parsed = [q for q in _parse_quests_from_rows(rows, positional=True) if q.text.strip()]
                else:
                    log.warning("autoquest OCR: empty result — quest list unchanged.")
                    return
                if parsed:
                    if len(parsed) < len(self.quests):
                        log.warning(
                            "autoquest OCR: dropped %d quest(s) with empty/illegible titles.",
                            len(self.quests) - len(parsed),
                        )
                    self.quests = parsed
                else:
                    log.warning(
                        "autoquest OCR: parse produced no quests — keeping previous quest list."
                    )
            else:
                log.warning("autoquest OCR: no aiohttp session — cannot parse quest image.")
        else:
            log.warning("autoquest: no quest-rows image URL found in components_v2.")

    def _set_reset_timer(self, secs: int | None):
        """Store the reset countdown and its wall-clock deadline."""
        self.next_quest_secs = secs
        self._reset_deadline = (time.time() + secs) if secs is not None else None

    def _reset_remaining(self) -> int | None:
        """Return the seconds left until the quest reset, or None."""
        deadline = getattr(self, "_reset_deadline", None)
        if deadline is not None:
            return max(0, int(deadline - time.time()))
        return getattr(self, "next_quest_secs", None)

    def _get_refresh_lock(self) -> asyncio.Lock:
        """Return the shared refresh lock, creating it on first use."""
        lock = getattr(self, "_refresh_lock", None)
        if lock is None:
            lock = asyncio.Lock()
            self._refresh_lock = lock
        return lock

    async def _refresh(self, channel: discord.TextChannel) -> bool:
        """Refresh the quest list under the shared refresh lock."""
        async with self._get_refresh_lock():
            return await self._refresh_inner(channel)

    async def _refresh_inner(self, channel: discord.TextChannel) -> bool:
        """
        Send wq and parse the response (components_v2 or legacy embed).
        Caller must hold _refresh_lock. Returns True on success.
        """
        if not await self._send(channel, "wq"):
            return False

        msg, raw = await self._wait_for_wq_response(channel)
        if msg is None:
            return False

        self._last_wq_msg = msg
        self._last_wq_raw = raw

        if raw is not None:
            await self._process_wq_components(channel, msg, raw)

        elif msg.embeds:
            embed = msg.embeds[0]
            self.quests = _parse_quests_from_embed(embed.description or "")
            footer_text = (embed.footer.text or "") if embed.footer else ""
            self._set_reset_timer(_parse_timer_legacy(footer_text))

        self._loaded = True
        self._last_check_at = time.time()

        log.info("autoquest: %d quest(s):", len(self.quests))
        for q in self.quests:
            log.info("  %s  [%s]", q, "✅" if q.done else f"{q.remaining} left")
        if self.next_quest_secs is not None:
            log.info("autoquest: reset in %s", _fmt(self.next_quest_secs))

        return True

    def _enter_reset_wait(self):
        self._waiting_for_reset = True
        buffer = random.randint(*RESET_BUFFER_SECS)
        remaining = self._reset_remaining()
        if remaining is not None:
            self._reset_at = time.monotonic() + remaining + buffer
            log.info(
                "autoquest: 0 quests — waiting %s (+%ds buffer).",
                _fmt(remaining), buffer,
            )
        else:
            self._reset_at = time.monotonic() + 3600
            log.warning("autoquest: 0 quests, no timer — retrying in 1h.")

    def _reset_passive_counter(self):
        low, high = config.get(
            "quests.passive_cycles",
            (PASSIVE_CHECK_CYCLE_MIN, PASSIVE_CHECK_CYCLE_MAX),
        )
        self._next_passive_check_at = (
            self._tick_count + random.randint(low, high)
        )


    def _load_reroll_state(self):
        """Load today's rerolled-slot set from disk. Resets automatically on a new day."""
        today = _pacific_today()
        try:
            with open(REROLL_STATE_FILE) as f:
                data = json.load(f)
            if not isinstance(data, dict):
                log.warning("autoquest: reroll state is not an object — resetting it.")
                self._reroll_date    = today
                self._rerolled_today = set()
                return
            if data.get("date") == today:
                slots = set()
                raw_slots = data.get("rerolled", [])
                if isinstance(raw_slots, (list, tuple, set)):
                    for slot in raw_slots:
                        try:
                            slots.add(int(slot))
                        except (TypeError, ValueError):
                            continue
                self._reroll_date    = today
                self._rerolled_today = slots
                log.info(
                    "autoquest: reroll state loaded — date=%s, already rerolled slots=%s",
                    today, self._rerolled_today,
                )
            else:
                self._reroll_date    = today
                self._rerolled_today = set()
                log.info("autoquest: new day — reroll quota reset.")
        except (FileNotFoundError, json.JSONDecodeError, TypeError, ValueError, OSError):
            self._reroll_date    = today
            self._rerolled_today = set()

    def _save_reroll_state(self):
        """Persist today's rerolled-slot set to disk."""
        today = _pacific_today()
        try:
            tmp_path = REROLL_STATE_FILE + ".tmp"
            with open(tmp_path, "w") as f:
                json.dump({"date": today, "rerolled": sorted(self._rerolled_today)}, f)
            os.replace(tmp_path, REROLL_STATE_FILE)
        except OSError as e:
            log.warning("autoquest: could not save reroll state — %s", e)

    def _check_day_rollover(self):
        """If the Pacific date changed since last check, reset the daily reroll quota."""
        today = _pacific_today()
        if today != self._reroll_date:
            log.info(
                "autoquest: day changed (%s → %s) — reroll quota reset.",
                self._reroll_date, today,
            )
            self._reroll_date    = today
            self._rerolled_today = set()
            self._save_reroll_state()

    def _wants_reroll(self, quest: Quest) -> bool:
        """Return True if this quest should be rerolled (and hasn't been yet today)."""
        if not config.get("quests.reroll_enabled", REROLL_UNKNOWN_DEFAULT):
            return False
        self._check_day_rollover()
        if quest.index in self._rerolled_today:
            return False
        if quest.kind == "unknown":
            return True
        help_channel_id = config.get(
            "quests.help_channel_id", HELP_CHANNEL_ID_DEFAULT
        )
        if quest.kind in SOCIAL_KINDS and not help_channel_id:
            return True
        t = quest.text.lower()
        return any(pat.lower() in t for pat in REROLL_LIST)

    def _find_component(self, components, target_id):
        for comp in components:
            if comp.get("custom_id") == target_id:
                return comp
            res = self._find_component(comp.get("components", []), target_id)
            if res:
                return res
        return None

    async def _interact(self, channel: discord.TextChannel, m_id: int, m_flags: int, c_type: int, c_id: str, values: list[str] | None = None):
        guild_id = str(channel.guild.id) if hasattr(channel, "guild") and channel.guild else None
        req_json = {
            "type": 3,
            "application_id": str(OWO_BOT_ID),
            "channel_id": str(channel.id),
            "message_id": str(m_id),
            "session_id": self.bot.ws.session_id,
            "message_flags": m_flags,
            "data": {"component_type": c_type, "custom_id": c_id},
        }
        if guild_id:
            req_json["guild_id"] = guild_id
        if values is not None:
            req_json["data"]["values"] = values

        headers = getattr(self.bot, "local_headers", None)
        if not headers:
            headers = {"Authorization": self.bot.token, "Content-Type": "application/json"}

        try:
            http = _get_interact_session()
            async with http.post(
                "https://discord.com/api/v9/interactions",
                json=req_json,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=INTERACT_TIMEOUT_SECONDS),
            ) as resp:
                if resp.status != 204:
                    log.error(
                        "autoquest: interaction failed HTTP %d: %s",
                        resp.status, await resp.text(),
                    )
                    return False
                return True
        except (TimeoutError, aiohttp.ClientError, OSError) as e:
            log.warning("autoquest: interaction failed — %s", e)
            return False

    async def _maybe_reroll_quests(self, channel: discord.TextChannel):
        """Reroll under the shared refresh lock. Claim runs in this lock too."""
        async with self._get_refresh_lock():
            await self._maybe_reroll_quests_locked(channel)

    async def _maybe_reroll_quests_locked(self, channel: discord.TextChannel):
        """
        Reroll quests that match REROLL_LIST or are 'unknown'.
        Each slot can only be rerolled once per calendar day.
        After any reroll the quest list is refreshed automatically.
        """
        if not config.get("quests.reroll_enabled", REROLL_UNKNOWN_DEFAULT):
            return
        to_reroll = [q for q in self.quests if self._wants_reroll(q)]
        if not to_reroll:
            return
        if bool(config.get("quests.dry_run", DRY_RUN_DEFAULT)):
            log.info(
                "autoquest: dry run — would reroll %d quest(s).", len(to_reroll)
            )
            try:
                await shared_state.add_event(
                    "quest",
                    f"dry run — would reroll {len(to_reroll)} quest(s)",
                    "info",
                    {"action": "quests:rr", "count": len(to_reroll)},
                )
            except Exception:
                log.warning("autoquest: could not record the dry-run reroll")
            return

        if any(not q.text.strip() for q in self.quests):
            log.warning("autoquest: skipping reroll — quest parse looked unreliable (empty title).")
            return

        msg = getattr(self, "_last_wq_msg", None)
        if not msg:
            return

        rerolled_any = False

        for quest in to_reroll:
            if quest.kind == "unknown":
                log.warning(
                    "autoquest: unknown quest [%d] %r — logging to %s and rerolling.",
                    quest.index, quest.text, UNKNOWN_QUESTS_FILE,
                )
                try:
                    with open(UNKNOWN_QUESTS_FILE, "a", encoding="utf-8") as f:
                        f.write(f"{quest.text}\n")
                except OSError as e:
                    log.warning("autoquest: could not write to %s — %s", UNKNOWN_QUESTS_FILE, e)
            else:
                log.info(
                    "autoquest: quest [%d] %r matches reroll list — rerolling.",
                    quest.index, quest.text,
                )

            await asyncio.sleep(_jitter(*PRE_TICK_DELAY_MS))

            raw = getattr(self.bot, "_raw_message_cache", {}).get(str(msg.id))
            if not raw:
                raw = getattr(self, "_last_wq_raw", {})

            btn_rr = self._find_component(raw.get("components", []), "quests:rr")
            if not btn_rr:
                log.warning("autoquest: could not find quests:rr button in raw components.")
                continue

            log.info("autoquest: clicking quests:rr...")
            success = await self._interact(channel, msg.id, msg.flags.value, 2, "quests:rr")
            if not success:
                continue

            raw_edited = None
            select = None
            for _ in range(30):
                await asyncio.sleep(0.3)
                raw_edited = getattr(self.bot, "_raw_message_cache", {}).get(str(msg.id), {})
                select = self._find_component(raw_edited.get("components", []), "quests:select")
                if select:
                    break

            if not select:
                log.warning("autoquest: timeout waiting for quests:select menu.")
                continue

            val_to_select = None
            for opt in select.get("options", []):
                opt_label = opt.get("label", "")
                if quest.text in opt_label or opt_label.startswith(f"{quest.index}."):
                    val_to_select = opt.get("value")
                    break

            if val_to_select is not None:
                log.info("autoquest: choosing option '%s' on quests:select...", val_to_select)
                success = await self._interact(channel, msg.id, msg.flags.value, 3, "quests:select", [val_to_select])
                if not success:
                    continue
            else:
                log.warning("autoquest: could not find option for quest %d in select menu.", quest.index)
                continue

            confirm_btn = None
            for _ in range(30):
                await asyncio.sleep(0.3)
                raw_edited2 = getattr(self.bot, "_raw_message_cache", {}).get(str(msg.id), {})
                btn = self._find_component(raw_edited2.get("components", []), "quests:confirm")
                if btn and not btn.get("disabled", False):
                    confirm_btn = btn
                    break

            if not confirm_btn:
                log.warning("autoquest: timeout waiting for quests:confirm button to enable.")
                continue

            log.info("autoquest: clicking quests:confirm...")
            success = await self._interact(channel, msg.id, msg.flags.value, 2, "quests:confirm")
            if success:
                log.info("autoquest: successfully rerolled quest %d.", quest.index)
                self._rerolled_today.add(quest.index)
                self._save_reroll_state()
                rerolled_any = True
                await asyncio.sleep(_jitter(2_000, 4_000))

        if rerolled_any:
            log.info("autoquest: parsing new quests from edited message after reroll(s)...")
            await asyncio.sleep(_jitter(1_500, 3_000))
            raw = getattr(self.bot, "_raw_message_cache", {}).get(str(msg.id))
            if raw:
                await self._process_wq_components(channel, msg, raw)
                log.info("autoquest: %d quest(s) after reroll:", len(self.quests))
                for q in self.quests:
                    log.info("  %s  [%s]", q, "✅" if q.done else f"{q.remaining} left")
            else:
                log.warning("autoquest: could not get updated message after reroll, fetching wq...")
                await self._refresh_inner(channel)


    async def _post_owoq(self, channel: discord.TextChannel):
        """
        Post a single 'owoq' in the help channel.
        Covers ALL social quests regardless of how many there are.
        """
        help_channel_id = config.get(
            "quests.help_channel_id", HELP_CHANNEL_ID_DEFAULT
        )
        if not help_channel_id:
            log.info("autoquest: no help channel set - skipping owoq")
            return
        help_ch = self.bot.get_channel(help_channel_id)
        if help_ch is None:
            try:
                help_ch = await self.bot.fetch_channel(help_channel_id)
            except Exception as e:
                log.warning("autoquest: can't fetch help channel — %s", e)
                return

        await asyncio.sleep(_jitter(1_500, 3_500))
        sent = await self._quest_send(help_ch, "owoq")
        if not sent:
            return
        self._owoq_posted = True

        social_quests = [q for q in self.quests if q.kind in SOCIAL_KINDS and not q.done]
        log.info(
            "autoquest: posted owoq in #%s (covers %d social quest(s): %s)",
            getattr(help_ch, "name", "?"),
            len(social_quests),
            [q.index for q in social_quests],
        )


    async def _tick_gamble(self, channel: discord.TextChannel, quests: list[Quest]):
        await asyncio.sleep(_jitter(*PRE_TICK_DELAY_MS))
        first = await self._quest_send(channel, "ws 1")
        await asyncio.sleep(_jitter(*INTRA_TICK_GAP_MS))
        second = await self._quest_send(channel, "wcf 1")
        if not (first and second):
            log.warning("autoquest: gamble send failed — progress not advanced")
            return
        for q in quests:
            q.session_ticks += 1
            log.info("autoquest: gamble quest %d — %d/%d (%d left)",
                     q.index, q.effective_progress, q.target, q.remaining)

    async def _tick_owo(self, channel: discord.TextChannel, quests: list[Quest]):
        await asyncio.sleep(_jitter(*PRE_TICK_DELAY_MS))
        sent = await self._quest_send(channel, "owo")
        if not sent:
            log.warning("autoquest: owo send failed — progress not advanced")
            return
        for q in quests:
            q.session_ticks += 1
            log.info("autoquest: owo quest %d — %d/%d (%d left)",
                     q.index, q.effective_progress, q.target, q.remaining)

    async def _tick_action_give(self, channel: discord.TextChannel, quests: list[Quest]):
        await asyncio.sleep(_jitter(*PRE_TICK_DELAY_MS))
        target = config.get("quests.action_target", ACTION_TARGET)
        sent = await self._quest_send(channel, f"w hug {target}")
        if not sent:
            log.warning("autoquest: action send failed — progress not advanced")
            return
        for q in quests:
            q.session_ticks += 1
            log.info("autoquest: action_give quest %d — %d/%d (%d left)",
                     q.index, q.effective_progress, q.target, q.remaining)


    def snapshot(self) -> dict:
        """Return the last quest list, today's reroll state, and the claim flag.

        Read only.  The web page calls this on every poll.
        """
        return {
            "quests": quest_rows(self.quests),
            "reroll": reroll_summary(self._reroll_date, self._rerolled_today),
            "claim_pending": bool(self._claim_pending),
            "loaded": bool(self._loaded),
            "waiting_for_reset": bool(self._waiting_for_reset),
            "next_quest_secs": self._reset_remaining(),
            "ticks": int(self._tick_count),
            "last_check": self._last_check_at,
            "planned": list(self._planned[-PLANNED_LIMIT:]),
        }

    async def check_now(self, channel) -> dict:
        """Run the existing quest check once: send wq and parse the reply."""
        if channel is None:
            channel = self._channel
        if channel is None:
            return {"ok": False, "quests": 0, "state": self.snapshot()}
        ok = await self._refresh(channel)
        return {
            "ok": bool(ok),
            "quests": len(self.quests),
            "state": self.snapshot(),
        }


    async def tick(self, channel: discord.TextChannel):
        """
        Called by run_loop after maybe_extra(), before the cycle sleep.
        Handles all quest types in one pass.
        """
        if not config.get("quests.enabled", ENABLED_DEFAULT):
            return

        if self._channel is None:
            self._channel = channel

        if not self._loaded:
            log.info("autoquest: first tick — fetching quests...")
            await asyncio.sleep(_jitter(1_000, 2_500))
            await self._refresh(channel)
            if not self.quests:
                self._enter_reset_wait()
                return
            await self._handle_new_quests(channel)
            return

        if self._waiting_for_reset:
            remaining = (self._reset_at or 0.0) - time.monotonic()
            if remaining > 0:
                log.info("autoquest: reset-wait — ~%s left.", _fmt(int(remaining)))
                return

            log.info("autoquest: reset timer up — checking for new quests...")
            await asyncio.sleep(_jitter(2_000, 5_000))
            ok = await self._refresh(channel)
            if not ok:
                return

            if not self.quests:
                log.warning("autoquest: still no quests — retrying in 10m.")
                self._reset_at = time.monotonic() + 600
                return

            self._waiting_for_reset = False
            self._reset_at          = None
            await self._handle_new_quests(channel)
            return

        if not self.quests:
            self._enter_reset_wait()
            return

        self._tick_count += 1

        gamble_quests = [q for q in self.quests if q.kind == "gamble" and not q.done]
        if gamble_quests:
            await self._tick_gamble(channel, gamble_quests)

        owo_quests = [q for q in self.quests if q.kind == "owo" and not q.done]
        if owo_quests:
            await self._tick_owo(channel, owo_quests)

        action_quests = [q for q in self.quests if q.kind == "action_give" and not q.done]
        if action_quests:
            await self._tick_action_give(channel, action_quests)

        has_social = any(
            q.kind in SOCIAL_KINDS and not q.done for q in self.quests
        )
        if has_social and not self._owoq_posted:
            await self._post_owoq(channel)

        has_passive = any(
            q.kind in PASSIVE_KINDS and not q.done for q in self.quests
        )
        if has_passive and self._tick_count >= self._next_passive_check_at:
            log.info(
                "autoquest: passive quest check at cycle %d...", self._tick_count
            )
            await asyncio.sleep(_jitter(*PRE_TICK_DELAY_MS))
            await self._refresh(channel)
            self._reset_passive_counter()
            log.info(
                "autoquest: next passive check at cycle %d.",
                self._next_passive_check_at,
            )

        just_done = [
            q for q in self.quests
            if q.kind in ACTIVE_KINDS and q.done
        ]
        if just_done:
            log.info(
                "autoquest: quest(s) %s complete — refreshing wq...",
                [q.index for q in just_done],
            )
            await asyncio.sleep(_jitter(2_500, 5_000))
            await self._refresh(channel)

            if not self.quests:
                self._enter_reset_wait()
                return

            await self._handle_new_quests(channel)


    async def _handle_new_quests(self, channel: discord.TextChannel):
        """
        Reset per-cycle state and handle new quests:
          1. Reroll any quest on REROLL_LIST or classified as 'unknown'
             (once per calendar day per slot, quota persisted across restarts).
          2. Post owoq if any social quest is active.
        """
        self._owoq_posted = False
        self._reset_passive_counter()

        await self._maybe_reroll_quests(channel)

        for q in self.quests:
            if q.kind == "unknown" and q.index in self._rerolled_today:
                log.warning(
                    "autoquest: quest [%d] still unknown after reroll — %r "
                    "(reroll quota for this slot used up today).",
                    q.index, q.text,
                )
            elif q.kind == "unknown":
                log.warning("autoquest: unrecognised quest kind — %r", q.text)
                try:
                    with open(UNKNOWN_QUESTS_FILE, "a", encoding="utf-8") as f:
                        f.write(f"{q.text}\n")
                except OSError as e:
                    log.warning("autoquest: could not write to %s — %s", UNKNOWN_QUESTS_FILE, e)

        has_social = any(q.kind in SOCIAL_KINDS and not q.done for q in self.quests)
        if has_social:
            await self._post_owoq(channel)



def _parse_quests_from_embed(description: str) -> list[Quest]:
    """Parse quests from the old embed description format."""
    quests: list[Quest] = []
    for block in re.split(r"(?=\*\*\d+\.)", description):
        header = re.match(r"\*\*(\d+)\.\s+(.+?)\*\*", block)
        if not header:
            continue
        prog = re.search(r"\[(\d+)/(\d+)\]", block)
        if not prog:
            continue
        quests.append(Quest(
            index   = int(header.group(1)),
            text    = header.group(2).strip(),
            current = int(prog.group(1)),
            target  = int(prog.group(2)),
        ))
    return quests


def _parse_timer_legacy(footer_text: str) -> int | None:
    """Parse 'next quest in: XH YM ZS' from an embed footer."""
    m = re.search(
        r"next quest in:\s*(?:(\d+)H\s*)?(?:(\d+)M\s*)?(?:(\d+)S)?",
        footer_text, re.IGNORECASE,
    )
    if not m or not any(m.groups()):
        return None
    return (
        (int(m.group(1)) if m.group(1) else 0) * 3600 +
        (int(m.group(2)) if m.group(2) else 0) * 60  +
        (int(m.group(3)) if m.group(3) else 0)
    )


async def setup(bot: commands.Bot):
    await bot.add_cog(AutoQuest(bot))
