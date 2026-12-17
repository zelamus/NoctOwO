"""webui — page registry for the dashboard.

A feature module registers one ``Page`` and adds its own guarded routes::

    import webui

    def register(app, dashboard):
        webui.register(webui.Page(slug="autoenhance", title="Auto-enhance",
                                  nav="Enhance", body=_BODY, order=30))
        app.router.add_get("/api/autoenhance", dashboard.guard(_handle))

The core imports every module named in ``WEBUI_MODULES``.  A new page needs no
edit outside its own module.
"""

from __future__ import annotations

import html
import importlib
import logging
import pkgutil
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from webui import shell

log = logging.getLogger(__name__)

_CORE_MODULES = frozenset({"auth", "shell"})


@dataclass
class Page:
    """One dashboard page, served at ``/p/<slug>``.

    ``group`` places the page in the top bar: ``"top"`` makes it a top-level
    link, any other value is a menu name.  An empty value falls back to
    ``NAV_GROUP_BY_SLUG`` and then to ``"System"``.

    ``nav_hidden`` keeps the page out of every nav list.  The route still
    works.  First-run pages such as Welcome use it.
    """

    slug: str
    title: str
    nav: str
    body: str | Callable[[Any], str] = ""
    script: str = ""
    order: int = 100
    admin: bool = True
    group: str = ""
    desc: str = ""
    needs_bot: bool = True
    nav_hidden: bool = False


WEBUI_MODULES: tuple[str, ...] = ()

_PAGES: dict[str, Page] = {}
_BASE_CSS = ""

NAV_GROUP_ORDER: tuple[str, ...] = ("Automation", "Economy", "System")

NAV_GROUP_BY_SLUG: dict[str, str] = {
    "analytics": "top",
    "accounts": "top",
    "captcha": "top",
    "giveaway": "Automation",
    "schedule": "Automation",
    "gambling": "Economy",
    "watchdog": "System",
    "logs": "System",
    "maintenance": "System",
}

NAV_DESC: dict[str, str] = {
    "analytics": "History, charts and totals",
    "accounts": "Accounts and processes",
    "captcha": "Captcha history, balance and solving",
    "giveaway": "Auto-join and join history",
    "schedule": "Active hours each week",
    "gambling": "Coinflip, slots, blackjack and limits",
    "watchdog": "Stall detection and restarts",
    "logs": "Event log and filters",
    "maintenance": "Version, backup and restart",
}

NAV_ICON_BY_SLUG: dict[str, str] = {
    "analytics": "chart-line",
    "captcha": "shield-alert",
    "accounts": "users",
    "giveaway": "gift",
    "schedule": "calendar-clock",
    "gambling": "dices",
    "watchdog": "heart-pulse",
    "logs": "file-text",
    "maintenance": "refresh-ccw",
    "welcome": "hand",
}

NAV_GROUP_ICON: dict[str, str] = {
    "Automation": "bot",
    "Economy": "coins",
    "System": "server",
}


def register(page: Page) -> None:
    """Add a page.  A duplicate slug replaces the old page and logs a warning."""
    if page.slug in _PAGES:
        log.warning("webui: duplicate page slug %r replaced", page.slug)
    _PAGES[page.slug] = page


def pages(admin_open: bool = False) -> list[Page]:
    """Registered pages sorted by (order, nav), filtered by the admin flag."""
    items = [page for page in _PAGES.values() if admin_open or not page.admin]
    return sorted(items, key=lambda page: (page.order, page.nav))


def _captcha_is_pending() -> bool:
    """Read the live captcha flags. Return False on a fault."""
    try:
        from core import shared_state

        state = shared_state.get_state_sync()
    except Exception:
        return False
    return bool(
        getattr(state, "captcha_detected", False)
        or getattr(state, "topgg_captcha_pending", False)
    )


def nav_html(current_slug: str = "", admin_open: bool = False) -> str:
    """Inner HTML for ``<nav id="nav">``."""
    current = (current_slug or "").strip("/") or "status"
    captcha_pending = _captcha_is_pending()
    items = [page for page in pages(admin_open) if not page.nav_hidden]
    groups: dict[str, list[Page]] = {}
    for page in items:
        group = page.group or NAV_GROUP_BY_SLUG.get(page.slug, "System")
        groups.setdefault(group, []).append(page)

    links = [_nav_link("/", "Overview", current == "status", desc="Live state",
                       icon="layout-dashboard")]
    links.extend(
        _nav_link(f"/p/{page.slug}", page.nav, page.slug == current,
                  desc=page.desc or NAV_DESC.get(page.slug, ""),
                  icon=NAV_ICON_BY_SLUG.get(page.slug, ""),
                  captcha=page.slug == "captcha",
                  captcha_pending=captcha_pending)
        for page in groups.pop("top", [])
    )
    order = list(NAV_GROUP_ORDER)
    for name in groups:
        if name not in order:
            order.append(name)
    for name in order:
        members = groups.get(name)
        if members:
            links.append(_nav_group(name, members, current, captcha_pending))
    if admin_open:
        links.append(_nav_link("/config", "Settings", current == "config",
                               desc="Every bot setting, in one place",
                               icon="settings"))
    return "".join(links)


