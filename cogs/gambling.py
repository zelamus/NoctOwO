"""cogs/gambling.py — risk-managed OwO gambling.

The risk policy stays pure.  ``next_bet``, ``stop_reason``,
``blackjack_action`` and ``parse_result`` take plain values and return plain
values.  Only ``tick`` and ``run_once`` touch the bot, and they import
``main`` inside the function.

Dry run is the default.  A stop rule sends nothing.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time

from discord.ext import commands

from core import config, shared_state

log = logging.getLogger(__name__)

SECTION = "Gambling"

GAMES = ("coinflip", "slots", "blackjack")
STRATEGIES = ("flat", "martingale")

DEFAULT_GAME = "coinflip"
DEFAULT_STRATEGY = "flat"
DEFAULT_BASE_BET = 100
DEFAULT_MAX_BET = 1000
DEFAULT_MULTIPLIER = 2.0
DEFAULT_STOP_LOSS = 5000
DEFAULT_TAKE_PROFIT = 10000
DEFAULT_DAILY_LOSS_LIMIT = 20000
DEFAULT_COOLDOWN_SECS = 120
MIN_COOLDOWN_SECS = 30
MAX_COOLDOWN_SECS = 3600
MIN_BASE_BET = 1
MAX_BASE_BET = 100000
MIN_MAX_BET = 1
MAX_MAX_BET = 1000000
MIN_MULTIPLIER = 1.1
MAX_MULTIPLIER = 5.0
_SETTINGS_CACHE_SECS = 5.0

FIELDS = [
    dict(path="gambling.enabled", type="bool", default=False,
         label="Gambling", section=SECTION,
         help="Send OwO gambling commands on a cooldown."),
    dict(path="gambling.dry_run", type="bool", default=True,
         label="Dry run", section=SECTION,
         help="Log the bet command and send nothing."),
    dict(path="gambling.game", type="choice", default=DEFAULT_GAME,
         choices=[{"value": g, "label": g.title()} for g in GAMES],
         label="Game", section=SECTION,
         help="Coinflip, slots or blackjack."),
    dict(path="gambling.strategy", type="choice", default=DEFAULT_STRATEGY,
         choices=[
             {"value": "flat", "label": "Flat bet"},
             {"value": "martingale", "label": "Martingale"},
         ], label="Bet strategy", section=SECTION,
         help="Flat keeps the base bet. Martingale raises it after a loss."),
    dict(path="gambling.base_bet", type="int", default=DEFAULT_BASE_BET,
         min=MIN_BASE_BET, max=MAX_BASE_BET, label="Base bet",
         section=SECTION,
         help="Cowoncy per bet before the strategy changes it."),
    dict(path="gambling.max_bet", type="int", default=DEFAULT_MAX_BET,
         min=MIN_MAX_BET, max=MAX_MAX_BET, label="Maximum bet",
         section=SECTION,
         help="The strategy never bets above this amount."),
    dict(path="gambling.martingale_multiplier", type="float",
         default=DEFAULT_MULTIPLIER, min=MIN_MULTIPLIER, max=MAX_MULTIPLIER,
         step=0.1, label="Martingale multiplier", section=SECTION,
         help="Multiply the bet by this factor after each loss."),
    dict(path="gambling.stop_loss", type="int", default=DEFAULT_STOP_LOSS,
         min=0, label="Session stop loss", section=SECTION,
         help="Stop when the session net reaches this loss. 0 disables it."),
    dict(path="gambling.take_profit", type="int", default=DEFAULT_TAKE_PROFIT,
         min=0, label="Session take profit", section=SECTION,
         help="Stop when the session net reaches this gain. 0 disables it."),
    dict(path="gambling.daily_loss_limit", type="int",
         default=DEFAULT_DAILY_LOSS_LIMIT, min=0,
         label="Daily loss limit", section=SECTION,
         help="Stop for the day at this loss. 0 disables it."),
    dict(path="gambling.cooldown_secs", type="int",
         default=DEFAULT_COOLDOWN_SECS, min=MIN_COOLDOWN_SECS,
         max=MAX_COOLDOWN_SECS, label="Cooldown (s)", section=SECTION,
         help="Wait this long between automatic bets."),
]

config.register_fields(FIELDS)

_SUPERSCRIPT_MAP = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789")
_EMOJI_RE = re.compile(r"<a?:\w+:\d+>")
_MARKUP_RE = re.compile(r"[*_`|]+")

_OUTCOME_RE = re.compile(
    r"\b(?P<verb>won|win|lost|lose|gained|gain)\b"
    r"[^\n]{0,60}?"
    r"(?P<amount>\d[\d,]*)\s*(?:cowoncy|coin)",
    re.IGNORECASE,
)
_PUSH_RE = re.compile(
    r"\b(?:push|pushed|tie|tied|draw|drew)\b",
    re.IGNORECASE,
)
_AMOUNT_RE = re.compile(r"(?P<amount>\d[\d,]*)\s*(?:cowoncy|coin)", re.IGNORECASE)




def _to_int(value, default=None):
    """Return ``value`` as an int, or ``default`` when it is not a number."""
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else default
    if isinstance(value, str):
        text = value.strip().replace(",", "").replace(" ", "")
        if not text:
            return default
        try:
            return int(text)
        except ValueError:
            return default
    return default


def _to_float(value, default=None):
    """Return ``value`` as a float, or ``default`` when it is not a number."""
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip().replace(",", "")
        if not text:
            return default
        try:
            return float(text)
        except ValueError:
            return default
    return default


def _clamp(value, low, high):
    return max(low, min(high, value))


def _choice(value, choices, default):
    text = str(value or "").strip().lower()
    return text if text in choices else default


def _clean_text(text):
    """Normalize markup, emoji tokens and superscript digits."""
    raw = str(text or "")
    raw = raw.translate(_SUPERSCRIPT_MAP)
    raw = raw.replace("\u200b", " ")
    raw = _EMOJI_RE.sub(" ", raw)
    return _MARKUP_RE.sub(" ", raw)


def read_settings() -> dict:
    """Return the clamped gambling settings from ``config``."""
    return {
        "game": _choice(
            config.get("gambling.game", DEFAULT_GAME), GAMES, DEFAULT_GAME
        ),
        "strategy": _choice(
            config.get("gambling.strategy", DEFAULT_STRATEGY),
            STRATEGIES,
            DEFAULT_STRATEGY,
        ),
        "base_bet": _clamp(
            _to_int(
                config.get("gambling.base_bet", DEFAULT_BASE_BET),
                DEFAULT_BASE_BET,
            ),
            MIN_BASE_BET,
            MAX_BASE_BET,
        ),
        "max_bet": _clamp(
            _to_int(
                config.get("gambling.max_bet", DEFAULT_MAX_BET),
                DEFAULT_MAX_BET,
            ),
            MIN_MAX_BET,
            MAX_MAX_BET,
        ),
        "martingale_multiplier": _clamp(
            _to_float(
                config.get(
                    "gambling.martingale_multiplier", DEFAULT_MULTIPLIER
                ),
                DEFAULT_MULTIPLIER,
            ),
            MIN_MULTIPLIER,
            MAX_MULTIPLIER,
        ),
        "stop_loss": max(
            0,
            _to_int(
                config.get("gambling.stop_loss", DEFAULT_STOP_LOSS),
                DEFAULT_STOP_LOSS,
            ),
        ),
        "take_profit": max(
            0,
            _to_int(
                config.get("gambling.take_profit", DEFAULT_TAKE_PROFIT),
                DEFAULT_TAKE_PROFIT,
            ),
        ),
        "daily_loss_limit": max(
            0,
            _to_int(
                config.get(
                    "gambling.daily_loss_limit", DEFAULT_DAILY_LOSS_LIMIT
                ),
                DEFAULT_DAILY_LOSS_LIMIT,
            ),
        ),
        "cooldown_secs": _clamp(
            _to_int(
                config.get(
                    "gambling.cooldown_secs", DEFAULT_COOLDOWN_SECS
                ),
                DEFAULT_COOLDOWN_SECS,
            ),
            MIN_COOLDOWN_SECS,
            MAX_COOLDOWN_SECS,
        ),
    }


def stop_reason(state, settings) -> str | None:
    """Return the stop rule that fires, or None.

    A limit of 0 disables that rule.  The three rules are checked in order:
    session stop loss, session take profit, then the daily loss limit.
    """
    data = state if isinstance(state, dict) else {}
    values = settings if isinstance(settings, dict) else {}
    session_net = _to_int(data.get("session_net"), 0)
    day_net = _to_int(data.get("day_net"), 0)
    stop_loss = _to_int(values.get("stop_loss"), DEFAULT_STOP_LOSS)
    take_profit = _to_int(values.get("take_profit"), DEFAULT_TAKE_PROFIT)
    daily_limit = _to_int(
        values.get("daily_loss_limit"), DEFAULT_DAILY_LOSS_LIMIT
    )
    if stop_loss > 0 and session_net <= -stop_loss:
        return "session stop loss reached"
    if take_profit > 0 and session_net >= take_profit:
        return "take profit reached"
    if daily_limit > 0 and day_net <= -daily_limit:
        return "daily loss limit reached"
    return None


def next_bet(state, settings) -> int:
    """Return the next bet, or 0 when a stop rule fires.

    ``state`` carries ``base_bet``, ``streak`` (negative counts losses),
    ``session_net`` and ``day_net``.  Flat returns the base bet.  Martingale
    returns ``base_bet * multiplier ** abs(streak)``, capped at ``max_bet``.
    """
    data = state if isinstance(state, dict) else {}
    values = settings if isinstance(settings, dict) else {}
    if stop_reason(data, values) is not None:
        return 0
    base = _to_int(
        data.get("base_bet"),
        _to_int(values.get("base_bet"), DEFAULT_BASE_BET),
    )
    if base <= 0:
        return 0
    max_bet = _to_int(values.get("max_bet"), DEFAULT_MAX_BET)
    if max_bet <= 0:
        max_bet = base
    strategy = _choice(
        values.get("strategy", DEFAULT_STRATEGY),
        STRATEGIES,
        DEFAULT_STRATEGY,
    )
    if strategy == "flat":
        bet = float(base)
    else:
        multiplier = _to_float(
            values.get("martingale_multiplier"), DEFAULT_MULTIPLIER
        )
        multiplier = max(multiplier, 1.0)
        streak = abs(_to_int(data.get("streak"), 0))
        bet = float(base)
        for _ in range(min(streak, 30)):
            bet *= multiplier
            if bet >= max_bet:
                break
    return max(0, min(int(bet), max_bet))


def _card_value(value):
    """Return a card rank as 2-11.  Aces are 11 and face cards are 10."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        text = value.strip().upper()
        if text in ("A", "ACE"):
            return 11
        if text in ("K", "Q", "J", "T", "10"):
            return 10
        try:
            value = int(text)
        except ValueError:
            return None
    if isinstance(value, float) and not value.is_integer():
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    if number == 1:
        return 11
    if 2 <= number <= 11:
        return number
    return None


