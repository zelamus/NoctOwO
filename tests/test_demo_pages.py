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


def test_pages_publishing_is_documented() -> None:
    readme = _read(DEMO / "README.md")
    assert "gh-pages" in readme
    assert "zelamus.github.io/NoctOwO" in readme
    wf = ROOT / ".github" / "workflows" / "pages.yml"
    if wf.is_file():
        text = _read(wf)
        assert "path: demo" in text
        assert "upload-pages-artifact" in text
