"""Serve the dashboard in-process and check every page and feature route.

Usage:  .\\.venv\\Scripts\\python.exe scripts\\check_pages.py

Starts the Dashboard cog on a free port with a stub bot, then requests every
registered page and a list of known API routes.  Prints one line per check and
exits non-zero when any check fails.  No Discord connection is opened.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("CHANNEL_ID", "1")
os.environ.pop("DASHBOARD_PASSWORD", None)

import aiohttp

API_ROUTES = [
    "/api/status",
    "/api/config",
    "/api/nav",
    "/api/customcommands",
    "/api/analytics/summary",
    "/api/watchdog",
    "/api/autoenhance",
    "/api/autohunt",
    "/api/autoquest",
    "/api/boss",
    "/api/economy",
    "/api/gambling",
    "/api/giveaway",
    "/api/humanizer",
    "/api/level",
    "/api/accounts",
    "/api/schedule",
    "/api/secrets",
    "/api/logs?lines=5",
]

EXPECTED_PAGES = (
    "accounts",
    "analytics",
    "autoenhance",
    "autohunt",
    "autoquest",
    "boss",
    "commands",
    "council",
    "economy",
    "gambling",
    "giveaway",
    "humanizer",
    "level",
    "logs",
    "maintenance",
    "schedule",
    "secrets",
    "watchdog",
    "welcome",
)

POST_ROUTES = [
    "/api/autoenhance/toggle",
    "/api/autohunt/set",
    "/api/autoquest/toggle",
    "/api/boss/toggle",
    "/api/customcommands/entries",
    "/api/economy/toggle",
    "/api/gambling/toggle",
    "/api/giveaway/toggle",
    "/api/humanizer/set",
    "/api/level/toggle",
    "/api/schedule/settings",
    "/api/schedule/week",
    "/api/watchdog/toggle",
]

WRITE_READ = "/api/boss"
WRITE_SET = "/api/boss/toggle"
WRITE_KEY = "enabled"


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class _StubUser:
    """The user fields a page may read."""

    id = 1
    name = "check"


class _StubChannel:
    """A channel stand-in: an id and a send coroutine.  Nothing is sent."""

    def __init__(self, channel_id: int) -> None:
        self.id = channel_id

    async def send(self, *args: object, **kwargs: object) -> None:
        return None


class _StubBot:
    """The smallest bot the Dashboard needs: a user, a channel, add_cog."""

    def __init__(self) -> None:
        self.user = _StubUser()
        self.channel = _StubChannel(int(os.getenv("CHANNEL_ID", "1")))

    def get_channel(self, channel_id: int) -> None:
        """Return None, so cog_load takes the async fetch path."""
        return

    async def fetch_channel(self, channel_id: int) -> _StubChannel:
        return self.channel

    async def add_cog(self, cog: object) -> None:
        return None


def _secret_values() -> list[str]:
    """Return the real secret values, for a leak check.  Never print them."""
    values: list[str] = []
    root = Path(__file__).resolve().parent.parent
    env_file = root / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            name, sep, value = line.partition("=")
            if not sep or not value.strip():
                continue
            if name.strip().upper() in {
                "TOKEN",
                "PRAY_TOKEN",
                "DASHBOARD_PASSWORD",
                "DASHBOARD_ADMIN_IPS",
                "CAPTCHA_WEBHOOK_URL",
                "WEB_SECRET_KEY",
            }:
                values.append(value.strip())
    accounts_file = root / "accounts.json"
    if accounts_file.exists():
        try:
            data = json.loads(accounts_file.read_text(encoding="utf-8", errors="ignore"))
        except Exception:
            data = None
        profiles = []
        if isinstance(data, list):
            profiles = data
        elif isinstance(data, dict):
            raw = data.get("profiles")
            profiles = raw if isinstance(raw, list) else [data]
        for profile in profiles:
            if not isinstance(profile, dict):
                continue
            for key, value in profile.items():
                if str(key).lower() in {"token", "pray_token"} and isinstance(value, str) and value.strip():
                    values.append(value.strip())
    return values


async def _json_object(response: aiohttp.ClientResponse) -> dict:
    """Return the JSON object in a response body, or an empty dict."""
    try:
        data = await response.json(content_type=None)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


async def main() -> int:
    import cogs.dashboard as dash
    import webui
    from cogs.dashboard import Dashboard

    port = _free_port()
    dash.DASHBOARD_PORT = port
    dash.DASHBOARD_BIND_HOST = "127.0.0.1"

    bot = _StubBot()

    cog = Dashboard(bot)
    failures = 0
    try:
        await cog.cog_load()
    except Exception as exc:
        failures += 1
        print(f"FAIL cog_load {type(exc).__name__}: {exc}")
    if getattr(cog, "_channel", None) is None:
        failures += 1
        print("FAIL cog_load channel not resolved")
    if failures:
        await cog.cog_unload()
        print(f"failures: {failures}")
        return 1
    await asyncio.sleep(0.6)
    base = f"http://127.0.0.1:{port}"
    try:
        async with aiohttp.ClientSession() as session:
            pages = webui.pages(admin_open=True)
            slugs = sorted(page.slug for page in pages)
            print(f"registered pages: {slugs}")
            missing = [name for name in EXPECTED_PAGES if name not in slugs]
            extra = [name for name in slugs if name not in EXPECTED_PAGES]
            if missing or extra:
                failures += 1
                print(f"FAIL page set missing={missing} extra={extra}")
            else:
                print(f"ok   page set {len(slugs)} pages")
            targets = ["/", "/config", "/login"] + [f"/p/{p.slug}" for p in pages]
            for path in targets:
                async with session.get(base + path) as response:
                    body = await response.text()
                ok = response.status == 200 and "<nav" in body
                if path == "/login":
                    ok = response.status in (200, 302)
                failures += 0 if ok else 1
                print(
                    f"{'ok  ' if ok else 'FAIL'} {path:<24} "
                    f"status={response.status} bytes={len(body)}"
                )
            for path in API_ROUTES:
                async with session.get(base + path) as response:
                    body = await response.text()
                ok = response.status == 200 and (
                    path.startswith("/api/logs") or "Traceback" not in body
                )
                failures += 0 if ok else 1
                print(
                    f"{'ok  ' if ok else 'FAIL'} {path:<24} "
                    f"status={response.status} bytes={len(body)}"
                )
            for path in POST_ROUTES:
                async with session.post(base + path, json={}) as response:
                    body = await response.text()
                expected = 400
                ok = response.status == expected
                failures += 0 if ok else 1
                print(
                    f"{'ok  ' if ok else 'FAIL'} POST {path:<19} "
                    f"status={response.status} bytes={len(body)}"
                )
            async with session.get(base + WRITE_READ) as response:
                before = await _json_object(response)
            async with session.post(
                base + WRITE_SET,
                json={"key": WRITE_KEY, "value": before.get(WRITE_KEY)},
            ) as response:
                status = response.status
                wrote = await _json_object(response)
            async with session.get(base + WRITE_READ) as response:
                after = await _json_object(response)
            same = after.get(WRITE_KEY) == before.get(WRITE_KEY)
            ok = status == 200 and wrote.get("ok") is True and same
            failures += 0 if ok else 1
            print(
                f"{'ok  ' if ok else 'FAIL'} POST {WRITE_SET:<19} "
                f"status={status} ok={wrote.get('ok')} unchanged={same}"
            )
            async with session.post(
                base + "/api/economy/toggle",
                json={"key": "enabled", "value": True},
                headers={"Origin": "http://evil.example"},
            ) as response:
                ok = response.status == 403
                failures += 0 if ok else 1
                print(
                    f"{'ok  ' if ok else 'FAIL'} csrf cross-site "
                    f"status={response.status}"
                )
            secrets = _secret_values()
            for path in ("/api/secrets", "/api/accounts", "/api/config", "/config"):
                async with session.get(base + path) as response:
                    body = await response.text()
                leaked = any(value and value in body for value in secrets)
                failures += 1 if leaked else 0
                print(
                    f"{'ok  ' if not leaked else 'FAIL'} leak {path:<17} "
                    f"secrets={len(secrets)} leaked={leaked}"
                )
    finally:
        await cog.cog_unload()
    print(f"failures: {failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