def _dealer_value(value):
    """Return the dealer upcard as 2-11, or None when it is not a card."""
    return _card_value(value)


def blackjack_action(player_total, dealer_upcard, soft=False, pair=None) -> str:
    """Return one basic-strategy action for blackjack.

    Source rule set: the standard six-deck basic-strategy chart for a dealer
    who stands on soft 17 (S17).  Double after a split is allowed.  Surrender
    is not offered.

    ``player_total`` is the hand total.  ``dealer_upcard`` is 2-10, or 11 or
    ``"A"`` for an ace.  Set ``soft=True`` when an ace counts as 11.  Pass
    ``pair`` as the rank of a starting pair, or pass the two cards as a tuple,
    to get the pair rule.  Returns ``"hit"``, ``"stand"``, ``"double"`` or
    ``"split"``.
    """
    up = _dealer_value(dealer_upcard)
    if up is None:
        return "hit"

    if isinstance(player_total, (tuple, list)):
        cards = [_card_value(card) for card in player_total]
        cards = [card for card in cards if card is not None]
        if len(cards) == 2 and cards[0] == cards[1]:
            pair = cards[0]
        if cards:
            total = sum(cards)
            aces = cards.count(11)
            while total > 21 and aces:
                total -= 10
                aces -= 1
            soft = aces > 0
            player_total = total

    total = _to_int(player_total, 0)
    if total <= 0:
        return "hit"

    if pair is not None:
        rank = _card_value(pair)
        if rank == 11:
            return "split"
        if rank == 10:
            return "stand"
        if rank == 9:
            return "split" if up in (2, 3, 4, 5, 6, 8, 9) else "stand"
        if rank == 8:
            return "split"
        if rank == 7:
            return "split" if 2 <= up <= 7 else "hit"
        if rank == 6:
            return "split" if 2 <= up <= 6 else "hit"
        if rank == 4:
            return "split" if up in (5, 6) else "hit"
        if rank in (2, 3):
            return "split" if 2 <= up <= 7 else "hit"

    if soft and 13 <= total <= 21:
        if total in (13, 14):
            return "double" if up in (5, 6) else "hit"
        if total in (15, 16):
            return "double" if up in (4, 5, 6) else "hit"
        if total == 17:
            return "double" if 3 <= up <= 6 else "hit"
        if total == 18:
            if 3 <= up <= 6:
                return "double"
            if up in (2, 7, 8):
                return "stand"
            return "hit"
        return "stand"
    if soft and total == 12:
        return "split"

    if total <= 8:
        return "hit"
    if total == 9:
        return "double" if 3 <= up <= 6 else "hit"
    if total == 10:
        return "double" if 2 <= up <= 9 else "hit"
    if total == 11:
        return "double" if 2 <= up <= 11 else "hit"
    if total == 12:
        return "stand" if 4 <= up <= 6 else "hit"
    if 13 <= total <= 16:
        return "stand" if 2 <= up <= 6 else "hit"
    return "stand"


