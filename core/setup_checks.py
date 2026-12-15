"""setup_checks.py — pure value checks for the setup wizard and welcome page.

Both the terminal wizard (``setup.py``) and the web walkthrough
(``webui/welcome.py``) call these functions, so a value is accepted or refused
in the same way on both paths.

A checker returns ``None`` for a good value and a short message for a bad one.
No message repeats the value, so a secret never reaches a terminal buffer, a
log line, or the page.
"""

from __future__ import annotations

from urllib.parse import urlparse

TOKEN_MIN_LEN = 50
CHANNEL_MIN_DIGITS = 17
CHANNEL_MAX_DIGITS = 20
PASSWORD_MIN_LEN = 8
MAX_VALUE_LEN = 500

REQUIRED_KEYS: tuple[str, ...] = ("TOKEN", "CHANNEL_ID")

OPTIONAL_KEYS: tuple[str, ...] = (
    "PRAY_TOKEN",
    "DASHBOARD_PASSWORD",
    "CAPTCHA_WEBHOOK_URL",
    "YESCAPTCHA_API_KEY",
)

ALL_KEYS: tuple[str, ...] = REQUIRED_KEYS + OPTIONAL_KEYS

PLACEHOLDERS: dict[str, tuple[str, ...]] = {
    "TOKEN": ("your-discord-user-token",),
    "PRAY_TOKEN": ("your-discord-user-token",),
    "CHANNEL_ID": ("123456789012345678", "0"),
}

_QUOTES = ("'", '"')


def normalize(value: object) -> str:
    """Strip spaces and one pair of surrounding quotes from a typed value."""
    text = "" if value is None else str(value)
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in _QUOTES:
        text = text[1:-1].strip()
    return text


def _too_long(text: str) -> str | None:
    if len(text) > MAX_VALUE_LEN:
        return f"value must be at most {MAX_VALUE_LEN} characters"
    return None


def _bad_chars(text: str) -> str | None:
    if any(ch in text for ch in ("\n", "\r", "\x00")):
        return "value must not contain a newline"
    return None


def check_token(value: str) -> str | None:
    """Check a Discord user token. A bot token also passes this check."""
    text = normalize(value)
    problem = _bad_chars(text) or _too_long(text)
    if problem:
        return problem
    if not text:
        return "a token is required"
    if any(ch.isspace() for ch in text):
        return "a token must not contain a space"
    if len(text) < TOKEN_MIN_LEN:
        return f"a token is at least {TOKEN_MIN_LEN} characters long"
    if "." not in text:
        return "a token has at least one dot"
    return None


def check_channel_id(value: str) -> str | None:
    """Check a Discord channel id: digits only, 17 to 20 of them."""
    text = normalize(value)
    if not text:
        return "a channel id is required"
    if not text.isdigit():
        return "a channel id holds digits only"
    if not CHANNEL_MIN_DIGITS <= len(text) <= CHANNEL_MAX_DIGITS:
        return (
            f"a channel id is {CHANNEL_MIN_DIGITS} to {CHANNEL_MAX_DIGITS} digits long"
        )
    return None


def check_password(value: str) -> str | None:
    """Check a dashboard password."""
    text = normalize(value)
    problem = _bad_chars(text) or _too_long(text)
    if problem:
        return problem
    if not text:
        return "a password is required"
    if len(text) < PASSWORD_MIN_LEN:
        return f"a password is at least {PASSWORD_MIN_LEN} characters long"
    if text[0] in _QUOTES or text[-1] in _QUOTES:
        return "a password must not start or end with a quote"
    return None


def check_webhook(value: str) -> str | None:
    """Check a Discord webhook URL."""
    text = normalize(value)
    problem = _bad_chars(text) or _too_long(text)
    if problem:
        return problem
    if not text:
        return "a webhook URL is required"
    parsed = urlparse(text)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return "a webhook URL starts with http:// or https://"
    return None


CHECKERS = {
    "TOKEN": check_token,
    "PRAY_TOKEN": check_token,
    "CHANNEL_ID": check_channel_id,
    "DASHBOARD_PASSWORD": check_password,
    "CAPTCHA_WEBHOOK_URL": check_webhook,
}


def check(key: str, value: str) -> str | None:
    """Run the checker for ``key``. An unknown key has no rule."""
    checker = CHECKERS.get(key)
    return None if checker is None else checker(value)


def is_placeholder(key: str, value: str) -> bool:
    """True when the value is one of the sample values in `.env.example`."""
    text = normalize(value).casefold()
    if not text:
        return False
    return any(text == item.casefold() for item in PLACEHOLDERS.get(key, ()))


def value_state(key: str, value: object) -> str:
    """Return ``set`` for a real value, and ``unset`` for an empty one.

    A sample value from `.env.example` counts as unset, so a fresh copy of the
    file does not look like a finished setup.
    """
    text = normalize(value)
    if not text or is_placeholder(key, text):
        return "unset"
    return "set"


def states(values: dict[str, str], keys: tuple[str, ...] = ALL_KEYS) -> dict[str, str]:
    """Return ``{key: "set"|"unset"}`` for every key in ``keys``."""
    return {key: value_state(key, values.get(key, "")) for key in keys}


def missing_required(states: dict[str, str]) -> list[str]:
    """Return the required keys that report ``unset``, in list order."""
    return [
        key for key in REQUIRED_KEYS if states.get(key, "unset") != "set"
    ]


def setup_complete(states: dict[str, str]) -> bool:
    """True when every required key has a value."""
    return not missing_required(states)


def is_configured() -> bool:
    """True when a real token and channel are stored.

    The process environment, `.env`, and `config/tokens.txt` all count. A
    sample value from `.env.example` counts as unset, so a fresh copy of the
    file still opens the setup page.
    """
    from cogs import secrets as secret_store

    return setup_complete(secret_store.setup_states())
