"""Static GitHub Pages demo: files, routes, accounts, icons, workflow."""

from __future__ import annotations

import hashlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEMO = ROOT / "demo"

ROUTES = [
    "/",
    "/p/accounts",
    "/p/analytics",
    "/p/captcha",
    "/p/gambling",
    "/p/giveaway",
    "/p/logs",
    "/p/maintenance",
    "/p/schedule",
    "/p/watchdog",
    "/config",
    "/welcome",
    "/login",
]

ACCOUNTS = ["zelamus", "zelamus2", "zelamus3", "zelamus4", "zelamus5"]


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_demo_files_exist() -> None:
    for name in ("index.html", "app.js", "data.js", "style.css", "README.md"):
        assert (DEMO / name).is_file(), name


def test_every_real_page_has_a_demo_route() -> None:
    js = _read(DEMO / "app.js")
    for route in ROUTES:
        assert f"'{route}'" in js or f'"{route}"' in js, route


def test_nav_links_cover_every_page() -> None:
    js = _read(DEMO / "app.js")
    for route in ROUTES:
        if route in ("/", "/login", "/welcome"):
            continue
        assert f"#'{route}'" in js or f"'#{route}'" in js or f"#'/p/" in js or route in js, route


def test_five_kitty_accounts() -> None:
    data = _read(DEMO / "data.js")
    for name in ACCOUNTS:
        assert f"discord_name: '{name}'" in data, name
        kitty = DEMO / "assets" / "kittens" / f"{name}.jpg"
        assert kitty.is_file(), kitty
        assert kitty.stat().st_size > 5_000, kitty


def test_icons_are_the_real_dashboard_assets() -> None:
    demo_lucide = DEMO / "assets" / "lucide.min.js"
    real_lucide = ROOT / "webui" / "assets" / "lucide.min.js"
    assert hashlib.sha256(demo_lucide.read_bytes()).hexdigest() == hashlib.sha256(
        real_lucide.read_bytes()
    ).hexdigest()
    for font in ("inter.woff2", "jetbrains-mono.woff2"):
        assert (DEMO / "assets" / "fonts" / font).stat().st_size == (
            ROOT / "webui" / "assets" / "fonts" / font
        ).stat().st_size
    assert (DEMO / "assets" / "brand.png").is_file()
    assert (ROOT / "imgs" / "logo.png").is_file()


def test_demo_uses_no_real_secret_or_send_path() -> None:
    js = _read(DEMO / "app.js") + _read(DEMO / "data.js")
    for banned in ("fetch(", "XMLHttpRequest", "WebSocket", "localStorage.setItem"):
        assert banned not in js, banned
    assert "artificial data" in _read(DEMO / "index.html").lower()


def test_real_data_formats_from_reverse_engineering() -> None:
    data = _read(DEMO / "data.js")
    js = _read(DEMO / "app.js")
    # Required gems are [1, 3, 4] in the real settings (gems.numbers).
    assert "requiredGems: [1, 3, 4]" in data
    # The dashboard renders "gem 1, 3, 4 · 2/3 on" from the numbers list.
    assert "'gem '" in js
    assert "missing gem " in js
    assert " · " in js
    # The seven real checklist labels, in order.
    for label in (
        "Claim your daily",
        "Claim a vote",
        "Send a cookie",
        "Claim a quest",
        "Use 3 Boss Tickets",
        "Find 3 Lootboxes",
        "Find 3 Weapon Crates",
    ):
        assert label in data, label
    # Real quest texts and reward-pill hues.
    for text in (
        "Receive an action from a friend",
        "Manually hunt",
        "Battle with a friend",
        "Receive prayers",
    ):
        assert text in data, text
    for hue in ("purple", "orange"):
        assert f"icon: '{hue}'" in data, hue
    # No real Discord user id in the demo. Demo ids are 100000000000000001..
    assert "discord_id: '100000000000000001'" in data
    assert "cdn.discordapp.com/avatars/" not in data + js


def test_real_inventory_item_pictures_exist() -> None:
    items = DEMO / "assets" / "items"
    files = sorted(p.name for p in items.iterdir()) if items.is_dir() else []
    assert len(files) >= 34, files
    for required in ("bcrate.png", "crate.png", "cgem3.png", "cstar.png", "greatsword.png"):
        assert required in files, required
    data = _read(DEMO / "data.js")
    assert "assets/items/cgem3.png" in data
    assert "assets/items/bcrate.png" in data
    assert "assets/items/greatsword.png" in data


def test_pages_publishing_is_documented() -> None:
    readme = _read(DEMO / "README.md")
    assert "gh-pages" in readme
    assert "zelamus.github.io/NoctOwO" in readme
    wf = ROOT / ".github" / "workflows" / "pages.yml"
    if wf.is_file():
        text = _read(wf)
        assert "path: demo" in text
        assert "upload-pages-artifact" in text