def parse_result(text, game) -> dict | None:
    """Parse an OwO gambling reply.

    Returns ``{"outcome": "win"|"loss"|"push", "amount": int}``, or None when
    the text holds no result.  Bold markdown, emoji tokens, commas and
    superscript digits are tolerated.  ``game`` is accepted for the caller and
    does not change the parse.
    """
    if not isinstance(text, str) or not text.strip():
        return None
    clean = _clean_text(text)
    match = _OUTCOME_RE.search(clean)
    if match is not None:
        verb = match.group("verb").lower()
        amount = _to_int(match.group("amount"), 0) or 0
        outcome = "win" if verb in ("won", "win", "gained", "gain") else "loss"
        return {"outcome": outcome, "amount": max(0, amount)}
    if _PUSH_RE.search(clean) is not None:
        amount = 0
        found = _AMOUNT_RE.search(clean)
        if found is not None:
            amount = max(0, _to_int(found.group("amount"), 0) or 0)
        return {"outcome": "push", "amount": amount}
    return None


BLACKJACK_ACTIONS = ("hit", "stand", "double", "split")
_BLACKJACK_TOTAL_RES = (
    re.compile(r"\btotal(?:\s*of)?[:\s]*\(?(\d{1,2})\b", re.IGNORECASE),
    re.compile(r"\(\s*(\d{1,2})\s*\)"),
    re.compile(r"\byou have\s+(?:a\s+|an\s+)?\(?(\d{1,2})\b", re.IGNORECASE),
    re.compile(r"=\s*(\d{1,2})\b"),
)


