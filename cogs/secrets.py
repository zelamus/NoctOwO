"""cogs/secrets.py — read and write secrets from the web UI.

Account keys (`TOKEN`, `CHANNEL_ID`, `PRAY_TOKEN`)
live in `accounts.json` on the primary profile.  Global keys
(`DASHBOARD_PASSWORD`, `DASHBOARD_ADMIN_IPS`, `CAPTCHA_WEBHOOK_URL`,
`YESCAPTCHA_API_KEY`) stay
in `.env`.  No function in this module returns a secret value: ``mask``
and ``status`` report only ``set`` or ``unset``.

For global keys the module keeps the rest of `.env` as it is.  Every
comment and every unrelated line stays.  On POSIX the file becomes
owner-only (0600) after a write.  A write goes through a temporary file
in the same directory and `os.replace`, so a crash cannot leave a
half-written file.
"""

from __future__ import annotations

import io
import logging
import os
from pathlib import Path

from core import account, config, setup_checks
from core.atomic import write_atomic

log = logging.getLogger(__name__)

SECRET_KEYS: tuple[str, ...] = (
    "TOKEN",
    "PRAY_TOKEN",
    "CHANNEL_ID",
    "CAPTCHA_WEBHOOK_URL",
    "YESCAPTCHA_API_KEY",
    "DASHBOARD_ADMIN_IPS",
    "DASHBOARD_PASSWORD",
)

ACCOUNT_KEYS: tuple[str, ...] = (
    "TOKEN",
    "CHANNEL_ID",
    "PRAY_TOKEN",
)

MAX_VALUE_LEN = 500

_QUOTES = ("'", '"')
_BAD_CHARS = ("\n", "\r", "\x00")


def env_path() -> Path:
    """Return the repository `.env` path, resolved from this file."""
    return Path(__file__).resolve().parent.parent / ".env"


def mask(value: object) -> str:
    """Return ``set`` for a non-empty value and ``unset`` for an empty one.

    The result never contains a character of the value, not even a prefix
    and not the length.
    """
    if value is None:
        return "unset"
    return "set" if str(value).strip() else "unset"


def _read_text() -> str:
    """Return the `.env` text with its own line endings.

    A missing file is an empty string.  Any other read error propagates, so a
    caller never rewrites `.env` from an empty buffer and loses every key.
    """
    try:
        with env_path().open("r", encoding="utf-8-sig", newline="") as handle:
            return handle.read()
    except FileNotFoundError:
        return ""


def _line_key(line: str) -> str | None:
    """Return the key name of a ``KEY=...`` line, else None.

    A leading ``export`` is accepted, because a shell-style line is common.
    """
    stripped = line.strip()
    if not stripped or stripped.startswith("#"):
        return None
    name, sep, _rest = line.partition("=")
    if not sep:
        return None
    name = name.strip()
    if name.startswith("export "):
        name = name[len("export ") :].strip()
    return name or None


def _unquote(value: str) -> str:
    """Strip one pair of matching surrounding quotes."""
    text = value.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in _QUOTES:
        return text[1:-1]
    return text


def _file_values() -> dict[str, str]:
    """Return every ``KEY=value`` pair from the `.env` file."""
    values: dict[str, str] = {}
    for line in _read_text().splitlines():
        name = _line_key(line)
        if name is None:
            continue
        values[name] = _unquote(line.partition("=")[2])
    return values


_PROFILE_UNSET = object()


def _profile_values() -> dict[str, str] | None:
    """Return the primary profile values, or None when no profile exists.

    Once a profile exists, its fields are authoritative.  A cleared field
    stays cleared.  A legacy `.env` value never comes back.  A read error
    propagates to the caller.
    """
    try:
        return account.selected_values()
    except Exception:
        log.warning("secrets: could not read accounts.json")
        raise


def _default_port() -> int:
    """Return the configured dashboard port, or 8080 when it is not valid."""
    try:
        port = int(config.get("dashboard.port") or 8080)
    except (TypeError, ValueError):
        return 8080
    return port if 1024 <= port <= 65535 else 8080


def _effective(
    key: str,
    file_values: dict[str, str],
    tokens: dict[str, str],
    profile_values=_PROFILE_UNSET,
) -> str:
    """Return the value the bot would use, without logging it.

    For an account key an existing primary profile is authoritative.
    With no profile the process environment wins, then `.env`, then
    `config/tokens.txt` for token keys.
    """
    if key in ACCOUNT_KEYS:
        values = (
            _profile_values() if profile_values is _PROFILE_UNSET else profile_values
        )
        if values is not None:
            return str(values.get(key, "") or "")
    value = os.environ.get(key)
    if value is None or not str(value).strip():
        value = file_values.get(key, "")
    if key in ("TOKEN", "PRAY_TOKEN") and (value is None or not str(value).strip()):
        value = tokens.get(key, "")
    return str(value or "")


def status() -> dict[str, str]:
    """Return ``{key: "set"|"unset"}`` for every whitelisted key.

    Account keys read the primary profile first.  No value leaves this
    function.
    """
    values = _file_values()
    tokens = config.load_tokens()
    profiled = _profile_values()
    return {
        key: mask(_effective(key, values, tokens, profiled)) for key in SECRET_KEYS
    }