def _icon(name: str) -> str:
    if not name:
        return ""
    return f'<i data-lucide="{html.escape(str(name))}"></i>'


def _nav_link(href: str, label: str, active: bool, desc: str = "",
              icon: str = "", captcha: bool = False,
              captcha_pending: bool = False) -> str:
    cls = ' class="active"' if active else ""
    aria = ' aria-current="page"' if active else ""
    tip = f' title="{html.escape(desc)}"' if desc else ""
    marker = ' data-captcha-nav="1"' if captcha else ""
    hidden_style = (
        ' style="display:none"' if captcha and not captcha_pending else ""
    )
    return (
        f'<a href="{html.escape(href)}"{cls}{aria}{tip}{marker}{hidden_style}>'
        f'{_icon(icon)}{html.escape(label)}</a>'
    )


def _nav_group(name: str, members: list[Page], current: str,
               captcha_pending: bool = False) -> str:
    """One menu: a trigger button plus the page links."""
    active = any(page.slug == current for page in members)
    cls = "nav-trigger group-active" if active else "nav-trigger"
    entries = []
    for page in members:
        link_cls = ' class="active"' if page.slug == current else ""
        link_aria = ' aria-current="page"' if page.slug == current else ""
        desc = page.desc or NAV_DESC.get(page.slug, "")
        hint = f"<small>{html.escape(desc)}</small>" if desc else ""
        marker = (
            ' data-captcha-nav="1"' if page.slug == "captcha" else ""
        )
        hidden_style = (
            ' style="display:none"'
            if page.slug == "captcha" and not captcha_pending else ""
        )
        entries.append(
            f'<a href="/p/{html.escape(page.slug)}"{link_cls}{link_aria}{marker}{hidden_style}>'
            f'{_icon(NAV_ICON_BY_SLUG.get(page.slug, ""))}'
            f'{html.escape(page.nav)}{hint}</a>'
        )
    caret = '<i data-lucide="chevron-down" class="caret"></i>'
    return (
        f'<div class="nav-group">{_nav_trigger(cls, name, caret, icon=NAV_GROUP_ICON.get(name, ""))}'
        f'<div class="nav-menu">{"".join(entries)}</div></div>'
    )


def _nav_trigger(cls: str, name: str, caret: str, icon: str = "") -> str:
    label = html.escape(name)
    return (
        f'<button type="button" class="{cls}" aria-expanded="false" '
        f'aria-haspopup="true">{_icon(icon)}{label}{caret}</button>'
    )


def set_base_css(css: str) -> None:
    """Store the shared stylesheet.  Called by the dashboard core only."""
    global _BASE_CSS
    _BASE_CSS = str(css or "")


def base_css() -> str:
    """Return the shared stylesheet text."""
    return _BASE_CSS


def render(page: Page, dashboard: Any, admin_open: bool | None = None) -> str:
    """Build the full document for ``page``.

    ``page.body`` may be HTML text or a callable that takes the dashboard.
    """
    if admin_open is None:
        admin_open = _admin_hint(dashboard)
    body = page.body(dashboard) if callable(page.body) else page.body
    return shell.page_doc(
        page.title,
        nav_html(page.slug, admin_open),
        "" if body is None else str(body),
        page.script,
    )


def _admin_hint(dashboard: Any) -> bool:
    """Best-effort admin flag for a render call that has no request."""
    flag = getattr(dashboard, "nav_admin_open", False)
    if callable(flag):
        try:
            return bool(flag())
        except Exception:
            return False
    return bool(flag)


def install(app: Any, dashboard: Any) -> None:
    """Import every feature module and let it register its page and routes.

    Modules come from ``WEBUI_MODULES`` first, then from every other module in
    this package that exposes ``register(app, dashboard)``.  A module that is
    absent or has no ``register`` is skipped, so a feature ships its page
    without editing this file.
    """
    names: list[str] = list(WEBUI_MODULES)
    for info in pkgutil.iter_modules(__path__):
        name = f"{__name__}.{info.name}"
        if name not in names:
            names.append(name)
    seen: set[str] = set()
    for name in names:
        if name in seen or name.rsplit(".", 1)[-1] in _CORE_MODULES:
            continue
        seen.add(name)
        try:
            module = importlib.import_module(name)
        except ModuleNotFoundError as exc:
            log.warning("webui: module %s skipped: %s", name, exc)
            continue
        except Exception:
            log.exception("webui: module %s failed to import", name)
            continue
        hook = getattr(module, "register", None)
        if not callable(hook):
            continue
        try:
            hook(app, dashboard)
        except Exception:
            log.exception("webui: module %s failed to register", name)