def blackjack_total(text) -> int | None:
    """Return the player hand total in a blackjack reply, or None."""
    if not isinstance(text, str) or not text.strip():
        return None
    clean = _clean_text(text)
    for pattern in _BLACKJACK_TOTAL_RES:
        match = pattern.search(clean)
        if match is not None:
            value = _to_int(match.group(1), 0) or 0
            if 2 <= value <= 21:
                return value
    return None


def blackjack_actions(text) -> list[str]:
    """Return the blackjack actions named in a reply, in reply order."""
    if not isinstance(text, str) or not text.strip():
        return []
    clean = _clean_text(text).lower()
    found: list[tuple[int, str]] = []
    for action in BLACKJACK_ACTIONS:
        match = re.search(rf"\b{action}\b", clean)
        if match is not None:
            found.append((match.start(), action))
    found.sort()
    return [action for _, action in found]


def choose_blackjack_action(text, available=None) -> str | None:
    """Choose one blackjack action from a reply.

    Hit below a total of 17.  Stand when stand is available.  Otherwise
    take the first available action.  Return None when no action exists.
    """
    actions = list(available) if available else blackjack_actions(text)
    if not actions:
        return None
    total = blackjack_total(text)
    if total is not None and total < 17 and "hit" in actions:
        return "hit"
    if "stand" in actions:
        return "stand"
    return actions[0]


