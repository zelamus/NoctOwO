#!/usr/bin/env python3
"""bootstrap.py — start the site, then connect the bot in the same process.

The dashboard serves on its normal port from the first moment. When a token
and a channel are stored, the bot connects at once. When they are missing,
the site sends the browser to `/welcome`, and the page starts the bot when the
token check passes. Legacy `.env` account values seed the primary profile in
`accounts.json` once at startup. `--check` writes nothing.

Run it from the repository root:

    .venv/bin/python bootstrap.py

`--check` prints the state and writes nothing. `--headless` suppresses the
browser. `--port` picks another dashboard port.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

if "--check" in sys.argv:
    os.environ.setdefault("OWOSELF_SUPPRESS_CONFIG_MIGRATION", "1")

from cogs import secrets as secret_store
from core import setup_checks

ROOT = Path(__file__).resolve().parent
LOG = logging.getLogger("bootstrap")

STATE_LABELS = {
    "TOKEN": "Discord token",
    "CHANNEL_ID": "Channel ID",
    "PRAY_TOKEN": "Prayer token",
    "DASHBOARD_PASSWORD": "Dashboard password",
    "CAPTCHA_WEBHOOK_URL": "Captcha webhook",
    "YESCAPTCHA_API_KEY": "YesCaptcha API key",
}


def _states() -> dict[str, str]:
    return secret_store.setup_states()


def _missing() -> list[str]:
    return setup_checks.missing_required(_states())


def _headless() -> bool:
    return str(os.getenv("OWOSELF_HEADLESS", "")).strip().lower() in {"1", "true", "yes"}


def needs_wizard(missing: list[str]) -> bool:
    """True while a required value is unset."""
    return bool(missing)


def _seed_legacy() -> bool:
    """Create the primary profile from legacy values.  Never log a value."""
    try:
        return secret_store.seed_primary_from_legacy()
    except Exception as exc:
        LOG.warning(
            "bootstrap: could not seed the primary profile (%s)",
            type(exc).__name__,
        )
        return False


def _print_state() -> int:
    states = _states()
    print("")
    print("  NoctOwo setup state")
    for key in setup_checks.ALL_KEYS:
        label = STATE_LABELS.get(key, key)
        print(f"  {label:<22} {states.get(key, 'unset'):<7} {key}")
    missing = setup_checks.missing_required(states)
    print("")
    if missing:
        print("  missing: " + ", ".join(missing))
        print("  Start the site and open /welcome: python bootstrap.py")
        return 1
    print("  every required value is set")
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Start the NoctOwo site.")
    parser.add_argument("--check", action="store_true", help="Print the state and exit.")
    parser.add_argument("--headless", action="store_true", help="Do not open a browser.")
    parser.add_argument("--no-browser", action="store_true", help="Do not open a browser.")
    parser.add_argument("--force-setup", action="store_true", help="Open /welcome in change mode.")
    parser.add_argument("--terminal-setup", action="store_true", help="Run setup.py first.")
    parser.add_argument("--port", type=int, default=0, help="Dashboard port.")
    parser.add_argument("--delay", type=float, default=0.0, help="Seconds to wait before the bot starts.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.port:
        os.environ["DASHBOARD_PORT"] = str(args.port)
    if args.force_setup:
        os.environ["OWOSELF_FORCE_SETUP"] = "1"
    if args.check:
        previous = os.environ.get("OWOSELF_SUPPRESS_CONFIG_MIGRATION")
        os.environ["OWOSELF_SUPPRESS_CONFIG_MIGRATION"] = "1"
        try:
            return _print_state()
        finally:
            if previous is None:
                os.environ.pop("OWOSELF_SUPPRESS_CONFIG_MIGRATION", None)
            else:
                os.environ["OWOSELF_SUPPRESS_CONFIG_MIGRATION"] = previous
    _seed_legacy()
    if args.terminal_setup:
        import setup

        code = setup.main()
        if code:
            return code
    import main as bot_main

    forwarded = ["--port", str(args.port)] if args.port else []
    if args.delay:
        forwarded += ["--delay", str(args.delay)]
    if args.headless or args.no_browser or _headless():
        forwarded.append("--headless")
    return bot_main.run(forwarded)


if __name__ == "__main__":
    raise SystemExit(main())
