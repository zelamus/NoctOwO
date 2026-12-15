"""account.py - account profiles for multi-account support.

One profile describes one ``main.py`` process: its token, its channel, its
dashboard port and its proxy.  The profiles live in ``accounts.json`` beside
this module.  The file holds secrets, so it is written with mode 0600 on POSIX
and must stay out of git.

The module is pure and testable.  ``load`` never raises on a bad file.  No
function logs or returns a token.  ``public`` and ``mask`` are the only shapes
that a route may return.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from core.atomic import write_atomic

log = logging.getLogger(__name__)

PROFILE_FIELDS = (
    "name",
    "token",
    "pray_token",
    "channel_id",
    "dashboard_port",
    "proxy",
    "enabled",
    "note",
)

ACCOUNTS_FILE = "accounts.json"
MIN_TOKEN_CHARS = 50
MAX_TOKEN_CHARS = 120
MIN_PORT = 1024
MAX_PORT = 65535

NAME_RE = re.compile(r"^[a-z0-9_-]{2,32}$")
PROXY_RE = re.compile(r"^[a-z][a-z0-9+.-]*://[^\s/]+:\d{1,5}$", re.IGNORECASE)


@dataclass
class Profile:
    """One account profile.  ``name`` is a slug and is the key of the file."""

    name: str = ""
    token: str = ""
    pray_token: str = ""
    channel_id: int = 0
    dashboard_port: int = 0
    proxy: str = ""
    enabled: bool = True
    note: str = ""




def paths() -> Path:
    """Return the profile file: ``accounts.json`` at the repository root."""
    return Path(__file__).resolve().parent.parent / ACCOUNTS_FILE


def load(path: str | os.PathLike | None = None) -> list[Profile]:
    """Read the profiles.  A missing or bad file returns an empty list.

    One malformed entry is skipped with a warning.  The warning names the
    index and the file, never the entry, because the entry may hold a token.
    """
    target = Path(path) if path is not None else paths()
    try:
        text = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except UnicodeDecodeError:
        log.warning("account: %s is not UTF-8 text", target)
        return []
    except OSError:
        log.warning("account: could not read %s", target)
        return []
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        log.warning("account: %s is not valid JSON", target)
        return []
    if not isinstance(data, list):
        log.warning("account: %s does not hold a list", target)
        return []
    profiles: list[Profile] = []
    for index, entry in enumerate(data):
        profile = _from_entry(entry)
        if profile is None:
            log.warning("account: skipped malformed entry %d in %s", index, target)
            continue
        profiles.append(profile)
    profiles.sort(key=lambda item: item.name)
    return profiles


def save(
    profiles: Iterable[Profile],
    path: str | os.PathLike | None = None,
) -> None:
    """Write the profiles atomically, sorted by name, with mode 0600 on POSIX."""
    target = Path(path) if path is not None else paths()
    payload = [
        {field: getattr(profile, field, None) for field in PROFILE_FIELDS}
        for profile in sorted(profiles, key=lambda item: str(item.name))
    ]
    def write_payload(handle) -> None:
        json.dump(payload, handle, indent=2)
        handle.write("\n")

    write_atomic(target, write_payload, file_mode=0o600)




def mask(token: object) -> str:
    """Return ``set`` or ``unset``.  Never return a character of the token."""
    if isinstance(token, str) and token.strip():
        return "set"
    return "unset"


def validate(
    profile: Profile,
    others: Iterable[Profile] | None = None,
) -> list[str]:
    """Return a list of error strings.  An empty list means the profile is valid.

    ``others`` holds the other profiles.  The caller passes them so that the
    dashboard port can be checked for uniqueness.  A profile with the same
    name as ``profile`` is ignored in that check.
    """
    errors: list[str] = []

    name = getattr(profile, "name", "")
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        errors.append(
            "name must be 2-32 characters: lowercase letters, digits, - or _"
        )

    token = getattr(profile, "token", "")
    token_ok = (
        isinstance(token, str)
        and MIN_TOKEN_CHARS <= len(token) <= MAX_TOKEN_CHARS
        and not any(character.isspace() for character in token)
    )
    if not token_ok:
        errors.append("token must be 50-120 characters with no spaces")

    channel_id = getattr(profile, "channel_id", 0)
    channel_ok = (
        not isinstance(channel_id, bool)
        and isinstance(channel_id, int)
        and channel_id > 0
    )
    if not channel_ok:
        errors.append("channel_id must be a positive integer")

    for other in others or ():
        other_name = getattr(other, "name", "?")
        if other_name == name:
            continue
        if token_ok and getattr(other, "token", None) == token:
            errors.append(f"token is already used by {other_name}")
        if channel_ok and getattr(other, "channel_id", None) == channel_id:
            errors.append(f"channel_id is already used by {other_name}")

    port = getattr(profile, "dashboard_port", 0)
    if (
        isinstance(port, bool)
        or not isinstance(port, int)
        or not MIN_PORT <= port <= MAX_PORT
    ):
        errors.append("dashboard_port must be an integer from 1024 to 65535")
    else:
        for other in others or ():
            if getattr(other, "name", None) == name:
                continue
            if getattr(other, "dashboard_port", None) == port:
                other_name = getattr(other, "name", "?")
                errors.append(
                    f"dashboard_port {port} is already used by {other_name}"
                )
                break

    proxy = getattr(profile, "proxy", "")
    if proxy and (
        not isinstance(proxy, str)
        or not PROXY_RE.fullmatch(proxy)
        or not _proxy_port_ok(proxy)
    ):
        errors.append("proxy must look like scheme://host:port")

    return errors


def env_for(profile: Profile, base: dict | None = None) -> dict:
    """Return a child environment for ``profile``.

    The result sets ``TOKEN``, ``CHANNEL_ID``, ``DASHBOARD_PORT`` and
    ``OWO_ACCOUNT_NAME``.  It sets ``PROXY_URL`` only when the profile has a
    proxy.  It removes ``PRAY_TOKEN`` unless the profile sets one.  Never log
    the result.
    """
    env = dict(os.environ if base is None else base)
    env["TOKEN"] = str(getattr(profile, "token", "") or "")
    env["CHANNEL_ID"] = str(int(getattr(profile, "channel_id", 0) or 0))
    env["DASHBOARD_PORT"] = str(int(getattr(profile, "dashboard_port", 0) or 0))
    env["OWO_ACCOUNT_NAME"] = str(getattr(profile, "name", "") or "")

    proxy = str(getattr(profile, "proxy", "") or "")
    if proxy:
        env["PROXY_URL"] = proxy
    else:
        env.pop("PROXY_URL", None)

    pray_token = getattr(profile, "pray_token", "")
    if pray_token:
        env["PRAY_TOKEN"] = str(pray_token)
    else:
        env.pop("PRAY_TOKEN", None)

    env.pop("OCR_SPACE_API_KEY", None)
    return env


def command_for(profile: Profile, python: str | None = None) -> list[str]:
    """Return the command that starts one account process."""
    return [python or sys.executable, "main.py"]


PRIMARY_NAME = "primary"
DEFAULT_PORT = 8080

ACCOUNT_ENV_KEYS = ("TOKEN", "CHANNEL_ID", "PRAY_TOKEN")


def select_profile(profiles: Iterable[Profile] | None = None) -> Profile | None:
    """Return the primary profile, or None when the store is empty.

    The ``OWO_ACCOUNT_NAME`` environment value wins.  A profile named
    ``primary`` comes next.  The first enabled profile comes after that.
    The first profile is the last choice.
    """
    items = list(load() if profiles is None else profiles)
    if not items:
        return None
    wanted = str(os.environ.get("OWO_ACCOUNT_NAME", "") or "").strip()
    if wanted:
        for item in items:
            if item.name == wanted:
                return item
    for item in items:
        if item.name == PRIMARY_NAME:
            return item
    for item in items:
        if item.enabled:
            return item
    return items[0]


def primary_values(profiles: Iterable[Profile] | None = None) -> dict[str, str]:
    """Return the primary profile values under environment key names.

    Every account key is present.  A missing value is an empty string.
    No caller may log the result.
    """
    profile = select_profile(profiles)
    if profile is None:
        return dict.fromkeys(ACCOUNT_ENV_KEYS, "")
    channel_id = int(getattr(profile, "channel_id", 0) or 0)
    return {
        "TOKEN": str(getattr(profile, "token", "") or ""),
        "CHANNEL_ID": str(channel_id) if channel_id > 0 else "",
        "PRAY_TOKEN": str(getattr(profile, "pray_token", "") or ""),
    }


def selected_values() -> dict[str, str] | None:
    """Return the selected profile values, or None when no profile exists.

    Callers treat a dict as authoritative.  An empty field stays empty.
    No process environment or legacy file value replaces it.
    """
    profile = select_profile()
    if profile is None:
        return None
    return primary_values([profile])


def _port_or_default(value: object) -> int:
    """Return ``value`` when it is a valid port, else the default port."""
    if isinstance(value, bool) or not isinstance(value, int):
        return DEFAULT_PORT
    if MIN_PORT <= value <= 65535:
        return value
    return DEFAULT_PORT


def _channel_or_error(value: object) -> int:
    """Return the channel id for ``value``, or raise ValueError."""
    if value is None or value in ("", 0):
        return 0
    parsed = _as_int(value)
    if parsed is None or parsed <= 0:
        raise ValueError("channel_id must be a positive integer")
    return parsed


def upsert_primary(
    values: dict,
    dashboard_port: int = DEFAULT_PORT,
) -> Profile:
    """Write account values to the primary profile in ``accounts.json``.

    ``values`` uses environment key names.  Only keys present in the dict
    change.  A partial profile is allowed.  The wizard saves one key at a
    time.  A duplicate token or channel raises ValueError.  The error
    never holds a value.
    """
    profiles = load()
    selected = select_profile(profiles)
    if selected is None:
        selected = Profile(
            name=PRIMARY_NAME,
            dashboard_port=_port_or_default(dashboard_port),
        )
        profiles.append(selected)

    if "TOKEN" in values:
        selected.token = str(values.get("TOKEN") or "")
    if "CHANNEL_ID" in values:
        selected.channel_id = _channel_or_error(values.get("CHANNEL_ID"))
    if "PRAY_TOKEN" in values:
        selected.pray_token = str(values.get("PRAY_TOKEN") or "")

    for other in profiles:
        if other.name == selected.name:
            continue
        if selected.token and getattr(other, "token", None) == selected.token:
            raise ValueError(f"token is already used by {other.name}")
        if (
            selected.channel_id > 0
            and getattr(other, "channel_id", None) == selected.channel_id
        ):
            raise ValueError(f"channel_id is already used by {other.name}")

    save(profiles)
    return selected


def clear_primary(env_key: str) -> Profile | None:
    """Clear one account field on the primary profile.

    Return None and write nothing when no profile exists.
    """
    if env_key not in ACCOUNT_ENV_KEYS:
        raise ValueError("unknown account key")
    if select_profile() is None:
        return None
    return upsert_primary({env_key: ""})


def seed_primary(values: dict, dashboard_port: int = DEFAULT_PORT) -> bool:
    """Create the primary profile from legacy values once.

    Return True only when this call created the profile.  An existing
    store always wins.  No non-empty account value creates nothing.
    """
    if load():
        return False
    subset = {
        key: str(values.get(key) or "")
        for key in ACCOUNT_ENV_KEYS
        if str(values.get(key) or "").strip()
    }
    if not subset:
        return False
    upsert_primary(subset, dashboard_port=dashboard_port)
    return True


def redact_proxy(proxy: str) -> str:
    """Hide proxy credentials while keeping the scheme, host, and port.

    A profile may hold ``scheme://user:pass@host:port``.  The address is
    useful in the page, the password is not, and the JSON route returns the
    value to every admin client.
    """
    text = str(proxy or "")
    if "@" not in text:
        return text
    scheme, separator, rest = text.partition("://")
    if not separator:
        return text
    _userinfo, _at, host = rest.rpartition("@")
    return f"{scheme}://***@{host}"


def public(profile: Profile) -> dict:
    """Return the profile as a dict with every token replaced by ``mask``."""
    data = {field: getattr(profile, field, None) for field in PROFILE_FIELDS}
    data["token"] = mask(getattr(profile, "token", ""))
    data["pray_token"] = mask(getattr(profile, "pray_token", ""))
    data["proxy"] = redact_proxy(getattr(profile, "proxy", ""))
    if data.get("channel_id") is not None:
        data["channel_id"] = str(data["channel_id"])
    return data




def _proxy_port_ok(proxy: str) -> bool:
    """Return True when the port at the end of ``proxy`` is in range."""
    try:
        port = int(proxy.rsplit(":", 1)[1])
    except (IndexError, ValueError):
        return False
    return 1 <= port <= 65535


def _as_int(value: object, default: int | None = None) -> int | None:
    """Return ``value`` as an int, or ``default`` when it is not a number."""
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        text = value.strip()
        if text.lstrip("+-").isdigit():
            return int(text)
    return default


def _as_bool(value: object) -> bool | None:
    """Return ``value`` as a bool, or None when it is not a bool word."""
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


def _from_entry(entry: object) -> Profile | None:
    """Build a Profile from one JSON entry, or None when the entry is malformed."""
    if not isinstance(entry, dict):
        return None
    name = entry.get("name")
    if not isinstance(name, str) or not name.strip():
        return None
    name = name.strip()

    token = entry.get("token", "")
    if token is None:
        token = ""
    if not isinstance(token, str):
        return None

    proxy = entry.get("proxy", "")
    if proxy is None:
        proxy = ""
    if not isinstance(proxy, str):
        return None

    pray_token = entry.get("pray_token", "")
    if pray_token is None:
        pray_token = ""
    if not isinstance(pray_token, str):
        return None

    note = entry.get("note", "")
    if note is None:
        note = ""
    if not isinstance(note, str):
        return None

    channel_id = _as_int(entry.get("channel_id", 0))
    if channel_id is None:
        return None
    dashboard_port = _as_int(entry.get("dashboard_port", 0))
    if dashboard_port is None:
        return None

    enabled = _as_bool(entry.get("enabled", True))
    if enabled is None:
        return None

    return Profile(
        name=name,
        token=token,
        channel_id=channel_id,
        dashboard_port=dashboard_port,
        proxy=proxy,
        enabled=enabled,
        note=note,
        pray_token=pray_token,
    )
