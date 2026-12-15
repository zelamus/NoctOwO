"""Dev preview: serve the dashboard with no Discord client attached.

Usage:  .\\.venv\\Scripts\\python.exe scripts\\preview_dashboard.py [port]

The dashboard cog needs only a bot-shaped object for `user`, `add_cog`, and
`get_channel`, so a stub is enough to render every page.  No gateway
connection is opened and no command is sent.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("CHANNEL_ID", "1")



def _seed_preview() -> None:
    """Seed fake live state, peer profiles and history. Preview only."""
    import time as _time

    from cogs import analytics as analytics_mod
    from core import account as account_mod
    from core import shared_state

    name = (os.getenv("OWO_ACCOUNT_NAME") or "main").strip() or "main"
    now = _time.time()
    profiles = {}
    for slug, disp, cash, cycle, hunting, gems, star, boxes, crates, nquests, step in (
        ("main", "Walter Main", 1842500, 1320, True, {1, 3, 4}, True, 4, 5, 4, 5000),
        ("alt", "Second Wallet", 642000, 845, True, {1, 3}, False, 14, 12, 2, 6400),
        ("third", "Quiet Saver", 391500, 410, False, {1, 4}, False, 0, 1, 3, 1800),
    ):
        profiles[slug] = (
            disp, cash, cycle, hunting, gems, star, boxes, crates, nquests, step,
        )
    (
        disp, cash, cycle, hunting, gems, star, boxes, crates, nquests, step,
    ) = profiles.get(name, profiles["main"])
    shared_state._state.discord_name = disp
    shared_state._state.discord_id = "100000000000000001"
    shared_state._state.avatar_url = ""
    shared_state._state.cash_balance = cash
    shared_state._state.cycle = cycle
    shared_state._state.started_at = now - 90000
    shared_state._state.active_gems = set(gems)
    shared_state._state.star_gem_active = star
    shared_state._state.star_gems_mode = star
    shared_state._state.required_gems = [1, 3, 4]
    shared_state._state.autohunt_running = hunting
    shared_state._state.lootboxes = boxes
    shared_state._state.crates = crates
    shared_state._state.quests_count = nquests
    shared_state._state.quests = [
        "Hunt 50 times [12 / 50]",
        "Win battles [3 / 10]",
        "Gamble cowoncy [900 / 1000]",
        "Pray [1 / 3]",
        "Hug a friend [2 / 5]",
    ][:nquests]
    shared_state._state.boss_tickets = 2
    shared_state._state.zoo_sold_total = 42000
    shared_state._state.wcl_reset_secs = 7200
    shared_state._state.lootboxes_wcl = 10
    shared_state._state.crates_wcl = 6
    shared_state._state.lootboxes_found_wcl = 4
    shared_state._state.crates_found_wcl = 3
    shared_state._state.events = [
        shared_state.Event(
            kind=shared_state.EventKind.CASH, priority=shared_state.EventPriority.OK,
            ts=now - 600, text="Cash check complete", meta={},
        ),
        shared_state.Event(
            kind=shared_state.EventKind.AUTOHUNT, priority=shared_state.EventPriority.INFO,
            ts=now - 900, text="Autohunt cycle started", meta={},
        ),
        shared_state.Event(
            kind=shared_state.EventKind.GEM, priority=shared_state.EventPriority.OK,
            ts=now - 1800, text="Gems active: 1, 3, 4", meta={},
        ),
    ]
    inv = {
        "crate": {"id": 99, "quantity": crates},
        "box": {"id": 98, "quantity": boxes},
        "egem1": {"id": 11, "quantity": 2},
        "mgem3": {"id": 13, "quantity": 1},
        "rgem4": {"id": 14, "quantity": 3},
        "fstar": {"id": 20, "quantity": 1},
        "lcoin": {"id": 31, "quantity": 240},
        "gem2": {"id": 12, "quantity": 1},
        "hpot": {"id": 41, "quantity": 14},
        "ticket": {"id": 42, "quantity": 2},
        "essence": {"id": 43, "quantity": 57},
        "bone": {"id": 44, "quantity": 8},
        "fang": {"id": 45, "quantity": 5},
        "pelt": {"id": 46, "quantity": 11},
        "scroll": {"id": 47, "quantity": 6},
        "key": {"id": 48, "quantity": 1},
        "rune": {"id": 49, "quantity": 9},
        "bone2": {"id": 50, "quantity": 4},
    }
    import urllib.parse as _urlparse

    for key, entry in inv.items():
        hue = sum(key.encode()) % 360
        label = "".join(
            part[:1] for part in key.replace("gem", " gem").split() if part
        )[:2].upper() or key[:2].upper()
        svg = (
            f"<svg xmlns='http://www.w3.org/2000/svg' width='64' height='64'>"
            f"<rect width='64' height='64' rx='12' fill='hsl({hue} 45% 38%)'/>"
            f"<text x='32' y='41' font-size='22' fill='white' text-anchor='middle'"
            f" font-family='sans-serif'>{label}</text></svg>"
        )
        entry["img"] = "data:image/svg+xml," + _urlparse.quote(svg, safe="")
    shared_state._state.inventory_summary = inv
    shared_state._state.cash_history.clear()
    base = cash - 23 * step
    for i in range(24):
        shared_state._state.cash_history.append(
            {"ts": now - (24 - i) * 3600, "balance": base + i * step}
        )
    ports = {"main": 8099, "alt": 8100, "third": 8101}
    fake = [
        account_mod.Profile(
            name=slug, token="x" * 60, channel_id=1,
            dashboard_port=ports[slug], enabled=True, note="preview",
        )
        for slug in ("main", "alt", "third")
    ]
    account_mod.load = lambda *a, **k: list(fake)
    db_path = os.getenv("OWO_PREVIEW_DB") or str(
        Path(tempfile.gettempdir()) / "preview-analytics.db"
    )
    analytics_mod.configure(db_path)
    analytics_mod._account = name
    _real_now_ms = analytics_mod._now_ms
    _tick = {"n": 0}

    def _fake_now_ms():
        _tick["n"] += 1
        return _real_now_ms() - (120 - _tick["n"]) * 600_000

    analytics_mod._now_ms = _fake_now_ms
    for slug, (_disp, acash, _cyc, _hunt, _gems, _star, *_rest) in profiles.items():
        for i in range(10):
            analytics_mod.record_cash(acash - (9 - i) * 10000, 10000, account=slug)
            analytics_mod.record_command("wh", 120.0, True, account=slug)
    analytics_mod._now_ms = _real_now_ms
    for slug, (_disp, _acash, _cyc, _hunt, _gems, _star, *_rest) in profiles.items():
        analytics_mod.record_command("wb", 140.0, True, account=slug)
        analytics_mod.record_captcha("letter", "onnx", "solved", 0.9, account=slug)
        analytics_mod.record_quest("gamble", "done", 0, account=slug)
        analytics_mod.record_gamble("coinflip", 500, "win", 500, account=slug)
    analytics_mod.flush()
    print(f"preview seed: account={name} db={db_path}", flush=True)


async def main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8099
    os.environ.pop("DASHBOARD_PASSWORD", None)

    if os.getenv("OWO_PREVIEW_SEED") == "1":
        os.environ.setdefault("TOKEN", "preview-only-token-not-real")
        _seed_preview()
    import cogs.dashboard as dash
    from cogs.dashboard import Dashboard

    dash.DASHBOARD_PORT = port
    dash.DASHBOARD_BIND_HOST = "127.0.0.1"

    bot = mock.MagicMock()
    bot.user.id = 1
    bot.user.name = "preview"
    bot.add_cog = mock.AsyncMock()
    bot.get_channel = mock.MagicMock(return_value=None)

    class _Channel:
        """The one channel the preview needs.  No Discord connection opens."""

        id = int(os.getenv("CHANNEL_ID", "1"))
        name = "preview"

        async def send(self, *args, **kwargs):
            return None

    channel = _Channel()
    bot.fetch_channel = mock.AsyncMock(return_value=channel)

    cog = Dashboard(bot)
    await cog.cog_load()
    await asyncio.sleep(0.6)
    print(f"dashboard preview on http://127.0.0.1:{port}/", flush=True)
    print(f"pages: {[p.slug for p in __import__('webui').pages(admin_open=True)]}", flush=True)
    try:
        while True:
            await asyncio.sleep(3600)
    finally:
        await cog.cog_unload()


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(main())