def setup_states() -> dict[str, str]:
    """Return ``set``/``unset`` for the setup walkthrough.

    A sample value from `.env.example` counts as unset, so a fresh copy of the
    file does not look like a finished setup.  No value leaves this function.
    """
    values = _file_values()
    tokens = config.load_tokens()
    profiled = _profile_values()
    resolved = {
        key: _effective(key, values, tokens, profiled) for key in SECRET_KEYS
    }
    return setup_checks.states(resolved)


def effective_values() -> dict[str, str]:
    """Return the values the bot would read.

    Account keys read the primary profile first.  The caller owns these
    values: it must not log them or write them to a page.
    """
    values = _file_values()
    tokens = config.load_tokens()
    profiled = _profile_values()
    return {
        key: _effective(key, values, tokens, profiled) for key in SECRET_KEYS
    }


def seed_primary_from_legacy() -> bool:
    """Create the primary profile from legacy values once.

    Return True only when this call created the profile.  An existing
    `accounts.json` store always wins.  Sample values count as unset.
    """
    states = setup_states()
    values = effective_values()
    subset = {
        key: values.get(key, "")
        for key in ACCOUNT_KEYS
        if states.get(key) == "set" and str(values.get(key, "")).strip()
    }
    if not subset:
        return False
    return account.seed_primary(subset, dashboard_port=_default_port())


def _check_key(key: object) -> str:
    """Return a whitelisted key name, or raise ValueError.

    The error never repeats the submitted text: a secret pasted into the key
    box must not travel back to the page or the log.
    """
    name = key if isinstance(key, str) else ""
    if name not in SECRET_KEYS:
        raise ValueError("unknown key")
    return name


def _check_value(value: object) -> str:
    """Return a clean value, or raise ValueError.  The message never holds it."""
    if not isinstance(value, str):
        raise ValueError("value must be a string")
    if any(ch in value for ch in _BAD_CHARS):
        raise ValueError("value must not contain a newline")
    text = value.strip()
    if not text:
        raise ValueError("value is empty")
    if len(text) > MAX_VALUE_LEN:
        raise ValueError(f"value must be at most {MAX_VALUE_LEN} characters")
    if text[0] in _QUOTES or text[-1] in _QUOTES:
        raise ValueError("value must not start or end with a quote")
    if not _round_trips(text):
        raise ValueError(
            "value cannot be stored safely: the .env format would read it "
            "back differently"
        )
    return text


def _env_text(key: str, value: str) -> str:
    return f"{key}={value}"


def _round_trips(value: str) -> bool:
    """True when python-dotenv reads the written line back unchanged."""
    try:
        from dotenv import dotenv_values
    except Exception:
        return True
    try:
        parsed = dotenv_values(stream=io.StringIO(_env_text("PROBE", value)))
    except Exception:
        return False
    return parsed.get("PROBE") == value


def _write_lines(lines: list[str], crlf: bool) -> None:
    """Replace `.env` atomically and keep the line ending style.

    The file holds tokens, so on POSIX the result is owner-only (0600).
    """
    path = env_path()
    newline = "\r\n" if crlf else "\n"
    payload = newline.join(lines)
    if lines:
        payload += newline

    write_atomic(path, payload, file_mode=0o600, prefix=".env-")


def set_value(key: str, value: str) -> None:
    """Write one secret.  Account keys go to `accounts.json`.

    Global keys go to `.env` and to the process environment.
    Raises ValueError on a bad key or value, and never logs the value.
    """
    name = _check_key(key)
    text = _check_value(value)

    if name in ACCOUNT_KEYS:
        account.upsert_primary({name: text}, dashboard_port=_default_port())
        os.environ[name] = text
        log.info("secrets: %s saved", name)
        return

    original = _read_text()
    crlf = "\r\n" in original
    replacement = f"{name}={text}"
    found = False
    out: list[str] = []
    for line in original.splitlines():
        if _line_key(line) == name:
            if not found:
                out.append(replacement)
                found = True
            continue
        out.append(line)
    if not found:
        out.append(replacement)

    _write_lines(out, crlf)
    os.environ[name] = text
    log.info("secrets: %s saved", name)


def clear_value(key: str) -> None:
    """Clear one secret.  Account keys clear the primary profile field."""
    name = _check_key(key)

    if name in ACCOUNT_KEYS:
        account.clear_primary(name)
        os.environ.pop(name, None)
        log.info("secrets: %s cleared", name)
        return

    original = _read_text()
    crlf = "\r\n" in original
    found = False
    out: list[str] = []
    for line in original.splitlines():
        if _line_key(line) == name:
            if not found:
                out.append(f"{name}=")
                found = True
            continue
        out.append(line)
    if not found:
        out.append(f"{name}=")
        log.debug("secrets: %s was already absent", name)

    _write_lines(out, crlf)
    os.environ.pop(name, None)
    log.info("secrets: %s cleared", name)