def _message_text(message) -> str:
    """Return the searchable text of one Discord message."""
    parts: list[str] = []
    content = getattr(message, "content", "") or ""
    if content:
        parts.append(str(content))
    for embed in getattr(message, "embeds", None) or []:
        for attr in ("title", "description"):
            value = getattr(embed, attr, None)
            if value:
                parts.append(str(value))
        author = getattr(embed, "author", None)
        name = getattr(author, "name", None) if author is not None else None
        if name:
            parts.append(str(name))
        for field in getattr(embed, "fields", None) or []:
            for attr in ("name", "value"):
                value = getattr(field, attr, None)
                if value:
                    parts.append(str(value))
    for row in getattr(message, "components", None) or []:
        for child in getattr(row, "children", None) or []:
            label = getattr(child, "label", None)
            if label:
                parts.append(str(label))
    return " ".join(parts)



_EMPTY_LEDGER = {
    "bets": 0,
    "wins": 0,
    "losses": 0,
    "pushes": 0,
    "net": 0,
    "best_streak": 0,
    "worst_streak": 0,
    "day_net": 0,
    "session_net": 0,
}

_instance: Gambling | None = None

OWO_BOT_ID = 408785106942164992


def _utc_day(now: float | None = None) -> str:
    """Return the UTC date string for ``now``.  Used to roll the day ledger."""
    stamp = time.time() if now is None else now
    return time.strftime("%Y-%m-%d", time.gmtime(stamp))


def get_instance() -> Gambling | None:
    """Return the loaded cog, or None before the cog is added to the bot."""
    return _instance


