"""updater.py — safe self-update for a git checkout.

The updater never rewrites history.  It reads the checkout, fetches from the
remote, and pulls with ``--ff-only`` only when the working tree is clean.
Every git call is bounded by a timeout and never raises: a missing git, a
timeout, or a directory that is not a repository becomes an ``UpdateState``
with ``last_error`` set.

The module reads the remote only in ``check_remote()``.  ``status()``,
``plan()`` and ``version()`` use local git data, so a page can poll them.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import time
from dataclasses import asdict, dataclass
from pathlib import Path

log = logging.getLogger(__name__)

GIT_TIMEOUT_SECS = 20
MAX_OUTPUT_CHARS = 8000

_URL_WITH_AUTH = re.compile(r"([a-z][a-z0-9+.-]*://)[^/\s@]+@", re.IGNORECASE)
MAX_REASON_CHARS = 300
FALLBACK_REMOTE = "origin/main"


@dataclass
class UpdateState:
    """One reading of the checkout and its tracking branch.

    ``available`` is true when git answered every read.  It does not mean
    that an update exists; ``behind`` carries that number.
    """

    current: str = ""
    behind: int = 0
    dirty: bool = False
    branch: str = ""
    remote: str = FALLBACK_REMOTE
    last_check: float = 0.0
    fetched_at: float = 0.0
    last_error: str = ""
    available: bool = False

    def as_dict(self) -> dict:
        """Return the state as a JSON-safe dict."""
        return asdict(self)


def repo_root() -> Path:
    """Return the repository root directory."""
    return Path(__file__).resolve().parent.parent


def _clip(text: object, limit: int = MAX_REASON_CHARS) -> str:
    """Flatten whitespace and cut ``text`` to ``limit`` characters."""
    flat = " ".join(str(text or "").split())
    if len(flat) <= limit:
        return flat
    return flat[: max(0, limit - 3)].rstrip() + "..."


def _first_line(text: object) -> str:
    """Return the first non-empty line of ``text``, stripped."""
    for raw_line in str(text or "").splitlines():
        stripped = raw_line.strip()
        if stripped:
            return stripped
    return ""


def _as_int(value: object, default: int = 0) -> int:
    """Return ``value`` as an int, or ``default`` when it is not a number."""
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _redact_url(text: str) -> str:
    """Hide credentials in a URL that git echoed back."""
    return _URL_WITH_AUTH.sub(r"\1***@", text)


def git(*args: str) -> tuple[int, str]:
    """Run one git command in the repository root.

    Return ``(returncode, stdout + stderr)``.  This function never raises.
    A missing git returns 127 and a timeout returns 124.
    """
    command = " ".join(str(part) for part in args)
    environment = dict(os.environ)
    environment.setdefault("GIT_TERMINAL_PROMPT", "0")
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=str(repo_root()),
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_SECS,
            env=environment,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return (
            124,
            f"git {command} timed out after {GIT_TIMEOUT_SECS} s",
        )
    except FileNotFoundError:
        return (127, "git is not installed or not on PATH")
    except Exception as exc:
        log.debug("updater: git %s failed", command, exc_info=True)
        return (1, f"git {command} failed: {exc}")

    output = f"{result.stdout or ''}{result.stderr or ''}"
    if len(output) > MAX_OUTPUT_CHARS:
        output = output[:MAX_OUTPUT_CHARS]
    return (int(result.returncode), _redact_url(output))


def status() -> UpdateState:
    """Read the branch, head, dirty flag and distance behind the upstream."""
    state = UpdateState(last_check=time.time(), remote=FALLBACK_REMOTE)

    code, output = git("rev-parse", "--abbrev-ref", "HEAD")
    if code != 0:
        state.last_error = _clip(_first_line(output) or "not a git checkout")
        return state
    state.branch = _first_line(output)

    code, output = git("rev-parse", "HEAD")
    if code != 0:
        state.last_error = _clip(_first_line(output) or "could not read HEAD")
        return state
    state.current = _first_line(output)

    code, output = git("status", "--porcelain")
    if code == 0:
        state.dirty = bool(output.strip())
    else:
        state.last_error = _clip(_first_line(output) or "git status failed")

    code, output = git(
        "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"
    )
    upstream = _first_line(output) if code == 0 else ""
    state.remote = upstream or FALLBACK_REMOTE

    code, output = git("rev-list", "--count", "HEAD..@{u}")
    if code != 0:
        state.remote = FALLBACK_REMOTE
        code, output = git(
            "rev-list", "--count", f"HEAD..{FALLBACK_REMOTE}"
        )
    if code == 0:
        state.behind = max(0, _as_int(_first_line(output), 0))
    elif not state.last_error:
        state.last_error = _clip(
            _first_line(output) or "could not count the commits behind"
        )

    state.available = not state.last_error
    state.last_check = time.time()
    return state


def check_remote() -> UpdateState:
    """Fetch from the remote, then return a fresh ``status()`` reading."""
    code = 0
    output = ""
    try:
        code, output = git("fetch", "--quiet")
    except Exception as exc:
        log.debug("updater: fetch raised", exc_info=True)
        code, output = (1, str(exc))

    state = status()
    state.fetched_at = time.time()
    if code != 0:
        state.last_error = _clip(
            _first_line(output) or "git fetch failed"
        )
        state.available = False
    state.last_check = time.time()
    return state


def plan(state: UpdateState | None = None) -> dict:
    """Return whether an update is safe, and why not when it is not.

    The function refuses a checkout where git failed, a detached HEAD, a
    dirty working tree, and a tree that is already up to date.  It never
    resets or discards a local change.
    """
    if state is None:
        state = status()

    reason = ""
    if state.last_error:
        reason = f"git unavailable: {state.last_error}"
    elif state.branch in ("", "HEAD"):
        reason = "detached HEAD: check out a branch first"
    elif state.dirty:
        reason = "working tree has uncommitted changes"
    elif state.behind <= 0:
        reason = "already up to date"

    return {
        "can_update": not reason,
        "reason": reason or f"{state.behind} commit(s) behind {state.remote}",
        "behind": int(state.behind),
        "dirty": bool(state.dirty),
    }


def apply() -> dict:
    """Pull with ``--ff-only`` when the plan allows it.

    Return ``{"ok", "refused", "reason", "before", "after"}``.  A refused
    update never runs ``git pull``.  This function never runs
    ``git reset --hard`` and never forces.
    """
    check = plan()
    if not check["can_update"]:
        return {
            "ok": False,
            "refused": True,
            "reason": check["reason"],
            "before": "",
            "after": "",
        }

    before = status().current
    code, output = git("pull", "--ff-only")
    after_state = status()
    after = after_state.current

    if code != 0:
        return {
            "ok": False,
            "refused": False,
            "reason": _clip(_first_line(output) or "git pull failed"),
            "before": before,
            "after": after,
        }
    return {
        "ok": True,
        "refused": False,
        "reason": "updated",
        "before": before,
        "after": after,
    }


def version() -> str:
    """Return the short head and the commit date.  No network."""
    code, output = git("rev-parse", "--short", "HEAD")
    short = _first_line(output) if code == 0 else ""
    code, output = git("log", "-1", "--format=%cs")
    date = _first_line(output) if code == 0 else ""
    if short and date:
        return f"{short} ({date})"
    if short:
        return short
    return "unknown"
