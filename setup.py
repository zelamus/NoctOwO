#!/usr/bin/env python3
"""setup.py — interactive setup for NoctOwo.

Run it from the repository root:

    python setup.py

The wizard writes account values to `accounts.json`. It writes other
values to `.env` and keeps every existing value and comment there. It
asks only for a value that is missing or bad, and it writes each value
through `cogs.secrets.set_value`.

`python setup.py --check` prints the state and writes nothing.

A token is written only to `accounts.json` and is never logged. Secret keys use
hidden input. `--non-interactive` takes secrets as flags, so keep the
screen and the shell history to yourself.

Exit codes: 0 on success, 1 when a required value is missing or bad, and 2
when the user stops the wizard.
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
from pathlib import Path

from cogs import secrets as secret_store
from cogs import setup_verify
from core import setup_checks
from webui import welcome as welcome_page

ROOT = Path(__file__).resolve().parent

STEP_HELP = {
    "TOKEN": (
        "Discord user token. Open Discord in a browser, press F12, and read "
        "the Authorization header of a request to /api/v9/users/@me."
    ),
    "CHANNEL_ID": (
        "The channel the bot plays in. Turn on Developer Mode, right-click "
        "the channel, and choose Copy Channel ID."
    ),
    "PRAY_TOKEN": "Optional. A second account for praybot.py.",
    "DASHBOARD_PASSWORD": "Optional. Turns on the dashboard login.",
    "CAPTCHA_WEBHOOK_URL": "Optional. A webhook for captcha notices.",
    "YESCAPTCHA_API_KEY": "Optional. YesCaptcha key for the hCaptcha solver.",
}

LABELS = {
    "TOKEN": "Discord token",
    "CHANNEL_ID": "Channel ID",
    "PRAY_TOKEN": "Prayer token",
    "DASHBOARD_PASSWORD": "Dashboard password",
    "CAPTCHA_WEBHOOK_URL": "Captcha webhook URL",
    "YESCAPTCHA_API_KEY": "YesCaptcha API key",
}

SECRET_LIKE = {
    "TOKEN",
    "PRAY_TOKEN",
    "DASHBOARD_PASSWORD",
    "CAPTCHA_WEBHOOK_URL",
    "YESCAPTCHA_API_KEY",
}

ALL_KEYS = setup_checks.ALL_KEYS

KEEP = "keep"
CLEAR = "clear"
SET = "set"


def color(text: str, code: str) -> str:
    """Return ``text`` wrapped in an ANSI colour when the terminal takes one."""
    if not sys.stdout.isatty() or os.name == "nt":
        return text
    if os.environ.get("TERM", "") == "dumb" or os.environ.get("NO_COLOR"):
        return text
    return f"\033[{code}m{text}\033[0m"


def say(text: str = "") -> None:
    print(text)


def good(text: str) -> None:
    say(color(f"  ok  {text}", "32"))


def warn(text: str) -> None:
    say(color(f"  !!  {text}", "33"))


def bad(text: str) -> None:
    say(color(f"  xx  {text}", "31"))


def banner() -> None:
    say("")
    say(color("  NoctOwo setup", "1;36"))
    say("  Account values go to accounts.json. Other values stay in .env.")
    say("")


def env_file() -> Path:
    """Return the `.env` path that the bot reads."""
    return secret_store.env_path()


def read_env(path: Path | None = None) -> dict[str, str]:
    """Return every ``KEY=value`` pair from `.env`. A missing file is empty."""
    target = env_file() if path is None else path
    try:
        text = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    values: dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        name = name.strip()
        if name:
            values[name] = setup_checks.normalize(value)
    return values


def effective_values() -> dict[str, str]:
    """Return the values the bot would read.

    The environment wins, then `.env`, then `config/tokens.txt`.  The token
    file is the documented alternative for ``TOKEN`` and ``PRAY_TOKEN``.
    """
    resolved = secret_store.effective_values()
    return {
        key: setup_checks.normalize(resolved.get(key, ""))
        for key in ALL_KEYS
    }


def states() -> dict[str, str]:
    """Return ``{key: "set"|"unset"}`` for every key the wizard knows."""
    return setup_checks.states(effective_values())


def ensure_env_file() -> bool:
    """Create `.env` from `.env.example` when it is absent.

    Return True when this call created the file. A copy keeps the comments
    that explain each key.
    """
    target = env_file()
    if target.exists():
        return False
    example = ROOT / ".env.example"
    if example.exists():
        target.write_text(example.read_text(encoding="utf-8"), encoding="utf-8")
    else:
        target.write_text("", encoding="utf-8")
    return True


def print_status() -> None:
    """Print one line per key. A value never prints."""
    values = effective_values()
    current = states()
    say("")
    say("  key                     state")
    say("  ----------------------- -----")
    for key in ALL_KEYS:
        label = LABELS.get(key, key)
        mark = current.get(key, "unset")
        show_value = mark == "set" and key not in SECRET_LIKE
        shown = (values.get(key) or label) if show_value else label
        line = f"  {shown:<23} {mark}"
        say(color(line, "32" if mark == "set" else "33"))
    missing = setup_checks.missing_required(current)
    say("")
    if missing:
        bad("missing: " + ", ".join(missing))
    else:
        good("every required key is set")
    say("")


def _ask_line(prompt: str, secret: bool = False) -> str:
    try:
        if secret:
            return getpass.getpass(prompt)
        return input(prompt)
    except EOFError:
        say("")
        warn("no input, so the wizard stops and writes nothing")
        raise SystemExit(2) from None


def ask_key(key: str) -> tuple[str, str]:
    """Ask for one key. Return ``(action, value)``."""
    label = LABELS.get(key, key)
    current = states().get(key, "unset")
    required = key in setup_checks.REQUIRED_KEYS
    hint = STEP_HELP.get(key, "")
    say("")
    say(color(f"  {label}", "1"))
    if hint:
        say(f"  {hint}")
    if current == "set":
        say("  current: set. Press Enter to keep it, or type '-' to clear it.")
    elif not required:
        say("  optional. Press Enter to skip it.")
    while True:
        raw = _ask_line(f"  {key} > ", secret=key in SECRET_LIKE)
        text = setup_checks.normalize(raw)
        if not text:
            if current == "set":
                return KEEP, ""
            if required:
                bad(f"{label} is required")
                continue
            return KEEP, ""
        if text == "-":
            if required:
                bad(f"{label} is required, so it cannot be cleared")
                continue
            return CLEAR, ""
        problem = setup_checks.check(key, text)
        if problem:
            bad(problem)
            continue
        return SET, text


def collect_changes(keys: list[str]) -> dict[str, tuple[str, str]]:
    """Ask for every key and return only the actions the user chose."""
    changes: dict[str, tuple[str, str]] = {}
    for key in keys:
        action, value = ask_key(key)
        if action != KEEP:
            changes[key] = (action, value)
    return changes


def apply_changes(changes: dict[str, tuple[str, str]]) -> list[str]:
    """Write the changes and return the keys that were written."""
    written: list[str] = []
    for key, (action, value) in changes.items():
        if action == CLEAR:
            secret_store.clear_value(key)
        elif action == SET:
            secret_store.set_value(key, value)
        else:
            continue
        written.append(key)
    return written


def changes_from_args(args: argparse.Namespace) -> dict[str, tuple[str, str]]:
    """Build the change set from command line flags."""
    pairs = {
        "TOKEN": args.token,
        "CHANNEL_ID": args.channel_id,
        "PRAY_TOKEN": args.pray_token,
        "DASHBOARD_PASSWORD": args.dashboard_password,
        "CAPTCHA_WEBHOOK_URL": args.webhook,
    }
    changes: dict[str, tuple[str, str]] = {}
    for key, raw in pairs.items():
        if raw is None:
            continue
        text = setup_checks.normalize(raw)
        if not text:
            if key not in setup_checks.REQUIRED_KEYS:
                changes[key] = (CLEAR, "")
            continue
        problem = setup_checks.check(key, text)
        if problem:
            bad(f"{LABELS.get(key, key)}: {problem}")
            raise SystemExit(1)
        changes[key] = (SET, text)
    return changes


def verify_credentials(token: str, channel_id: str, timeout: float = 90.0) -> str | None:
    """Log in once and read the channel. Return None on success.

    The token stays in memory. No log line and no exception message carries it.
    """
    result = setup_verify.verify_sync(token, channel_id, timeout=timeout)
    if not result.ok:
        return result.error
    user = f"{result.account} ({result.user_id})" if result.account else "unknown"
    good(f"logged in as {user}")
    good(f"channel found: #{result.channel}")
    return None


def install_requirements() -> int:
    """Install `requirements.txt` with the interpreter that runs this file."""
    say("")
    say(color("  installing requirements.txt", "1"))
    import subprocess

    code = subprocess.call(
        [sys.executable, "-m", "pip", "install", "-r", str(ROOT / "requirements.txt")]
    )
    if code != 0:
        bad(f"pip exited with code {code}")
        return code
    good("requirements.txt installed")
    return 0


def maybe_verify(args: argparse.Namespace, missing: list[str]) -> bool:
    """Log in once when ``--verify`` is set and every required key is set.

    Return False only when the check ran and Discord refused the values.
    """
    if not args.verify or missing:
        return True
    say(color("  checking the token with Discord", "1"))
    values = effective_values()
    problem = verify_credentials(
        values.get("TOKEN", ""),
        values.get("CHANNEL_ID", ""),
    )
    if problem:
        bad(problem)
        return False
    good("the token and the channel work")
    welcome_page.mark_verified(True)
    return True


def next_steps(missing: list[str]) -> None:
    say("")
    say(color("  Next steps", "1"))
    if missing:
        say("  1. Run this wizard again and fill the keys above.")
        say("  2. Start the bot:  .venv/bin/python bootstrap.py")
        say("  3. Open the dashboard:  http://127.0.0.1:8080")
        return
    say("  1. Start the bot:  .venv/bin/python bootstrap.py")
    say("     On Windows:  .\\.venv\\Scripts\\python.exe bootstrap.py")
    say("  2. Open the dashboard:  http://127.0.0.1:8080")
    say("  3. Finish the walkthrough on the Welcome page.")
    say("")
    say("  A restart is needed after a token or channel change.")


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="setup.py",
        description="Write the NoctOwo .env values.",
    )
    parser.add_argument("--check", action="store_true",
                        help="print the state and write nothing")
    parser.add_argument("--non-interactive", action="store_true",
                        help="write the flags only, never prompt")
    parser.add_argument("--optional", action="store_true",
                        help="also ask for the optional keys")
    parser.add_argument("--install", action="store_true",
                        help="install requirements.txt first")
    parser.add_argument("--verify", action="store_true",
                        help="log in once to check the token and the channel")
    parser.add_argument("--token", default=None)
    parser.add_argument("--channel-id", default=None)
    parser.add_argument("--pray-token", default=None)
    parser.add_argument("--dashboard-password", default=None)
    parser.add_argument("--webhook", default=None)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    banner()

    if args.install and install_requirements() != 0:
        return 1

    if args.check:
        print_status()
        return 1 if setup_checks.missing_required(states()) else 0

    created = ensure_env_file()
    if created:
        say(f"  created {env_file().name} from .env.example")

    try:
        secret_store.seed_primary_from_legacy()
    except Exception:
        warn("could not seed the primary profile from legacy values")

    if args.non_interactive:
        changes = changes_from_args(args)
        if changes:
            written = apply_changes(changes)
            good("wrote " + ", ".join(written))
        print_status()
        missing = setup_checks.missing_required(states())
        checked = maybe_verify(args, missing)
        next_steps(missing)
        return 0 if checked and not missing else 1

    keys = list(setup_checks.REQUIRED_KEYS)
    if args.optional:
        keys += list(setup_checks.OPTIONAL_KEYS)
    changes = collect_changes(keys)
    if not changes:
        warn("nothing to change")
    else:
        say("")
        say("  About to write: " + ", ".join(sorted(changes)))
        answer = setup_checks.normalize(_ask_line("  Write these values? [Y/n] > "))
        if answer and answer[0].lower() != "y":
            warn("cancelled, so .env is unchanged")
            return 2
        written = apply_changes(changes)
        good("wrote " + ", ".join(written))

    print_status()
    missing = setup_checks.missing_required(states())
    checked = maybe_verify(args, missing)
    next_steps(missing)
    say("")
    return 0 if checked and not missing else 1


if __name__ == "__main__":
    raise SystemExit(main())