class Gambling(commands.Cog):
    """Risk-managed OwO gambling with flat and martingale strategies."""

    def __init__(self, bot) -> None:
        global _instance
        self.bot = bot
        self._ledger = dict(_EMPTY_LEDGER)
        self._streak = 0
        self._win_streak = 0
        self._pending_bet: int | None = None
        self._last_run = 0.0
        self._last_result: dict | None = None
        self._task: asyncio.Task | None = None
        self._run_lock = asyncio.Lock()
        self._day = _utc_day()
        self._settings_cache: dict | None = None
        self._settings_cached_at = 0.0
        _instance = self

    def cog_unload(self) -> None:
        global _instance
        if _instance is self:
            _instance = None
        task = self._task
        if task is not None and not task.done():
            task.cancel()


    def _now(self) -> float:
        """Clock for the cooldown.  Tests patch it."""
        return time.monotonic()

    def _roll_day(self) -> None:
        """Clear ``day_net`` when the UTC date changed since the last check."""
        today = _utc_day()
        if today != self._day:
            self._day = today
            self._ledger["day_net"] = 0

    def settings(self) -> dict:
        """Return the clamped settings from ``config``.

        One tick and one run read the settings more than once.
        The cache holds the built dict for at most 5 seconds.
        A cache miss builds the dict with ``read_settings``.
        A settings edit applies within 5 seconds.
        Callers get a dict copy.  A caller change to one copy
        cannot change the cached dict.
        """
        now = time.monotonic()
        cached = getattr(self, "_settings_cache", None)
        if (
            cached is not None
            and now - getattr(self, "_settings_cached_at", 0.0)
            < _SETTINGS_CACHE_SECS
        ):
            return dict(cached)
        built = read_settings()
        self._settings_cache = dict(built)
        self._settings_cached_at = now
        return dict(built)

    def cooldown_secs(self) -> int:
        """Return the clamped cooldown in seconds."""
        return int(self.settings()["cooldown_secs"])

    def state(self, settings=None) -> dict:
        """Return the plain risk state for ``next_bet`` and ``stop_reason``."""
        self._roll_day()
        values = settings if isinstance(settings, dict) else self.settings()
        return {
            "base_bet": int(values.get("base_bet", DEFAULT_BASE_BET)),
            "streak": int(self._streak),
            "session_net": int(self._ledger["session_net"]),
            "day_net": int(self._ledger["day_net"]),
        }


    def ledger(self) -> dict:
        """Return a copy of the session ledger."""
        return dict(self._ledger)

    def last_result(self) -> dict:
        """Return a copy of the last run result, or an empty dict."""
        return dict(self._last_result) if self._last_result else {}

    def record_result(self, outcome, amount) -> dict:
        """Record one finished round and update the ledger.

        ``outcome`` is ``win``, ``loss`` or ``push``.  A win clears the loss
        streak, a loss extends it, and a push resets it.  ``net`` is the
        process lifetime.  ``session_net`` is since the last reset.
        """
        name = str(outcome or "").strip().lower()
        value = max(0, _to_int(amount, 0) or 0)
        if name not in ("win", "loss", "push"):
            return self.ledger()
        self._roll_day()
        if self._pending_bet is None:
            self._ledger["bets"] += 1
        else:
            self._pending_bet = None

        if name == "win":
            self._ledger["wins"] += 1
            self._ledger["net"] += value
            self._ledger["session_net"] += value
            self._ledger["day_net"] += value
            self._win_streak += 1
            self._streak = 0
            self._ledger["best_streak"] = max(
                self._ledger["best_streak"], self._win_streak
            )
        elif name == "loss":
            self._ledger["losses"] += 1
            self._ledger["net"] -= value
            self._ledger["session_net"] -= value
            self._ledger["day_net"] -= value
            self._win_streak = 0
            self._streak = min(0, self._streak) - 1
            self._ledger["worst_streak"] = min(
                self._ledger["worst_streak"], self._streak
            )
        else:
            self._ledger["pushes"] += 1
            self._streak = 0
            self._win_streak = 0
        return self.ledger()

    def reset_session(self) -> dict:
        """Clear the session counters and keep ``net`` and ``day_net``."""
        for key in (
            "bets",
            "wins",
            "losses",
            "pushes",
            "best_streak",
            "worst_streak",
            "session_net",
        ):
            self._ledger[key] = 0
        self._streak = 0
        self._win_streak = 0
        self._pending_bet = None
        return self.ledger()

    def _record_bet(self, bet) -> None:
        """Count one sent bet and wait for its reply."""
        self._ledger["bets"] += 1
        self._pending_bet = max(0, _to_int(bet, 0) or 0)

    def observe_reply(self, text, game=None) -> dict | None:
        """Parse one OwO reply and record its result."""
        parsed = parse_result(text, game or self.settings()["game"])
        if parsed is None:
            return None
        self.record_result(parsed["outcome"], parsed["amount"])
        return parsed

    @commands.Cog.listener()
    async def on_message(self, message) -> None:
        """Record the result of the bet that is waiting for a reply.

        Only OwO replies count, and only while a bet is pending.  Never raises.
        """
        try:
            if self._pending_bet is None:
                return
            author = getattr(message, "author", None)
            if getattr(author, "id", 0) != OWO_BOT_ID:
                return
            text = getattr(message, "content", "") or ""
            if not text:
                return
            self.observe_reply(text)
        except Exception:
            log.debug("[gambling] reply listener failed", exc_info=True)


    async def _next_blackjack_reply(self, main_module, channel):
        """Wait for one blackjack reply.  Return None on timeout."""
        waiter = getattr(main_module, "wait_for_owo_embed", None)
        if waiter is not None:
            try:
                message = await waiter(channel, timeout=10.0, contains="")
            except TypeError:
                message = await waiter(channel, timeout=10.0)
            if message is not None:
                return message
        waiter = getattr(main_module, "wait_for_owo", None)
        if waiter is not None:
            try:
                return await waiter(channel, "blackjack", timeout=10.0)
            except TypeError:
                return await waiter(channel, "blackjack")
        return None

    async def _play_blackjack_hand(self, main_module, channel) -> list[str]:
        """Play out one blackjack hand after the bet.

        Read the actions from each reply.  Send at most 10 actions.  Stop
        when no action reply arrives.
        """
        taken: list[str] = []
        for _ in range(10):
            reply = await self._next_blackjack_reply(main_module, channel)
            if reply is None:
                break
            action = choose_blackjack_action(_message_text(reply))
            if action is None:
                break
            try:
                await main_module.send(channel, f"w blackjack {action}")
            except Exception:
                log.exception("[gambling] blackjack action send failed: %s", action)
                break
            taken.append(action)
        return taken

    def _busy_result(self, reason, dry_run=None) -> dict:
        """Return the result for a run refused as busy or on cooldown."""
        settings = self.settings()
        if dry_run is None:
            dry_run = bool(config.get("gambling.dry_run", True))
        return {
            "game": settings["game"],
            "bet": 0,
            "command": None,
            "dry_run": bool(dry_run),
            "sent": False,
            "busy": True,
            "stop_reason": reason,
            "ledger": self.ledger(),
        }

    async def run_once(self, channel, dry_run=None) -> dict:
        """Compute one bet, then log it or send it.

        Returns a result dict with ``game``, ``bet``, ``command``,
        ``dry_run``, ``sent``, ``stop_reason`` and ``ledger``.  Only one
        run executes at a time.  A concurrent run returns a busy result.
        """
        if self._run_lock.locked():
            result = self._busy_result(
                "busy: a gambling run is already active", dry_run
            )
            self._last_result = dict(result)
            return result
        async with self._run_lock:
            return await self._run_once_locked(channel, dry_run)

    async def _run_once_locked(self, channel, dry_run=None) -> dict:
        """Run one bet.  The caller holds the run lock."""
        settings = self.settings()
        state = self.state(settings)
        if dry_run is None:
            dry_run = bool(config.get("gambling.dry_run", True))
        reason = stop_reason(state, settings)
        result = {
            "game": settings["game"],
            "bet": 0,
            "command": None,
            "dry_run": bool(dry_run),
            "sent": False,
            "busy": False,
            "stop_reason": reason,
            "ledger": self.ledger(),
        }
        now = self._now()
        if self._last_run and now - self._last_run < settings["cooldown_secs"]:
            remaining = settings["cooldown_secs"] - (now - self._last_run)
            remaining_secs = int(remaining) + (1 if remaining > int(remaining) else 0)
            reason = f"busy: cooldown active ({remaining_secs}s remaining)"
            result["busy"] = True
            result["stop_reason"] = reason
            log.info("[gambling] %s", reason)
            self._last_result = dict(result)
            return result
        self._last_run = now

        if reason is not None:
            log.info("[gambling] stopped: %s", reason)
            await shared_state.add_event(
                shared_state.EventKind.SYSTEM,
                f"[gambling] stopped: {reason}",
                shared_state.EventPriority.WARN,
                {"reason": reason},
            )
            self._last_result = dict(result)
            return result

        bet = next_bet(state, settings)
        if bet <= 0:
            reason = "no bet"
            result["stop_reason"] = reason
            log.info("[gambling] no bet: base bet is zero")
            await shared_state.add_event(
                shared_state.EventKind.SYSTEM,
                "[gambling] no bet: base bet is zero",
                shared_state.EventPriority.WARN,
                {"reason": reason},
            )
            self._last_result = dict(result)
            return result

        command = f"w {settings['game']} {bet}"
        result["bet"] = bet
        result["command"] = command

        if dry_run:
            log.info("[gambling] would send: %s", command)
            await shared_state.add_event(
                shared_state.EventKind.SYSTEM,
                f"[gambling] would send: {command}",
                shared_state.EventPriority.INFO,
                {
                    "command": command,
                    "game": settings["game"],
                    "bet": bet,
                    "dry_run": True,
                },
            )
            self._last_result = dict(result)
            return result

        import main

        try:
            await main.send(channel, command)
        except Exception:
            log.exception("[gambling] send failed: %s", command)
            await shared_state.add_event(
                shared_state.EventKind.SYSTEM,
                f"[gambling] send failed: {command}",
                shared_state.EventPriority.ERROR,
                {"command": command},
            )
            self._last_result = dict(result)
            return result

        self._record_bet(bet)
        result["sent"] = True
        if settings["game"] == "blackjack":
            result["blackjack_actions"] = await self._play_blackjack_hand(
                main, channel
            )
        result["ledger"] = self.ledger()
        log.info("[gambling] sent: %s", command)
        await shared_state.add_event(
            shared_state.EventKind.SYSTEM,
            f"[gambling] sent: {command}",
            shared_state.EventPriority.OK,
            {
                "command": command,
                "game": settings["game"],
                "bet": bet,
            },
        )
        self._last_result = dict(result)
        return result


    async def tick(self, channel) -> None:
        """Start one automatic bet when it is due.  Fast and never raises."""
        try:
            if not config.get("gambling.enabled", False):
                return

            import main

            if getattr(main, "CAPTCHA_HOLD", False):
                return
            if getattr(main, "RUN_PAUSED", False):
                return
            if self._now() - self._last_run < self.cooldown_secs():
                return
            if self._task is not None and not self._task.done():
                return
            self._task = asyncio.create_task(self._run_task(channel))
        except Exception:
            log.exception("[gambling] tick failed")

    async def _run_task(self, channel) -> None:
        """Run one automatic attempt and keep the failure in the log."""
        try:
            await self.run_once(channel)
        except Exception:
            log.exception("[gambling] automatic run failed")
