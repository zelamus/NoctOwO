"""
cogs/dashboard.py — aiohttp.web status dashboard for the NoctOwo.

Serves an HTML dashboard on 0.0.0.0:8080 alongside the Discord selfbot,
sharing the same asyncio event loop.  No external dependencies beyond
aiohttp (already installed).

Admin mode is reachable ONLY from the IPs listed in the ``DASHBOARD_ADMIN_IPS``
env var (comma-separated) and requires clicking a hidden sequence of page
elements in order (see ADMIN_COMBO below).  Everyone else sees a read-only
dashboard.  Bind on 0.0.0.0 so friends on the LAN can view it.

─ Wiring into main.py ──────────────────────────────────────────────────────────
  from cogs.dashboard import Dashboard
  await self.add_cog(Dashboard(self))
────────────────────────────────────────────────────────────────────────────────
"""

import asyncio
import contextlib
import hashlib
import hmac
import html
import inspect
import ipaddress
import json
import logging
import math
import os
import socket
import sys
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp.web
from aiohttp import web
from discord.ext import commands

import webui
import webui.auth
import webui.shell
from cogs import multiaccount
from core import account, config, setup_checks, shared_state

log = logging.getLogger(__name__)

DASHBOARD_BIND_HOST = str(config.get("dashboard.host", "0.0.0.0") or "0.0.0.0")
DASHBOARD_HOST = (
    "127.0.0.1" if DASHBOARD_BIND_HOST in ("0.0.0.0", "::", "") else DASHBOARD_BIND_HOST
)
DASHBOARD_PORT = int(
    os.getenv("DASHBOARD_PORT") or config.get("dashboard.port", 8080) or 8080
)

ASSETS_DIR = Path(__file__).resolve().parent.parent / "webui" / "assets"


_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_ALLOWED_FETCH_SITES = frozenset({"same-origin", "none"})


def _refuse_cross_site(request: web.Request, reason: str) -> web.Response:
    """Log one warning and return the 403 body for a refused request."""
    log.warning(
        "dashboard: refused %s %s from %s: %s",
        request.method,
        request.path,
        request.remote,
        reason,
    )
    return web.json_response({"error": "cross-site request refused"}, status=403)


@web.middleware
async def _csrf_middleware(request: web.Request, handler):
    """Refuse a state change that another site started.

    A browser sends Sec-Fetch-Site and Origin on an unsafe request.
    When either header is present, the request passes only when
    Sec-Fetch-Site is same-origin or none. Any Origin must name this host.
    A request with neither header cannot be a browser CSRF attack.
    A browser always sends Origin on an unsafe request from a page.
    Headerless requests come from non-browser clients such as curl.
    They still pass. The admin gate and the password gate still apply.
    """
    if request.method in _SAFE_METHODS:
        return await handler(request)
    site = (request.headers.get("Sec-Fetch-Site") or "").strip().lower()
    if site and site not in _ALLOWED_FETCH_SITES:
        return _refuse_cross_site(request, f"Sec-Fetch-Site is {site}")
    origin = request.headers.get("Origin")
    if origin:
        origin_host = urlsplit(origin).netloc.lower()
        if not origin_host or origin_host != (request.host or "").lower():
            return _refuse_cross_site(request, "Origin host does not match Host")
    return await handler(request)



_HOST_NAMES: frozenset[str] | None = None


def _allowed_host_names() -> frozenset[str]:
    """Names the dashboard accepts in a Host header, besides an IP literal."""
    global _HOST_NAMES
    if _HOST_NAMES is None:
        names = {"localhost", "localhost.localdomain"}
        try:
            host = socket.gethostname()
        except Exception:
            host = ""
        if host:
            names.add(host.lower())
            names.add(host.split(".")[0].lower())
        _HOST_NAMES = frozenset(names)
    return _HOST_NAMES


def _host_allowed(host: str | None) -> bool:
    """True when the Host header is an IP literal or an allowlisted name."""
    value = (host or "").strip().lower()
    if not value:
        return False
    name = value
    if name.startswith("["):
        end = name.find("]")
        name = name[1:end] if end > 0 else name
    elif name.count(":") == 1:
        name = name.rsplit(":", 1)[0]
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        pass
    return name.rstrip(".") in _allowed_host_names()


@web.middleware
async def _host_middleware(request: web.Request, handler):
    """Refuse a Host header that a DNS-rebinding attack could control."""
    host = request.headers.get("Host")
    if _host_allowed(host):
        return await handler(request)
    log.warning(
        "dashboard: refused %s %s from %s: host %r is not an IP literal "
        "or an allowed name",
        request.method,
        request.path,
        request.remote,
        host,
    )
    return web.json_response({"error": "host not allowed"}, status=403)


@web.middleware
async def _security_headers_middleware(request: web.Request, handler):
    """Stop other sites from framing this app. Stop type sniffing too."""
    try:
        response = await handler(request)
    except web.HTTPException as exc:
        exc.headers["X-Frame-Options"] = "DENY"
        exc.headers["X-Content-Type-Options"] = "nosniff"
        raise
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


ADMIN_COMBO = ("pulse-heart", "kpi-cash", "kpi-cycles", "kpi-uptime", "kpi-onair")

ADMIN_SESSION_SECS = 3600
UNLOCK_MAX_FAILURES = 5
UNLOCK_WINDOW_SECS = 300

_ADMIN_OPEN_PATHS = frozenset({"/api/admin/state", "/api/admin/unlock"})

_ADMIN_GATED_PATHS = frozenset({
    "/api/admin/lock",
    "/api/admin/process-restart",
    "/api/admin/restart",
    "/api/admin/stop",
    "/api/admin/pause",
    "/api/admin/action",
    "/api/admin/command",
    "/api/config",
    "/api/config/reset",
    "/api/captcha/answer",
    "/api/captcha/resume",
})

_DASHBOARD_APP_KEY = web.AppKey("dashboard_server", object)


@web.middleware
async def _admin_middleware(request: web.Request, handler):
    """Reject admin paths before the handler runs.

    The state and unlock routes stay open.
    The handler checks remain as a second gate.
    """
    if request.path in _ADMIN_OPEN_PATHS:
        return await handler(request)
    if request.path in _ADMIN_GATED_PATHS:
        dashboard = request.app.get(_DASHBOARD_APP_KEY)
        if dashboard is None:
            return web.json_response({"error": "not allowed"}, status=403)
        denied = dashboard._require_admin(request)
        if denied is not None:
            return denied
    return await handler(request)


HTML_PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>NoctOwo · dashboard</title>
<link rel="icon" href="/favicon.ico" type="image/png">
<script>try{var t=localStorage.getItem('owo-theme');if(t&&t!=='t3stock'&&['current','t3plum','electric','ocean','ember'].indexOf(t)>-1)document.documentElement.dataset.theme=t;}catch(e){}</script>
<script src="/assets/lucide.min.js"></script>
<style>
/* ═══════════════════════════════════════════════════════════════════════════
   FONTS  (vendored, OFL-1.1, no network needed)
   ═══════════════════════════════════════════════════════════════════════════ */
@font-face{
  font-family:'Inter';
  src:url('/assets/fonts/inter.woff2') format('woff2');
  font-weight:100 900;font-style:normal;font-display:swap;
}
@font-face{
  font-family:'JetBrains Mono';
  src:url('/assets/fonts/jetbrains-mono.woff2') format('woff2');
  font-weight:100 800;font-style:normal;font-display:swap;
}

/* ═══════════════════════════════════════════════════════════════════════════
   TOKENS
   ═══════════════════════════════════════════════════════════════════════════ */
:root{
  --canvas:      #0A0A0A;
  --surface:     #111111;
  --surface-h:   #141414;
  --surface-2:   #1C1C1C;
  --hairline:    #2A2A2A;
  --hairline-2:  rgba(255,255,255,0.08);

  --accent:      #366FFB;
  --accent-hi:   #5B84FC;
  --accent-soft: color-mix(in srgb, var(--accent) 22%, transparent);
  --accent-line: color-mix(in srgb, var(--accent) 55%, transparent);

  --green:       #4ADE80;
  --green-soft:  color-mix(in srgb, var(--green) 18%, transparent);
  --amber:       #FFB900;
  --amber-soft:  color-mix(in srgb, var(--amber) 16%, transparent);
  --red:         #FF6467;
  --red-soft:    color-mix(in srgb, var(--red) 18%, transparent);
  --pink:        #FF7AB6;
  --pink-soft:   color-mix(in srgb, var(--pink) 16%, transparent);
  --cyan:        #38BDF8;
  --violet:      #A78BFA;

  --ink:         #F5F5F5;
  --ink-dim:     #C9C9C9;
  --ink-muted:   #9A9A9A;

  --glow:        rgba(54,111,251,0.16);
  --btn-ink:     #FFFFFF;
  --brand-grad:  linear-gradient(140deg,#5B84FC,#366FFB 55%,#38BDF8);

  --radius:      14px;
  --radius-sm:   9px;
  --radius-xs:   6px;

  --sans: 'Inter', ui-sans-serif, system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif;
  --mono: 'JetBrains Mono', ui-monospace, 'SF Mono', 'Cascadia Code', Consolas, monospace;

  --shadow: 0 1px 2px rgba(0,0,0,0.35), 0 14px 40px -18px rgba(0,0,0,0.65);
  --ease: cubic-bezier(0.2, 0.7, 0.3, 1);
}
*,*::before,*::after{box-sizing:border-box;margin:0;padding:0}
html{font-size:16px}
body{
  font-family:var(--sans);
  font-size:0.94rem;
  background:
    radial-gradient(1200px 600px at 50% -10%, var(--glow), transparent 60%),
    var(--canvas);
  color:var(--ink);
  line-height:1.55;
  padding:0 24px 48px;
  -webkit-font-smoothing:antialiased;
  text-rendering:optimizeLegibility;
}
::selection{background:var(--accent-soft);color:var(--ink)}
a{color:var(--accent);text-decoration:none}
a:hover{color:var(--accent-hi)}
code,kbd,pre{font-family:var(--mono)}
:focus-visible{outline:2px solid var(--accent-line);outline-offset:2px}

/* ═══════════════════════════════════════════════════════════════════════════
   HEADER
   ═══════════════════════════════════════════════════════════════════════════ */
.glass{
  background:color-mix(in srgb, var(--surface) 78%, transparent);
  border:1px solid var(--hairline-2);
  backdrop-filter:blur(18px) saturate(150%);
  -webkit-backdrop-filter:blur(18px) saturate(150%);
  box-shadow:0 1px 0 rgba(255,255,255,0.04) inset, var(--shadow);
}
@supports not (backdrop-filter:blur(1px)){
  .glass{background:rgba(11,12,16,0.97)}
}
#header{
  position:sticky;top:0;z-index:200;
  display:flex;align-items:center;gap:14px;
  width:100%;max-width:1240px;margin:0 auto 24px;
  padding:10px 14px 10px 16px;
  border-radius:0 0 var(--radius) var(--radius);
  border-top:1px solid var(--accent-line);
}
.brand{
  display:inline-flex;align-items:center;gap:9px;
  text-decoration:none;color:var(--ink);flex:0 0 auto;
}
.brand:hover{color:var(--ink)}
.brand-mark{
  display:inline-flex;align-items:center;justify-content:center;
  width:32px;height:32px;border-radius:10px;overflow:hidden;flex:0 0 auto;
  background:var(--brand-grad);
  box-shadow:0 2px 10px color-mix(in srgb, var(--accent) 35%, transparent);
  color:#fff;
}
.brand-mark img{width:100%;height:100%;display:block;object-fit:cover;transform:scale(1.5);transform-origin:50% 42%}
.brand-name{font-weight:700;font-size:1.02rem;letter-spacing:-0.02em}
.pulse-heart{display:none}
#page-foot .dot{
  display:inline-block;width:6px;height:6px;border-radius:50%;vertical-align:1px;
  background:var(--green);box-shadow:0 0 0 3px var(--green-soft);
  transition:background 0.2s;
}
#page-foot .dot.err{background:var(--red);box-shadow:0 0 0 3px var(--red-soft)}
@media(max-width:720px){
  body{padding:0 12px 48px}
  #header{gap:8px;padding:8px 10px}
}

/* ── nav ─────────────────────────────────────────────────────────── */
#nav{
  display:flex;align-items:center;gap:2px;
  margin-left:6px;min-width:0;
  font-family:var(--sans);font-size:0.84rem;font-weight:500;
}
#nav a,#nav .nav-trigger{
  display:inline-flex;align-items:center;gap:5px;
  color:var(--ink-dim);text-decoration:none;
  padding:6px 10px;border-radius:var(--radius-xs);
  border:1px solid transparent;background:none;
  font:inherit;cursor:pointer;white-space:nowrap;
  transition:color 0.15s, background 0.15s;
}
#nav a:hover,#nav .nav-trigger:hover{color:var(--ink);background:var(--surface-h)}
#nav a.active{
  color:var(--accent-hi);
  box-shadow:inset 0 -2px 0 var(--accent);
}
#nav .nav-group{position:relative}
#nav .nav-trigger .caret{
  width:8px;height:8px;opacity:0.6;
  transition:transform 0.18s var(--ease);
}
#nav .nav-group.open .nav-trigger,#nav .nav-group:focus-within .nav-trigger{
  color:var(--ink);background:var(--surface-h);
}
#nav .nav-group.open .caret{transform:rotate(180deg)}
#nav .nav-trigger.group-active{color:var(--accent)}
.nav-menu{
  position:absolute;top:calc(100% + 8px);left:0;z-index:210;
  min-width:248px;padding:6px;
  display:none;flex-direction:column;gap:1px;
  background:var(--surface);border:1px solid var(--hairline);
  border-radius:var(--radius-sm);box-shadow:var(--shadow);
}
.nav-group.open .nav-menu,#nav .nav-group:hover .nav-menu{display:flex}
.nav-menu a{
  display:flex;flex-direction:row;align-items:flex-start;
  column-gap:8px;row-gap:1px;flex-wrap:wrap;
  padding:7px 10px;border-radius:var(--radius-xs);
  color:var(--ink);font-size:0.84rem;line-height:1.3;
}
.nav-menu a:hover{background:var(--surface-h)}
.nav-menu a.active{background:var(--accent-soft);color:var(--accent-hi)}
.nav-menu a small{
  flex-basis:100%;margin-left:22px;
  font-family:var(--mono);font-size:0.72rem;color:var(--ink-muted);
  font-weight:400;letter-spacing:0;
}
.nav-menu .nav-menu-head{
  font-family:var(--mono);font-size:0.72rem;font-weight:600;
  text-transform:uppercase;letter-spacing:0.09em;color:var(--ink-muted);
  padding:7px 10px 3px;
}
/* lucide icons */
.lucide{width:14px;height:14px;flex:none;stroke-width:2.0}
#nav a .lucide,#nav .nav-trigger .lucide{width:15px;height:15px;stroke-width:1.9}
.nav-menu a .lucide{width:15px;height:15px;margin-top:2px;stroke-width:1.9}
.kpi-label .lucide{width:14px;height:14px;stroke-width:2.2}
.card-label .lucide{width:15px;height:15px;stroke-width:2.2}
.btn .lucide{width:14px;height:14px;vertical-align:-2px;stroke-width:2.0}
.btn-primary .lucide{stroke-width:2.4}
.timeline-kind .lucide{width:12px;height:12px;stroke-width:2.2}
.chip .lucide{width:12px;height:12px;stroke-width:1.9}
.icon-slot{display:inline-flex}
.acct-rail-head .lucide{width:14px;height:14px;stroke-width:2.2}
.inv-glyph .lucide{width:18px;height:18px;stroke-width:1.6}
.mini-slot .lucide{width:12px;height:12px;stroke-width:1.6}
.stat span .lucide{stroke-width:2.2}
.page-title .lucide{stroke-width:2.4}
@media(max-width:1180px){
  #nav{flex-wrap:wrap;overflow:visible}
}
@media(max-width:860px){
  #header{flex-wrap:nowrap;align-items:center}
  .brand-name{display:none}
  #nav{order:0;width:auto;flex:1 1 auto;min-width:0;margin-left:0;padding-bottom:0;flex-wrap:nowrap;overflow-x:auto;font-size:0.8rem;gap:0;scrollbar-width:none;mask-image:linear-gradient(to right, black calc(100% - 32px), transparent);-webkit-mask-image:linear-gradient(to right, black calc(100% - 32px), transparent)}
  #nav::-webkit-scrollbar{display:none}
  #nav[data-fade="left"]{mask-image:linear-gradient(to right, transparent, black 32px);-webkit-mask-image:linear-gradient(to right, transparent, black 32px)}
  #nav[data-fade="both"]{mask-image:linear-gradient(to right, transparent, black 32px, black calc(100% - 32px), transparent);-webkit-mask-image:linear-gradient(to right, transparent, black 32px, black calc(100% - 32px), transparent)}
  #nav[data-fade="none"]{mask-image:none;-webkit-mask-image:none}
  #nav a,#nav .nav-trigger{padding:10px 12px;min-height:44px;display:inline-flex;align-items:center}
  .nav-menu{position:fixed;left:12px;right:12px;top:auto;min-width:0}
}

/* ═══════════════════════════════════════════════════════════════════════════
   PAGE  LAYOUT
   ═══════════════════════════════════════════════════════════════════════════ */
#page{max-width:1240px;margin:0 auto 24px}
.page-head{
  display:flex;align-items:flex-end;gap:16px;flex-wrap:wrap;
  justify-content:space-between;
  margin:0 0 18px;
}
.page-title{font-size:1.4rem;font-weight:680;letter-spacing:-0.022em;line-height:1.15}
.page-sub{
  font-size:0.84rem;color:var(--ink-dim);margin-top:5px;
  max-width:82ch;line-height:1.5;
}
.page-actions{margin-left:auto;display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.page-actions .select{width:auto;min-width:168px}
.field-label{font-size:0.79rem;font-weight:600;color:var(--ink)}
.form-note{font-family:var(--mono);font-size:0.73rem;color:var(--ink-muted)}
@media (hover:none){.shortcut-hint{display:none}}
.form-note.ok{color:var(--green)}
.form-note.err{color:var(--red)}
.mini-bar{
  height:4px;border-radius:2px;background:var(--surface-2);
  overflow:hidden;min-width:56px;max-width:140px;
}
.mini-bar>span{display:block;height:100%;background:var(--accent);border-radius:2px}
.pair{display:grid;grid-template-columns:1fr 1fr;gap:8px}
.sample-line{
  display:block;font-family:var(--mono);font-size:0.77rem;
  color:var(--ink-dim);background:var(--surface-h);border:1px solid var(--hairline-2);
  border-radius:var(--radius-xs);padding:7px 9px;overflow-wrap:anywhere;
}
.stat .delta{font-family:var(--mono);font-size:0.72rem;margin-top:3px}
.delta.up{color:var(--green)}
.delta.down{color:var(--red)}
.page-head .page-title{
  font-size:1.45rem;font-weight:700;letter-spacing:-0.025em;line-height:1.2;
}
.page-head .page-sub{
  font-size:0.86rem;color:var(--ink-dim);margin-top:2px;max-width:70ch;
}
.page-head .page-actions{
  margin-left:auto;display:flex;align-items:center;gap:8px;flex-wrap:wrap;
}
.page-actions .as-of{
  font-family:var(--mono);font-size:0.72rem;color:var(--ink-muted);
}
@media(max-width:640px){
  .page-head .page-actions{margin-left:0;width:100%}
}

.app{
  max-width:1240px;margin:0 auto;
  display:grid;grid-template-columns:repeat(12,minmax(0,1fr));
  gap:18px;align-items:stretch;
}
#primary{grid-column:span 8;min-width:0}
#secondary{grid-column:span 4;min-width:0}
#primary,#secondary{display:flex;flex-direction:column;gap:18px}
@media(max-width:1023px){
  #primary,#secondary{grid-column:span 12}
}
@media(max-width:560px){
  .app{gap:12px}
  #primary,#secondary{gap:12px}
}

/* ═══════════════════════════════════════════════════════════════════════════
   CARD
   ═══════════════════════════════════════════════════════════════════════════ */
.card{
  background:var(--surface);
  border:1px solid var(--hairline-2);
  border-radius:var(--radius);
  padding:18px 20px;
  position:relative;
  box-shadow:var(--shadow);
  min-width:0;
}
.card > *:last-child{margin-bottom:0}
.card::before{
  content:'';position:absolute;top:0;left:18px;right:18px;height:1px;
  background:linear-gradient(90deg,transparent,rgba(255,255,255,0.10),transparent);
  pointer-events:none;
}
.card[hidden]{display:none}
.card-label{
  font-family:var(--mono);font-size:0.76rem;font-weight:600;
  text-transform:uppercase;letter-spacing:0.1em;
  color:var(--ink-muted);margin-bottom:10px;
  display:flex;align-items:center;gap:8px;
}
.card-head{
  display:flex;align-items:center;gap:10px;flex-wrap:wrap;
  margin-bottom:12px;
}
.card-head .card-label{margin:0}
.card-head .card-actions{margin-left:auto;display:flex;align-items:center;gap:6px}
.card-title{font-size:0.95rem;font-weight:600;letter-spacing:-0.01em}
.card-sub{font-size:0.84rem;color:var(--ink-dim);margin-top:2px}
.card-null{
  font-size:0.82rem;color:var(--ink-muted);
  padding:16px 0;text-align:center;
}
.card-rows{display:flex;flex-direction:column;gap:2px}

/* ── 12-column card spans ────────────────────────────────────────── */
.col-3{grid-column:span 3}
.col-4{grid-column:span 4}
.col-5{grid-column:span 5}
.col-6{grid-column:span 6}
.col-7{grid-column:span 7}
.col-8{grid-column:span 8}
.col-9{grid-column:span 9}
.col-12{grid-column:span 12}
@media(max-width:1023px){
  .col-3,.col-4,.col-5,.col-6,.col-7,.col-8,.col-9{grid-column:span 12}
}

/* ── key/value rows ──────────────────────────────────────────────── */
.kv-list{display:flex;flex-direction:column}
.kv{
  display:flex;justify-content:space-between;align-items:baseline;gap:10px;
  padding:8px 0;border-bottom:1px solid var(--hairline-2);
  font-size:0.84rem;
}
.kv:last-child{border-bottom:none}
.kv span{color:var(--ink-muted)}
.kv strong{color:var(--ink);font-weight:550;text-align:right;font-variant-numeric:tabular-nums}
.cash-foot{
  display:flex;justify-content:space-between;
  font-family:var(--mono);font-size:0.72rem;color:var(--ink-muted);
  margin-top:8px;
}
.gem-foot{margin-top:12px;display:flex;gap:6px;flex-wrap:wrap}
.hr{border:0;border-top:1px solid var(--hairline-2);margin:14px 0}

/* ── KPI strip ───────────────────────────────────────────────────── */
#kpi{
  max-width:1240px;margin:0 auto 18px;padding:0;
  display:grid;grid-template-columns:repeat(4,1fr);gap:18px;
  border-radius:0;background:none;
  backdrop-filter:none;box-shadow:none;border:0;
}
#kpi.glass{background:none}
.kpi-item{
  background:var(--surface);
  border:1px solid var(--hairline-2);
  border-radius:var(--radius);
  padding:14px 16px;
  box-shadow:var(--shadow);
  min-width:0;
}
.kpi-label{
  font-family:var(--mono);font-size:0.72rem;font-weight:600;
  text-transform:uppercase;letter-spacing:0.1em;
  color:var(--ink-muted);margin-bottom:5px;
  display:flex;align-items:center;gap:8px;
}
.kpi-value{
  font-weight:650;font-size:1.65rem;letter-spacing:-0.035em;
  color:var(--ink);line-height:1.15;
  font-variant-numeric:tabular-nums;
  white-space:nowrap;overflow:hidden;text-overflow:ellipsis;
}
.kpi-value.live{color:var(--ink)}
.kpi-sub{
  font-family:var(--mono);font-size:0.72rem;color:var(--ink-muted);
  margin-top:3px;
}
.kpi-sub-row{display:flex;gap:22px;margin-bottom:10px;flex-wrap:wrap}
.kpi-sub-item{
  font-family:var(--mono);font-size:0.73rem;color:var(--ink-muted);
}
.kpi-sub-item strong{
  font-family:var(--sans);font-weight:650;font-size:1.05rem;
  color:var(--ink);margin-left:5px;font-variant-numeric:tabular-nums;
}
@media(max-width:900px){#kpi{grid-template-columns:repeat(2,1fr)}}
@media(max-width:480px){#kpi{grid-template-columns:1fr}}

/* ── stat cards (feature pages) ──────────────────────────────────── */
.stat-grid{
  display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));
  gap:10px;margin:0 0 14px;
}
.stat{
  background:var(--surface-h);border:1px solid var(--hairline-2);
  border-radius:var(--radius-sm);padding:10px 12px;min-width:0;
}
.stat span{
  display:block;font-family:var(--mono);font-size:0.72rem;font-weight:600;
  letter-spacing:0.09em;text-transform:uppercase;color:var(--ink-muted);
}
.stat b{
  display:block;margin-top:4px;font-family:var(--sans);
  font-size:1.05rem;font-weight:650;color:var(--ink);
  font-variant-numeric:tabular-nums;overflow-wrap:anywhere;
}
.stat small{display:block;margin-top:2px;font-size:0.73rem;color:var(--ink-muted)}

/* ═══════════════════════════════════════════════════════════════════════════
   FORMS
   ═══════════════════════════════════════════════════════════════════════════ */
.form-grid{
  display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));
  gap:14px 16px;
}
.field{display:flex;flex-direction:column;gap:5px;min-width:0}
.field > label,.field-label{
  font-size:0.8rem;font-weight:550;color:var(--ink);
  display:flex;align-items:center;gap:6px;flex-wrap:wrap;
}
.field-help,.field small{
  font-size:0.75rem;line-height:1.45;color:var(--ink-muted);
}
.input,.select,.textarea,
.field input[type=text],.field input[type=number],.field input[type=search],
.field input[type=password],.field select,.field textarea{
  width:100%;
  background:var(--canvas);
  color:var(--ink);
  border:1px solid var(--hairline);
  border-radius:var(--radius-xs);
  padding:8px 10px;
  font-family:var(--mono);font-size:0.8rem;
  outline:none;transition:border-color 0.15s, box-shadow 0.15s;
}
.input:focus,.select:focus,.textarea:focus,
.field input:focus,.field select:focus,.field textarea:focus{
  border-color:var(--accent-line);
  box-shadow:0 0 0 3px color-mix(in srgb, var(--accent) 12%, transparent);
}
.input:disabled,.field input:disabled,.field select:disabled{
  opacity:0.5;cursor:not-allowed;
}
.textarea,.field textarea{resize:vertical;min-height:84px;line-height:1.5}
.field input[type=checkbox]{
  width:15px;height:15px;accent-color:var(--accent);margin:0;
}
.switch-row{display:flex;align-items:center;gap:9px;cursor:pointer;font-size:0.84rem}
.switch-field{
  position:relative;display:grid;grid-template-columns:minmax(0,1fr) auto;
  gap:2px 12px;align-items:center;cursor:pointer;
}
.switch-field .field-label{grid-column:1;grid-row:1}
.switch-field small{grid-column:1;grid-row:2}
.switch-field input[type=checkbox]{
  grid-column:2;grid-row:1 / span 2;
  appearance:none;-webkit-appearance:none;
  width:34px;height:20px;border-radius:20px;margin:0;
  background:var(--surface-2);border:1px solid var(--hairline);
  position:relative;cursor:pointer;transition:background 0.15s, border-color 0.15s;
}
.switch-field input[type=checkbox]::after{
  content:'';position:absolute;top:2px;left:2px;width:14px;height:14px;
  border-radius:50%;background:var(--ink-muted);transition:left 0.15s var(--ease), background 0.15s;
}
.switch-field input[type=checkbox]:checked{background:var(--accent);border-color:var(--accent)}
.switch-field input[type=checkbox]:checked::after{left:16px;background:#fff}
.stack{display:flex;flex-direction:column;gap:18px}

/* ── charts ──────────────────────────────────────────────────────── */
.chart{width:100%;min-width:0}
.chart-empty{
  display:flex;align-items:center;justify-content:center;
  height:100%;min-height:90px;
  font-size:0.84rem;color:var(--ink-muted);
}
.chart-legend{
  display:flex;gap:14px;flex-wrap:wrap;
  font-size:0.79rem;color:var(--ink-dim);margin-top:10px;
}
.chart-legend .lg{display:inline-flex;align-items:center;gap:6px}
.chart-legend .sw{width:8px;height:8px;border-radius:2px;background:var(--accent);flex:0 0 auto}
.chart-legend .val{
  font-family:var(--mono);font-size:0.73rem;color:var(--ink);
  font-variant-numeric:tabular-nums;
}
.chart-grid{display:grid;grid-template-columns:minmax(0,1fr) 210px;gap:20px;align-items:center}
@media(max-width:760px){.chart-grid{grid-template-columns:1fr}}
.toolbar{
  display:flex;align-items:center;gap:10px;flex-wrap:wrap;
  margin:0 0 14px;
}
.toolbar .spacer{flex:1}
.form-actions{
  display:flex;align-items:center;gap:10px;flex-wrap:wrap;
  margin-top:16px;padding-top:14px;border-top:1px solid var(--hairline-2);
}
.form-actions .form-note{
  font-family:var(--mono);font-size:0.72rem;color:var(--ink-muted);
}
.segmented{
  display:inline-flex;background:var(--canvas);
  border:1px solid var(--hairline);border-radius:var(--radius-xs);padding:2px;
}
.segmented button{
  font-family:var(--mono);font-size:0.73rem;font-weight:500;
  color:var(--ink-dim);background:none;border:0;border-radius:4px;
  padding:4px 9px;cursor:pointer;
}
.segmented button:hover{color:var(--ink)}
.segmented button.active{background:var(--surface-2);color:var(--ink)}

/* ═══════════════════════════════════════════════════════════════════════════
   BUTTONS
   ═══════════════════════════════════════════════════════════════════════════ */
.btn{
  display:inline-flex;align-items:center;justify-content:center;gap:6px;
  font-family:var(--sans);font-size:0.8rem;font-weight:550;
  color:var(--ink);background:var(--surface-2);
  border:1px solid var(--hairline);border-radius:var(--radius-xs);
  padding:7px 12px;cursor:pointer;white-space:nowrap;
  transition:background 0.15s, border-color 0.15s, color 0.15s;
}
.btn:hover{background:color-mix(in srgb, var(--surface-2) 75%, var(--ink) 12%);border-color:var(--hairline);color:var(--ink)}
.btn:disabled{opacity:0.5;cursor:not-allowed}
.btn-primary{
  background:var(--accent);border-color:var(--accent);color:var(--btn-ink);
  font-weight:650;
}
.btn-primary:hover{background:var(--accent-hi);border-color:var(--accent-hi);color:var(--btn-ink)}
.btn-ghost{background:transparent;border-color:transparent;color:var(--ink-dim)}
.card-head .btn-ghost,.card-actions .btn-ghost{
  border-color:var(--hairline-2);background:var(--surface-h);
}
.btn-ghost:hover{background:var(--surface-h);color:var(--ink)}
.btn-danger{color:var(--red)}
.btn-danger:hover{border-color:var(--red);background:var(--red-soft)}
.btn.btn-sm{padding:4px 9px;font-size:0.75rem}
.btn.armed{background:var(--red-soft);color:var(--red);border-color:var(--red)}
.btn.btn-paused{background:var(--amber-soft);color:var(--amber);border-color:var(--amber)}

/* ═══════════════════════════════════════════════════════════════════════════
   BADGES  /  PILLS
   ═══════════════════════════════════════════════════════════════════════════ */
.badge{
  display:inline-flex;align-items:center;gap:5px;
  font-family:var(--mono);font-size:0.72rem;font-weight:500;
  color:var(--ink-dim);background:var(--surface-h);
  border:1px solid var(--hairline);border-radius:20px;
  padding:2px 8px;white-space:nowrap;
}
.badge.ok{color:var(--green);background:var(--green-soft);border-color:color-mix(in srgb, var(--green) 30%, transparent)}
.badge.warn{color:var(--amber);background:var(--amber-soft);border-color:color-mix(in srgb, var(--amber) 30%, transparent)}
.badge.err{color:var(--red);background:var(--red-soft);border-color:color-mix(in srgb, var(--red) 30%, transparent)}
.badge.accent{color:var(--accent-hi);background:var(--accent-soft);border-color:var(--accent-line)}
.badge.live{color:var(--pink);background:var(--pink-soft);border-color:color-mix(in srgb, var(--pink) 30%, transparent)}
.badge .badge-dot{width:5px;height:5px;border-radius:50%;background:currentColor}
.status-pill{
  display:inline-flex;align-items:center;gap:5px;text-transform:capitalize;
  font-family:var(--mono);font-size:0.72rem;font-weight:600;
  padding:2px 9px;border-radius:20px;
  background:var(--surface-h);color:var(--ink-dim);
  border:1px solid var(--hairline);
}
.status-pill.running{background:var(--green-soft);color:var(--green);border-color:color-mix(in srgb, var(--green) 30%, transparent)}
.status-pill.waiting{background:var(--amber-soft);color:var(--amber);border-color:color-mix(in srgb, var(--amber) 30%, transparent)}

/* ═══════════════════════════════════════════════════════════════════════════
   TABLE
   ═══════════════════════════════════════════════════════════════════════════ */
.table{width:100%;border-collapse:collapse;font-size:0.88rem}
.table:has(tbody:empty) thead{display:none}
.table th{
  text-align:left;padding:8px 10px;
  font-family:var(--mono);font-size:0.76rem;font-weight:600;
  letter-spacing:0.09em;text-transform:uppercase;color:var(--ink-muted);
  border-bottom:1px solid var(--hairline);
}
.table td{
  padding:9px 10px;border-bottom:1px solid var(--hairline-2);vertical-align:middle;
  color:var(--ink-dim);overflow-wrap:anywhere;
}
.table tr:last-child td{border-bottom:none}
.table td.num,.table th.num{text-align:right;font-variant-numeric:tabular-nums}
.table.log-table td{vertical-align:top}
.table.log-table td.log-text{
  font-family:var(--mono);font-size:0.76rem;line-height:1.55;
  color:var(--ink-dim);white-space:pre-wrap;
}
.table td strong{color:var(--ink);font-weight:550}
.table tbody tr:hover td{background:rgba(255,255,255,0.015)}

/* ═══════════════════════════════════════════════════════════════════════════
   STATUS PAGE PARTS
   ═══════════════════════════════════════════════════════════════════════════ */
.cash-detail-header{display:flex;align-items:baseline;gap:12px;margin-bottom:2px;flex-wrap:wrap}
.cash-detail-header .big-num{
  font-weight:650;font-size:2.1rem;letter-spacing:-0.04em;line-height:1.1;
  color:var(--ink);font-variant-numeric:tabular-nums;
}
.cash-detail-header .big-num.null{color:var(--ink-muted)}
.cash-detail-header .unit{font-family:var(--mono);font-size:0.73rem;color:var(--ink-muted)}
#spark-cash{margin-top:6px;min-height:56px}

.inv-row{
  display:flex;justify-content:space-between;align-items:center;
  padding:6px 0;border-bottom:1px solid var(--hairline-2);
  font-size:0.82rem;color:var(--ink-dim);
}
.inv-row:last-child{border-bottom:none}
.inv-row .qty{color:var(--ink);font-weight:600;font-variant-numeric:tabular-nums}
.inv-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(96px,1fr));gap:8px}
.inv-cell{
  position:relative;background:var(--surface-h);
  border:1px solid var(--hairline-2);border-radius:var(--radius-sm);
  padding:9px 6px 7px;display:flex;flex-direction:column;align-items:center;gap:5px;
  min-height:88px;
}
.inv-cell img{width:40px;height:40px;object-fit:contain;display:block}
.inv-media{min-height:40px;width:100%;display:flex;align-items:center;justify-content:center}
.inv-glyph{color:var(--ink-muted);opacity:0.7;display:inline-flex}
.inv-cell .qty-badge{
  position:absolute;top:5px;right:6px;
  font-family:var(--mono);font-size:0.72rem;font-weight:700;color:var(--ink);
  background:rgba(0,0,0,0.5);border:1px solid var(--hairline);
  border-radius:10px;padding:0 6px;line-height:1.6;
}
.inv-cell .inv-name{
  font-family:var(--mono);font-size:0.72rem;line-height:1.35;color:var(--ink-muted);
  text-align:center;max-width:100%;overflow:hidden;display:-webkit-box;
  -webkit-line-clamp:2;-webkit-box-orient:vertical;
}
.box-showcase{display:flex;gap:10px;margin-bottom:10px;flex-wrap:wrap}
.box-cell{
  display:flex;align-items:center;gap:9px;background:var(--surface-h);
  border:1px solid var(--hairline-2);border-radius:var(--radius-sm);
  padding:6px 12px 6px 8px;
}
.box-cell img{width:30px;height:30px;object-fit:contain;display:block}
.box-cell .box-count{
  font-family:var(--mono);font-size:0.84rem;font-weight:700;color:var(--ink);
  font-variant-numeric:tabular-nums;
}

.gem-row{display:flex;flex-wrap:wrap;gap:6px;margin-top:2px}
.gem-tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(62px,1fr));gap:6px;margin-top:2px}
.gem-tile{
  background:var(--surface-h);border:1px solid var(--hairline-2);
  border-radius:var(--radius-sm);padding:6px 4px;
  display:flex;flex-direction:column;align-items:center;gap:5px;min-height:88px;
}
.gem-tile img{width:64px;height:64px;object-fit:contain;display:block}
.gem-tile{position:relative}
.gem-tile .qty-badge{top:5px;right:6px}
.gem-tile.miss{border-color:color-mix(in srgb, var(--amber) 35%, transparent);opacity:0.45;filter:grayscale(1)}
.gem-estimate-line{font-size:0.85rem;color:var(--ink-dim);margin-top:4px}
.gem-estimate-line strong{color:var(--ink)}
#card-gems{display:flex;flex-direction:column}
#gem-estimate{margin-top:12px;border-top:1px solid var(--hairline-2);padding-top:10px}
.gem-est-row{display:flex;align-items:center;gap:8px;margin-top:7px}
.gem-est-row img{width:20px;height:20px;object-fit:contain}
.gem-est-name{font-family:var(--mono);font-size:0.72rem;color:var(--ink-dim);min-width:44px}
.gem-est-bar{flex:1;height:5px;background:var(--surface-2);border-radius:3px;overflow:hidden}
.gem-est-bar span{display:block;height:100%;background:var(--accent)}
.gem-est-bar span.limit{background:var(--amber)}
.gem-est-val{font-family:var(--mono);font-size:0.72rem;color:var(--ink);min-width:52px;text-align:right}
#card-gems .card-label{display:flex;align-items:center;gap:8px;flex-wrap:nowrap;white-space:nowrap}
.gem-req{font-family:var(--mono);font-size:0.62rem;font-weight:400;letter-spacing:0;text-transform:none;color:var(--ink-muted);white-space:nowrap}
.gem-strip>.gem-tiles{flex:1 1 100%}
#card-inventory{display:flex;flex-direction:column}
#card-inventory .inv-scroll{flex:1 1 384px;min-height:0;overflow-y:auto;scrollbar-width:thin;padding-right:2px}
#card-quests{display:flex;flex-direction:column}
#quest-list{flex:1;display:flex;flex-direction:column}
#inv-list .inv-grid{grid-template-columns:repeat(4,minmax(0,1fr))}
.gem-tile-label{
  font-family:var(--mono);font-size:0.72rem;color:var(--ink-muted);
  text-align:center;max-width:100%;white-space:nowrap;overflow:hidden;
  text-overflow:ellipsis;
}
.gem-badge{
  font-family:var(--mono);font-size:0.75rem;font-weight:550;
  padding:3px 9px;border-radius:6px;
  background:var(--accent-soft);color:var(--accent-hi);
  border:1px solid var(--accent-line);
}
.gem-badge.star{background:rgba(180,156,255,0.12);color:var(--violet);border-color:rgba(180,156,255,0.3)}
.gem-badge.live{background:var(--pink-soft);color:var(--pink);border-color:color-mix(in srgb, var(--pink) 30%, transparent)}
.gem-strip{display:flex;flex-wrap:wrap;gap:6px}
.gem-chip{
  display:inline-flex;align-items:center;gap:6px;
  font-family:var(--mono);font-size:0.73rem;font-weight:500;
  padding:4px 9px;border-radius:20px;
  background:var(--surface-h);color:var(--ink-muted);
  border:1px solid var(--hairline);
}
.gem-chip.on{
  color:var(--green);background:var(--green-soft);
  border-color:color-mix(in srgb, var(--green) 30%, transparent);
}
.gem-chip .gem-chip-dot{width:5px;height:5px;border-radius:50%;background:currentColor;opacity:0.8}
.gem-chip.miss{color:var(--amber);border-color:color-mix(in srgb, var(--amber) 35%, transparent);background:color-mix(in srgb, var(--amber) 8%, transparent)}
.gem-chip img{width:18px;height:18px;object-fit:contain}
.expand-btn{
  display:inline-flex;align-items:center;gap:6px;margin-top:10px;
  font-family:var(--mono);font-size:0.73rem;color:var(--ink-dim);
  background:var(--surface-h);border:1px solid var(--hairline);
  border-radius:20px;padding:4px 11px;cursor:pointer;
}
.expand-btn:hover{color:var(--ink);border-color:var(--hairline-2)}
.expand-btn .chev{transition:transform 0.2s var(--ease);font-size:0.62rem}
.expand-btn[aria-expanded="true"] .chev{transform:rotate(180deg)}
[hidden]{display:none!important}
.ov-shell{display:grid;grid-template-columns:254px minmax(0,1fr);gap:14px;align-items:start;max-width:1240px;margin:0 auto;width:100%}
.acct-rail{
  position:sticky;top:74px;display:flex;flex-direction:column;gap:3px;
  background:var(--surface);border:1px solid var(--hairline-2);
  border-radius:var(--radius);padding:8px;
}
.acct-rail-head{
  font-family:var(--mono);font-size:0.7rem;font-weight:600;letter-spacing:0.08em;
  text-transform:uppercase;color:var(--ink-muted);padding:2px 6px 8px;
  display:flex;align-items:center;gap:8px;
}
.acct-row{
  display:flex;align-items:center;gap:8px;width:100%;text-align:left;
  padding:7px 8px;border-radius:10px;border:1px solid transparent;
  background:transparent;color:var(--ink-dim);cursor:pointer;font-family:inherit;
}
.acct-row:hover{background:var(--surface-h);color:var(--ink)}
.acct-row.is-active{background:var(--surface-h);border-color:var(--hairline);color:var(--ink);box-shadow:inset 2px 0 0 var(--accent)}
.acct-row:focus-visible{outline:2px solid var(--accent);outline-offset:1px}
.acct-ava{
  flex:0 0 auto;width:32px;height:32px;border-radius:50%;position:relative;
  display:flex;align-items:center;justify-content:center;overflow:hidden;
  background:var(--surface-2);color:var(--ink);font-size:0.8rem;font-weight:700;
  border:1px solid var(--hairline);
}
.acct-ava img{width:100%;height:100%;object-fit:cover;display:block}
.acct-ava.all-ava{background:var(--accent-soft);color:var(--accent-hi);border-color:var(--accent-line)}
.acct-dot{position:absolute;right:0;bottom:0;width:9px;height:9px;border-radius:50%;background:var(--ink-muted);border:2px solid var(--surface)}
.acct-dot.on{background:var(--green)}
.acct-dot.hunting{background:var(--accent);animation:pulse 1.6s ease-in-out infinite}
.acct-dot.warn{background:var(--amber)}
.acct-meta{min-width:0;flex:1}
.acct-name{display:block;font-size:0.82rem;font-weight:600;color:inherit;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.acct-sub{display:block;font-family:var(--mono);font-size:0.7rem;color:var(--ink-muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.acct-cash{flex:0 0 auto;text-align:right;font-family:var(--mono);font-size:0.76rem;color:var(--ink-dim);font-variant-numeric:tabular-nums}
.acct-cash b{display:block;color:var(--ink);font-size:0.8rem}
.acct-rail-foot{font-size:0.72rem;color:var(--ink-muted);line-height:1.5;padding:8px 6px 0;border-top:1px solid var(--hairline-2);margin-top:6px}
.share-bar{display:flex;height:10px;border-radius:5px;overflow:hidden;background:var(--surface-2);margin:8px 0 10px}
.share-seg{height:100%;min-width:2px}
.share-legend{display:flex;flex-wrap:wrap;gap:5px 14px;font-size:0.78rem;color:var(--ink-dim)}
.share-legend .lg b{color:var(--ink)}
.mini-slots{display:inline-flex;gap:4px;align-items:center}
.mini-slot{width:18px;height:18px;border-radius:5px;display:inline-flex;align-items:center;justify-content:center;font-family:var(--mono);font-size:0.62rem;border:1px solid var(--hairline);color:var(--ink-muted);background:var(--surface-h)}
.mini-slot.on{color:var(--green);border-color:color-mix(in srgb, var(--green) 35%, transparent)}
.mini-slot.star-on{color:var(--violet);border-color:rgba(180,156,255,0.4)}
.leader-row{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px}
@media(max-width:900px){.leader-row{grid-template-columns:repeat(2,minmax(0,1fr))}}
.leader-chip{display:flex;flex-direction:column;gap:2px;background:var(--surface-h);border:1px solid var(--hairline-2);border-radius:var(--radius-sm);padding:8px 12px;min-width:130px}
.leader-chip .k{font-family:var(--mono);font-size:0.68rem;text-transform:uppercase;letter-spacing:0.07em;color:var(--ink-muted)}
.leader-chip .v{font-size:0.85rem;font-weight:600;color:var(--ink)}
.leader-chip .s{font-family:var(--mono);font-size:0.72rem;color:var(--ink-muted)}
.attn-list{display:grid;gap:6px}
.attn-item{display:flex;gap:8px;align-items:baseline;font-size:0.82rem;color:var(--ink-dim)}
.attn-item::before{content:"";width:7px;height:7px;border-radius:50%;background:var(--amber);flex:0 0 auto;transform:translateY(-1px)}
@media(max-width:900px){
  .ov-shell{grid-template-columns:1fr}
  .acct-rail{position:static;flex-direction:row;overflow-x:auto;align-items:stretch}
  .acct-rail-head{display:none}
  .acct-row{min-width:196px;width:auto}
  .acct-rail-foot{display:none}
}

.wcl-bar-label{
  display:flex;justify-content:space-between;align-items:baseline;
  font-size:0.77rem;color:var(--ink-dim);margin-bottom:5px;
}
.wcl-bar{height:6px;background:var(--surface-2);border-radius:3px;overflow:hidden;margin-bottom:12px}
.wcl-bar-fill{
  height:100%;border-radius:3px;
  background:linear-gradient(90deg,var(--accent),var(--accent-hi));
  transition:width 0.5s var(--ease);
}
.wcl-bar-fill.done{background:linear-gradient(90deg,#2FB57F,var(--green))}
.wcl-reset{font-family:var(--mono);font-size:0.8rem;color:var(--ink);margin-bottom:10px}
.wcl-state{
  font-family:var(--mono);font-size:0.72rem;font-weight:600;
  text-transform:uppercase;letter-spacing:0.08em;
  padding:2px 8px;border-radius:20px;
  background:var(--amber-soft);color:var(--amber);
  border:1px solid color-mix(in srgb, var(--amber) 30%, transparent);
}
.wcl-state.done{background:var(--green-soft);color:var(--green);border-color:color-mix(in srgb, var(--green) 30%, transparent)}
.wcl-state.hunting{background:var(--accent-soft);color:var(--accent-hi);border-color:var(--accent-line)}
.wcl-nums{font-family:var(--mono);font-size:0.72rem;color:var(--ink-muted)}
.wcl-nums b{color:var(--ink);font-weight:600}

.quest-item{
  font-size:0.84rem;color:var(--ink-dim);
  padding:9px 0;border-bottom:1px solid var(--hairline-2);line-height:1.45;
}
.quest-item strong{color:var(--ink);font-weight:550}
.quest-item:last-child{border-bottom:none}
.quest-line{display:flex;justify-content:space-between;gap:12px;align-items:baseline}
.quest-text{color:var(--ink-dim)}
.quest-frac{font-family:var(--mono);font-size:0.72rem;color:var(--ink-muted);white-space:nowrap}
.quest-track{height:6px;background:var(--surface-2);border-radius:2px;margin-top:6px;overflow:hidden}
.quest-fill{height:100%;border-radius:2px;background:var(--accent);transition:width 0.4s var(--ease)}
.quest-fill.done{background:var(--green)}

.ticket-visual{display:flex;gap:6px;margin-top:10px}
.ticket{
  width:18px;height:18px;border-radius:6px;display:inline-block;
  background:var(--surface-2);border:1px solid var(--hairline);
}
.ticket.filled{
  background:linear-gradient(140deg,var(--accent),var(--accent-hi));
  border-color:var(--accent-line);
  box-shadow:0 0 12px color-mix(in srgb, var(--accent) 28%, transparent);
}
.boss-num{font-weight:650;font-size:1.7rem;display:inline;font-variant-numeric:tabular-nums}
.boss-num-den{font-size:0.84rem;color:var(--ink-muted)}

.zoo-row{display:flex;flex-direction:column;gap:5px}
.zoo-row .zoo-stat{font-size:0.82rem;color:var(--ink-dim)}
.zoo-row .zoo-stat strong{font-weight:600;color:var(--ink);margin-left:5px;font-variant-numeric:tabular-nums}
.zoo-row .zoo-stat .earned{color:var(--green);font-weight:650}
.zoo-total{font-family:var(--mono);font-size:0.72rem;color:var(--ink-muted);margin-top:6px}

.admin-cmd input{
  flex:1;background:var(--canvas);color:var(--ink);
  border:1px solid var(--hairline);border-radius:var(--radius-xs);
  padding:8px 10px;font-family:var(--mono);font-size:0.8rem;outline:none;
}
.admin-cmd input:focus{border-color:var(--accent-line)}

/* ── admin container ─────────────────────────────────────────────── */
#admin{
  max-width:1240px;margin:22px auto 0;
  background:linear-gradient(135deg,color-mix(in srgb, var(--accent) 7%, transparent),color-mix(in srgb, var(--pink) 3.5%, transparent));
  border:1px solid var(--accent-line);
  border-radius:var(--radius);
  padding:18px 20px;
  display:flex;flex-direction:column;gap:14px;
}
#admin[hidden]{display:none}
.admin-head{display:flex;align-items:flex-start;justify-content:space-between;gap:10px}
.admin-head .card-label{color:var(--accent-hi);margin-bottom:2px}
.admin-sub{font-family:var(--mono);font-size:0.72rem;color:var(--ink-muted)}
.admin-grid{display:flex;flex-wrap:wrap;gap:16px;align-items:flex-start}
.admin-col{display:flex;flex-direction:column;gap:7px;min-width:150px}
.admin-group-label{
  font-family:var(--mono);font-size:0.72rem;font-weight:600;
  letter-spacing:0.09em;text-transform:uppercase;color:var(--ink-muted);
  margin-bottom:2px;
}
.admin-col-cmd{flex:1;min-width:260px}
.admin-cmd{display:flex;gap:8px;min-width:220px}
.admin-feedback{font-family:var(--mono);font-size:0.75rem;min-height:1em}
.admin-feedback.ok{color:var(--green)}
.admin-feedback.err{color:var(--red)}
.admin-help{font-size:0.75rem;color:var(--ink-muted);margin-top:2px}

/* ── timeline ────────────────────────────────────────────────────── */
.timeline-filters{display:flex;flex-wrap:wrap;gap:5px;margin-bottom:12px}
.timeline-filters .chip{
  display:inline-flex;align-items:center;gap:5px;
  font-family:var(--mono);font-size:0.72rem;font-weight:500;
  padding:3px 9px;border-radius:20px;
  background:transparent;color:var(--ink-muted);
  border:1px solid var(--hairline);cursor:pointer;
  transition:all 0.15s;
}
.timeline-filters .chip:hover{color:var(--ink);border-color:var(--hairline)}
.timeline-filters .chip.is-active{
  background:var(--accent-soft);color:var(--accent-hi);
  border-color:var(--accent-line);
}
.timeline-list{
  list-style:none;max-height:320px;overflow-y:auto;
  scrollbar-width:thin;scrollbar-color:var(--hairline) transparent;
}
.timeline-item{
  display:flex;align-items:baseline;gap:9px;
  padding:7px 2px;border-bottom:1px solid var(--hairline-2);
  font-size:0.82rem;
}
.timeline-item:last-child{border-bottom:none}
.rail-dot{display:inline-block;width:5px;height:5px;border-radius:50%;flex-shrink:0}
.timeline-item.prio-ok .rail-dot{background:var(--green)}
.timeline-item.prio-warn .rail-dot{background:var(--amber)}
.timeline-item.prio-error .rail-dot{background:var(--red)}
.timeline-item.prio-info .rail-dot{background:var(--ink-muted)}
.timeline-clock{font-family:var(--mono);font-size:0.72rem;color:var(--ink-muted);flex-shrink:0}
.timeline-kind{
  display:inline-flex;align-items:center;gap:5px;align-self:center;
  font-family:var(--mono);font-size:0.72rem;font-weight:600;
  text-transform:uppercase;letter-spacing:0.04em;
  padding:1px 6px;border-radius:4px;
  background:var(--surface-2);color:var(--ink-dim);flex-shrink:0;
}
.timeline-text{color:var(--ink-dim);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.timeline-text .prio-ok{color:var(--green)}
.timeline-text .prio-warn{color:var(--amber)}
.timeline-text .prio-error{color:var(--red)}
.timeline-meta{margin-left:auto;flex-shrink:0;position:relative}
.timeline-meta summary{font-size:0.72rem;color:var(--ink-muted);cursor:pointer}
.timeline-meta pre{
  position:absolute;right:0;top:100%;
  background:var(--surface);border:1px solid var(--hairline);
  border-radius:4px;padding:4px 6px;font-size:0.72rem;
  white-space:pre;z-index:10;
}

/* ── captcha panel ───────────────────────────────────────────────── */
#card-captcha{border-color:color-mix(in srgb, var(--amber) 40%, transparent)}
#card-captcha .card-label{color:var(--amber)}
.captcha-grid{display:grid;grid-template-columns:96px minmax(0,1fr);gap:10px 14px;align-items:start}
#captcha-image{
  width:96px;height:96px;object-fit:contain;
  background:var(--surface-h);border:1px solid var(--hairline);
  border-radius:var(--radius-sm);
}
.captcha-facts{display:flex;flex-direction:column;gap:4px}
.captcha-fact{font-size:0.8rem;color:var(--ink-dim);overflow-wrap:anywhere}
.captcha-fact strong{color:var(--ink);font-weight:600}
.captcha-controls{display:flex;gap:8px;margin-top:12px;flex-wrap:wrap}
.captcha-controls input{
  flex:1;min-width:140px;background:var(--canvas);color:var(--ink);
  border:1px solid var(--hairline);border-radius:var(--radius-xs);
  padding:8px 10px;font-family:var(--mono);font-size:0.8rem;outline:none;
}
.captcha-controls input:focus{border-color:var(--accent-line)}
#captcha-status{font-family:var(--mono);font-size:0.73rem;color:var(--amber);margin-top:8px;min-height:1em}
@media(max-width:560px){.captcha-grid{grid-template-columns:1fr}}

/* ═══════════════════════════════════════════════════════════════════════════
   MISC
   ═══════════════════════════════════════════════════════════════════════════ */
.loading{
  font-family:var(--mono);font-size:0.79rem;color:var(--ink-dim);
  padding:60px 0;text-align:center;
  animation:pulse 1.6s ease-in-out infinite;
}
@keyframes pulse{0%,100%{opacity:1}50%{opacity:0.35}}
@media(prefers-reduced-motion:reduce){.loading{animation:none}}
.error-msg{
  font-family:var(--mono);font-size:0.79rem;color:var(--red);
  padding:30px;text-align:center;
}
.empty{display:flex;flex-wrap:wrap;align-items:baseline;gap:2px 8px;padding:12px 2px;color:var(--ink-muted);font-size:0.84rem}
.empty[hidden]{display:none}
.empty .empty-title{color:var(--ink-dim);font-weight:550;margin-bottom:0}

#page-foot{
  max-width:1240px;margin:6px auto 0;padding:16px 4px 30px;
  border-top:1px solid var(--hairline-2, rgba(255,255,255,0.055));
  display:flex;align-items:center;gap:10px;flex-wrap:wrap;
  font-family:var(--mono,monospace);font-size:0.7rem;color:var(--ink-muted,#9A9A9A);
}
#page-foot .foot-brand{color:var(--ink-dim,#B3B9C6)}
#page-foot .foot-item b{color:var(--ink-dim,#B3B9C6);font-weight:500}
#page-foot .foot-sep{width:3px;height:3px;border-radius:50%;background:var(--hairline,#2A2A2A)}
#page-foot a{color:var(--ink-dim,#B3B9C6);text-decoration:none}
#page-foot a:hover{color:var(--ink,#F5F5F5)}
@media(max-width:720px){
  #page-foot{padding-bottom:20px}
}

/* ── config page shared bits ─────────────────────────────────────── */
.always-on{
  font-family:var(--mono);font-size:0.72rem;font-weight:600;
  text-transform:uppercase;letter-spacing:0.06em;
  color:var(--amber);border:1px solid color-mix(in srgb, var(--amber) 30%, transparent);
  border-radius:20px;padding:1px 7px;
}
.info-icon{
  display:inline-flex;align-items:center;justify-content:center;flex:0 0 auto;
  width:14px;height:14px;border-radius:50%;
  font-family:var(--mono);font-size:0.72rem;font-weight:700;
  color:var(--ink-muted);border:1px solid var(--hairline);cursor:help;
  position:relative;
}
.info-icon::after{
  content:attr(data-tip);display:none;position:absolute;
  left:0;top:calc(100% + 5px);z-index:30;
  width:270px;max-width:70vw;
  background:var(--surface-2);color:var(--ink-dim);
  border:1px solid var(--hairline);border-radius:var(--radius-xs);
  padding:8px 10px;font-family:var(--sans);font-size:0.77rem;font-weight:400;
  line-height:1.45;white-space:normal;
  box-shadow:var(--shadow);pointer-events:none;
}
.info-icon:hover::after,.info-icon:focus::after{display:block}

/* ═══════════════════════════════════════════════════════════════════════════
   CONFIG PAGE
   ═══════════════════════════════════════════════════════════════════════════ */

.settings-link-line{display:block;margin:0 0 14px;font-size:0.86rem;color:var(--ink-dim)}
.settings-link-line a{color:var(--accent-hi);text-decoration:none}
.settings-link-line a:hover{text-decoration:underline}
@media(max-width:640px){.card-head{flex-wrap:wrap}.card-actions{flex-wrap:wrap}}

/* ═══════════════════════════════════════════════════════════════════════════
   THEMES  (picker in Settings > Themes; default is T3 Stock Blue above)
   html[data-theme] is set from localStorage by the head snippet.
   ═══════════════════════════════════════════════════════════════════════════ */
html[data-theme="current"]{
  --canvas:#0A0B0F;--surface:#101218;--surface-h:#161922;--surface-2:#1C2029;
  --hairline:#232733;--hairline-2:rgba(255,255,255,0.055);
  --accent:#7C86FF;--accent-hi:#9AA2FF;
  --accent-soft:color-mix(in srgb, var(--accent) 14%, transparent);
  --accent-line:color-mix(in srgb, var(--accent) 35%, transparent);
  --green:#46D39A;--green-soft:color-mix(in srgb, var(--green) 12%, transparent);
  --amber:#F5B14C;--amber-soft:color-mix(in srgb, var(--amber) 12%, transparent);
  --red:#FF6B6B;--red-soft:color-mix(in srgb, var(--red) 12%, transparent);
  --pink:#FF7AB6;--pink-soft:color-mix(in srgb, var(--pink) 12%, transparent);
  --cyan:#5AD1E6;--violet:#B49CFF;
  --ink:#E9E7EF;--ink-dim:#B3B9C6;--ink-muted:#8A91A0;
  --glow:rgba(124,134,255,0.07);--btn-ink:#0B0C12;
  --brand-grad:linear-gradient(140deg,#8F97FF,#6B4EFF 55%,#FF7AB6);
}
html[data-theme="t3plum"]{
  --canvas:#1F1A24;--surface:#29232D;--surface-h:#2C2631;--surface-2:#372F40;
  --hairline:#4A3D57;--hairline-2:rgba(255,255,255,0.09);
  --accent:#DB2777;--accent-hi:#F472B6;
  --accent-soft:color-mix(in srgb, var(--accent) 24%, transparent);
  --accent-line:color-mix(in srgb, var(--accent) 55%, transparent);
  --green:#4ADE80;--green-soft:color-mix(in srgb, var(--green) 18%, transparent);
  --amber:#FBBF24;--amber-soft:color-mix(in srgb, var(--amber) 16%, transparent);
  --red:#FF6B81;--red-soft:color-mix(in srgb, var(--red) 18%, transparent);
  --pink:#FF8FAB;--pink-soft:color-mix(in srgb, var(--pink) 16%, transparent);
  --cyan:#67E8F9;--violet:#C4B5FD;
  --ink:#F9F8FB;--ink-dim:#DFCBD8;--ink-muted:#BCA9C4;
  --glow:rgba(219,39,119,0.18);--btn-ink:#FFFFFF;
  --brand-grad:linear-gradient(140deg,#F472B6,#DB2777 55%,#A3004C);
}
html[data-theme="electric"]{
  --canvas:#070812;--surface:#10122B;--surface-h:#171A3D;--surface-2:#202354;
  --hairline:#33376E;--hairline-2:rgba(147,155,255,0.18);
  --accent:#7178FF;--accent-hi:#9BA0FF;
  --accent-soft:color-mix(in srgb, var(--accent) 24%, transparent);
  --accent-line:color-mix(in srgb, var(--accent) 55%, transparent);
  --green:#2EE89A;--green-soft:color-mix(in srgb, var(--green) 18%, transparent);
  --amber:#FFB224;--amber-soft:color-mix(in srgb, var(--amber) 16%, transparent);
  --red:#FF5C6C;--red-soft:color-mix(in srgb, var(--red) 18%, transparent);
  --pink:#FF6BC1;--pink-soft:color-mix(in srgb, var(--pink) 16%, transparent);
  --cyan:#22D3EE;--violet:#A78BFA;
  --ink:#F2F3FF;--ink-dim:#C3C7F2;--ink-muted:#A0A5D9;
  --glow:rgba(113,120,255,0.22);--btn-ink:#0B0C20;
  --brand-grad:linear-gradient(140deg,#8F97FF,#6B4EFF 55%,#FF7AB6);
}
html[data-theme="ocean"]{
  --canvas:#05131B;--surface:#0A1F2C;--surface-h:#102B3C;--surface-2:#16384D;
  --hairline:#23506B;--hairline-2:rgba(125,211,252,0.16);
  --accent:#38BDF8;--accent-hi:#7DD3FC;
  --accent-soft:color-mix(in srgb, var(--accent) 22%, transparent);
  --accent-line:color-mix(in srgb, var(--accent) 50%, transparent);
  --green:#2DD4BF;--green-soft:color-mix(in srgb, var(--green) 18%, transparent);
  --amber:#FBBF24;--amber-soft:color-mix(in srgb, var(--amber) 16%, transparent);
  --red:#FB7185;--red-soft:color-mix(in srgb, var(--red) 18%, transparent);
  --pink:#F472B6;--pink-soft:color-mix(in srgb, var(--pink) 16%, transparent);
  --cyan:#22D3EE;--violet:#818CF8;
  --ink:#ECF9FF;--ink-dim:#BCDFF0;--ink-muted:#93BDD3;
  --glow:rgba(56,189,248,0.20);--btn-ink:#03222E;
  --brand-grad:linear-gradient(140deg,#7DD3FC,#0EA5E9 55%,#2DD4BF);
}
html[data-theme="ember"]{
  --canvas:#170E0A;--surface:#211310;--surface-h:#2C1A14;--surface-2:#3B2319;
  --hairline:#5F3624;--hairline-2:rgba(251,146,60,0.16);
  --accent:#F97316;--accent-hi:#FB923C;
  --accent-soft:color-mix(in srgb, var(--accent) 24%, transparent);
  --accent-line:color-mix(in srgb, var(--accent) 55%, transparent);
  --green:#4ADE80;--green-soft:color-mix(in srgb, var(--green) 18%, transparent);
  --amber:#FBBF24;--amber-soft:color-mix(in srgb, var(--amber) 16%, transparent);
  --red:#FF6B5E;--red-soft:color-mix(in srgb, var(--red) 18%, transparent);
  --pink:#EC4899;--pink-soft:color-mix(in srgb, var(--pink) 18%, transparent);
  --cyan:#22D3EE;--violet:#C084FC;
  --ink:#FFF4EA;--ink-dim:#EAD0BC;--ink-muted:#C79F86;
  --glow:rgba(249,115,22,0.20);--btn-ink:#2A1002;
  --brand-grad:linear-gradient(140deg,#FB923C,#F97316 55%,#EC4899);
}
</style>
</head>
<body>

<!-- ═══════════════════ HEADER (glass) ═══════════════════ -->
<header id="header" class="glass">
  <a class="brand" href="/" aria-label="Overview">
    <span class="brand-mark" id="pulse-heart" aria-hidden="true"><img src="/brand.png" alt=""></span>
    <span class="brand-name">NoctOwo</span>
  </a>
  <nav id="nav">__NAV__</nav>
</header>

<div class="ov-shell" id="ov-shell">
  <aside class="acct-rail" id="acct-rail" aria-label="Accounts">
    <div class="acct-rail-head"><i data-lucide="users"></i>Accounts</div>
    <div id="acct-list"><div class="acct-sub" style="padding:4px 6px">reading accounts…</div></div>
    <div class="acct-rail-foot">Cash values are live balances. Cycle share counts cycles since each process started.</div>
  </aside>
  <div class="ov-main" id="ov-main">
    <div class="page-head" style="margin-bottom:12px">
      <div>
        <h1 class="page-title">Overview</h1>
        <p class="page-sub" id="ov-title-sub">Live state for the selected account.</p>
      </div>
    </div>

<!-- ═══════════════════ KPI STRIP (glass) ═══════════════════ -->
<section id="kpi">
  <div class="kpi-item" id="kpi-cash">
    <div class="kpi-label"><i data-lucide="banknote"></i>cash</div>
    <div class="kpi-value live" id="kpi-cash-val">—</div>
    <div class="kpi-sub" id="kpi-cash-sub">cowoncy on hand</div>
  </div>
  <div class="kpi-item" id="kpi-cycles">
    <div class="kpi-label"><i data-lucide="repeat"></i>cycles</div>
    <div class="kpi-value" id="kpi-cycles-val">0</div>
    <div class="kpi-sub" id="kpi-cycles-sub">automation loops run</div>
  </div>
  <div class="kpi-item" id="kpi-uptime">
    <div class="kpi-label"><i data-lucide="timer"></i>uptime</div>
    <div class="kpi-value" id="kpi-uptime-val">—</div>
    <div class="kpi-sub" id="kpi-uptime-sub">&nbsp;</div>
  </div>
  <div class="kpi-item" id="kpi-onair">
    <div class="kpi-label"><i data-lucide="clock"></i>last update</div>
    <div class="kpi-value" id="kpi-onair-val">—</div>
    <div class="kpi-sub" id="kpi-onair-sub">snapshot age</div>
  </div>
</section>

<!-- All accounts combined view -->
<div class="app" id="view-all" hidden>
  <article class="card col-12" id="card-all-share">
    <div class="card-head"><div><div class="card-label"><i data-lucide="chart-pie"></i>share of the fleet</div><div class="card-sub">Each slice is one account, in the rail avatar colour.</div></div></div>
    <div class="card-label" style="margin-top:4px">cash share</div>
    <div class="share-bar" id="all-cash-bar"></div>
    <div class="share-legend" id="all-cash-legend"></div>
    <div class="card-label" style="margin-top:14px">cycle share</div>
    <div class="share-bar" id="all-cycle-bar"></div>
    <div class="share-legend" id="all-cycle-legend"></div>
  </article>
  <article class="card col-12" id="card-all-leaders">
    <div class="card-head"><div><div class="card-label"><i data-lucide="trophy"></i>leaders</div><div class="card-sub">The top account for each measure, right now.</div></div></div>
    <div class="leader-row" id="all-leaders"></div>
  </article>
  <article class="card col-12" id="card-all-table">
    <div class="card-head"><div><div class="card-label"><i data-lucide="users"></i>accounts</div><div class="card-sub">Open an account from the rail to see its full page. Gem slots show required gems, then star.</div></div></div>
    <table class="table"><thead><tr><th>Account</th><th>State</th><th class="num">Cash</th><th class="num">Cycles</th><th class="num">Cash / h</th><th class="num">Stock boxes</th><th class="num">Stock crates</th><th class="num">Quests</th><th>Gems</th><th class="num">Est. hunts</th></tr></thead><tbody id="all-rows"></tbody></table>
  </article>
  <article class="card col-7" id="card-all-inv">
    <div class="card-head"><div><div class="card-label"><i data-lucide="package"></i>combined inventory</div><div class="card-sub">Quantities summed across online accounts.</div></div></div>
    <div id="all-inv-list"><div class="card-null">no items cached</div></div>
  </article>
  <article class="card col-5" id="card-all-attn">
    <div class="card-head"><div><div class="card-label"><i data-lucide="circle-alert"></i>needs attention</div><div class="card-sub">Offline, paused, captcha and missing gems.</div></div></div>
    <div class="attn-list" id="all-attn"><div class="card-null" style="padding:0">nothing needs attention</div></div>
  </article>
</div>

<div class="app" id="app">

  <!-- Captcha (hidden until a captcha is detected) -->
  <article class="card col-12" id="card-captcha" hidden>
    <div class="card-head">
      <div class="card-label"><i data-lucide="shield-alert"></i>captcha detected — bot paused</div>
    </div>
    <div class="captcha-grid">
      <img id="captcha-image" alt="captcha" hidden>
      <div class="captcha-facts">
        <span class="captcha-fact" id="captcha-noimg">no image available</span>
        <span class="captcha-fact">kind <strong id="captcha-kind">—</strong></span>
        <span class="captcha-fact">letters <strong id="captcha-count">—</strong></span>
        <span class="captcha-fact">answers tried <strong id="captcha-tried">0</strong></span>
        <span class="captcha-fact">detected <strong id="captcha-time">—</strong></span>
      </div>
    </div>
    <div class="captcha-controls">
      <input id="captcha-answer" type="text" placeholder="enter answer…" autocomplete="off" spellcheck="false">
      <button class="btn btn-primary btn-sm" id="btn-captcha-send"><i data-lucide="send"></i>Send answer</button>
      <button class="btn btn-sm" id="btn-captcha-resume"><i data-lucide="play"></i>Resume</button>
    </div>
    <div id="captcha-status"></div>
  </article>

  <!-- Cash balance + session sparkline -->
  <article class="card col-8" id="card-cash-detail" style="align-self:stretch">
    <div class="card-head">
      <div class="card-label"><i data-lucide="banknote"></i>cash balance</div>
      <div class="card-actions">
        <span class="as-of" id="cash-span">session history</span>
      </div>
    </div>
    <div class="cash-detail-header">
      <span class="big-num" id="cash-big">—</span>
      <span class="unit">cowoncy</span>
      <span class="badge" id="cash-delta" hidden></span>
    </div>
    <div id="spark-cash"></div>
    <div class="cash-foot">
      <span id="cash-min">—</span>
      <span id="cash-max">—</span>
    </div>
  </article>

  <!-- Engine -->
  <article class="card col-4" id="card-engine" style="align-self:stretch">
    <div class="card-head">
      <div class="card-label"><i data-lucide="cpu"></i>engine</div>
      <div class="card-actions"><span class="status-pill waiting" id="hunt-pill">waiting</span></div>
    </div>
    <div class="kv-list">
      <div class="kv"><span>autohunt</span><strong id="hunt-next">idle</strong></div>
      <div class="kv"><span>loop</span><strong id="engine-loop">running</strong></div>
      <div class="kv"><span>cycle</span><strong id="engine-cycle">0</strong></div>
      <div class="kv"><span>boss tickets</span><strong id="engine-tickets">0</strong></div>
    </div>
  </article>

  <!-- Inventory -->
  <article class="card col-4" id="card-inventory" style="align-self:stretch">
    <div class="card-head">
      <div class="card-label"><i data-lucide="package"></i>inventory</div>
      <div class="card-actions">

      </div>
    </div>
    <div id="inv-list" class="inv-scroll"><div class="card-null">no items cached</div></div>
  </article>

  <!-- Active Gems -->
  <article class="card col-4" id="card-gems" style="align-self:stretch">
    <div class="card-head">
      <div class="card-label"><i data-lucide="gem"></i>active gems <span class="gem-req" id="gem-count">required gems</span></div>
    </div>
    <div class="gem-strip" id="gem-row"><span class="card-null">none detected</span></div>
    <div class="gem-foot" id="gem-foot"></div>
    <div id="gem-estimate" hidden></div>
  </article>





  <!-- Quests -->


  <!-- WCL Checklist -->


  <!-- Timeline (typed events) -->
  <div class="col-4" style="display:flex;flex-direction:column;gap:18px;align-self:stretch">
  <article class="card" id="card-quests">
    <div class="card-head">
      <div class="card-label"><i data-lucide="scroll-text"></i>quests</div>
      <div class="card-actions"><span class="as-of" id="quest-count">0</span></div>
    </div>
    <div id="quest-list"><div class="card-null">no quests loaded</div></div>
  </article>
  </div>

  <article class="card col-8" id="card-timeline">
    <div class="card-head">
      <div class="card-label"><i data-lucide="activity"></i>activity</div>
      <div class="card-actions"><a class="btn btn-ghost btn-sm" href="/p/logs"><i data-lucide="file-text"></i>full log</a></div>
    </div>
    <div class="timeline-filters" id="timeline-filters"></div>
    <ol class="timeline-list" id="timeline-list">
      <li class="card-null" style="list-style:none">no activity yet</li>
    </ol>
  </article>

  <article class="card col-4" id="card-wcl">
    <div class="card-head">
      <div class="card-label"><i data-lucide="clipboard-check"></i>checklist</div>
      <div class="card-actions"><span class="wcl-state" id="wcl-state">idle</span></div>
    </div>
    <div class="wcl-reset" id="wcl-reset">resets in —</div>
    <div class="wcl-bar-label">lootboxes found <span class="wcl-nums" id="wcl-loot-nums">—</span></div>
    <div class="wcl-bar"><div class="wcl-bar-fill" id="wcl-loot-fill" style="width:0%"></div></div>
    <div class="wcl-bar-label">crates found <span class="wcl-nums" id="wcl-crate-nums">—</span></div>
    <div class="wcl-bar"><div class="wcl-bar-fill" id="wcl-crate-fill" style="width:0%"></div></div>
    <div id="wcl-items"></div>
  </article>

  <!-- Zoo -->
  <article class="card col-6" id="card-zoo">
    <div class="card-head">
      <div class="card-label"><i data-lucide="paw-print"></i>zoo</div>
      <div class="card-actions"><span class="as-of">last sale</span></div>
    </div>
    <div class="zoo-row">
      <span class="zoo-stat">cycle <strong id="zoo-cycle">never</strong></span>
      <span class="zoo-stat">earned <strong><span class="earned" id="zoo-earned">0</span></strong> cowoncy</span>
    </div>
    <div class="zoo-total">session total: <span id="zoo-total">0</span></div>
  </article>

  <!-- Boss tickets -->
  <article class="card col-6" id="card-boss">
    <div class="card-head">
      <div class="card-label"><i data-lucide="swords"></i>boss tickets</div>
    </div>
    <div>
      <span class="boss-num" id="boss-num">0</span>
      <span class="boss-num-den">/ __BOSS_TICKETS__</span>
    </div>
    <div class="ticket-visual" id="boss-visual"></div>
  </article>

  <!-- Autohunt (this account) -->
  <article class="card col-6" id="card-autohunt-ov">
    <div class="card-head">
      <div class="card-label"><i data-lucide="crosshair"></i>autohunt · this account</div>
      <div class="card-actions"><span class="status-pill waiting" id="ov-ah-state">waiting</span></div>
    </div>
    <div class="kv-list">
      <div class="kv"><span>running</span><strong id="ov-ah-running">—</strong></div>
      <div class="kv"><span>remaining</span><strong id="ov-ah-remaining">idle</strong></div>
      <div class="kv"><span>returns</span><strong id="ov-ah-return">idle</strong></div>
      <div class="kv"><span>captcha kind</span><strong id="ov-ah-captcha">—</strong></div>
      <div class="kv"><span>cycle</span><strong id="ov-ah-cycle">0</strong></div>
    </div>
  </article>

  <!-- Giveaway (this account) -->
  <article class="card col-6" id="card-giveaway-ov">
    <div class="card-head">
      <div class="card-label"><i data-lucide="gift"></i>giveaways · this account</div>
      <div class="card-actions"><span class="status-pill waiting" id="ov-gw-state">—</span></div>
    </div>
    <div class="kv-list">
      <div class="kv"><span>enabled</span><strong id="ov-gw-enabled">—</strong></div>
      <div class="kv"><span>watched channels</span><strong id="ov-gw-channels">—</strong></div>
      <div class="kv"><span>joined</span><strong id="ov-gw-joined">—</strong></div>
      <div class="kv"><span>last joined</span><strong id="ov-gw-last">—</strong></div>
    </div>
  </article>
</div>

  </div>
</div>

<!-- ═══════════════════ ADMIN (secret combo, IP-gated) ═══════════════════ -->
<section id="admin" hidden>
  <div class="admin-head">
    <div>
      <div class="card-label">operator console</div>
      <div class="admin-sub">session <span id="admin-session">locked</span> · source ip allowlisted</div>
    </div>
    <button class="btn btn-danger btn-sm" id="btn-admin-lock"><i data-lucide="lock"></i>lock</button>
  </div>
  <div class="admin-grid">
    <div class="admin-col">
      <div class="admin-group-label">session</div>
      <button class="btn" data-armed="restart" title="sends the text w restart to the channel; it does not relaunch the bot"><i data-lucide="refresh-ccw"></i><span class="btn-label">send w restart</span></button>
      <button class="btn btn-danger" data-armed="stop"><i data-lucide="octagon-x"></i><span class="btn-label">stop bot</span></button>
      <button class="btn" id="btn-pause"><span class="icon-slot" id="pause-icon"><i data-lucide="pause"></i></span><span class="btn-label" id="pause-label">pause loop</span></button>
    </div>
    <div class="admin-col">
      <div class="admin-group-label">data</div>
      <button class="btn btn-sm" data-action="cash"><i data-lucide="banknote"></i>check cash</button>
      <button class="btn btn-sm" data-action="inventory"><i data-lucide="package"></i>refresh inventory</button>
      <button class="btn btn-sm" data-action="wcl"><i data-lucide="clipboard-check"></i>refresh wcl</button>
      <button class="btn btn-sm" data-action="zoo"><i data-lucide="paw-print"></i>sell zoo</button>
      <button class="btn btn-sm" data-action="lootboxes"><i data-lucide="package-open"></i>open lootboxes</button>
    </div>
    <div class="admin-col admin-col-cmd">
      <div class="admin-group-label">command</div>
      <div class="admin-cmd">
        <input id="admin-cmd-input" type="text" placeholder="custom command… e.g. w pray" autocomplete="off" spellcheck="false">
        <button class="btn" id="btn-admin-cmd"><i data-lucide="send"></i>send</button>
      </div>
      <div class="admin-help">restart sends the text <code>w restart</code> to the channel. It does not relaunch the process. stop ends the process.</div>
    </div>
  </div>
  <div class="admin-feedback" id="admin-feedback"></div>
</section>

__FOOTER__

<script>
(function(){
'use strict';

/* First run: send the client to the setup walkthrough while a required
   value is unset. The skip button on that page clears this redirect. */
(function(){
  fetch('/api/welcome', {cache: 'no-store'}).then(function(res){
    return res.ok ? res.json() : null;
  }).then(function(data){
    if(data && (data.first_run || data.configured === false)) location.replace('/welcome');
  }).catch(function(){});
})();

/* ═══════════════════════════════════════════════════════════════════════════
   §1  UTILITIES
   ═══════════════════════════════════════════════════════════════════════════ */
const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];
const esc = s => { const d = document.createElement('div');
                   d.textContent = String(s ?? '');
                   // textContent to innerHTML does not touch quotes, so a
                   // value placed inside an attribute could break out.
                   return d.innerHTML.replace(/"/g, '&quot;').replace(/'/g, '&#39;'); };
const imgSrc = url => (typeof url === 'string' && url) ? url : '';
function refreshIcons(){ if(window.lucide && window.lucide.createIcons) window.lucide.createIcons(); }
const ic = n => '<i data-lucide="'+n+'"></i>';
const fmt = {
  num:   n => (n == null || n === '') ? '\u2014' : Number(n).toLocaleString('en-US'),
  time:  t => t ? new Date(t * 1000).toLocaleTimeString() : 'never',
  uptime: s => { if (!s) return '\u2014';
    const secs = Math.max(0, Math.floor(Date.now()/1000 - s));
    const h = Math.floor(secs/3600), m = Math.floor((secs%3600)/60);
    return h ? h+'h '+m+'m' : m+'m '+secs%60+'s'; },
  wcl:   s => { if (s == null) return '\u2014';
    const h = Math.floor(s/3600), m = Math.floor((s%3600)/60), sec = s%60;
    return h ? h+'h '+m+'m' : m+'m '+sec+'s'; },
  rel:   t => { if (!t) return '';
    const s = Math.floor(Date.now()/1000 - t);
    return s < 60 ? s+'s ago' : s < 3600 ? Math.floor(s/60)+'m ago' : Math.floor(s/3600)+'h ago'; },
  clock: t => {
    const d = new Date(t*1000);
    const pad = n => String(n).padStart(2,'0');
    return pad(d.getHours())+':'+pad(d.getMinutes())+':'+pad(d.getSeconds()); },
};

/* ═══════════════════════════════════════════════════════════════════════════
   §2  SVG SPARKLINE
   ═══════════════════════════════════════════════════════════════════════════ */
function spark(el, data, opts){
  if(!el) return;
  if(!Array.isArray(data) || data.length === 0){ el.innerHTML = ''; return; }
  if(data.length === 1) data = [data[0], data[0]];
  const { stroke='var(--accent)', fill=true, showDot=true,
          curved=true, height=36, maxPoints=200 } = opts || {};
  const stride = Math.max(1, Math.floor(data.length / maxPoints));
  const pts = data.filter((_,i) => i % stride === 0);
  const w = el.clientWidth || 300;
  const vs = pts.map(p => p.balance);
  const min = Math.min(...vs), max = Math.max(...vs);
  const range = max - min || 1;
  const padV = 2;
  const xstep = w / Math.max(pts.length - 1, 1);
  const xy = pts.map((p,i) => [
    i * xstep,
    height - padV - ((p.balance - min) / range) * (height - 2*padV)
  ]);
  let d;
  if(curved && xy.length >= 3){
    d = xy.map((pt,i,arr) => {
      if(i === 0) return `M ${pt[0].toFixed(1)},${pt[1].toFixed(1)}`;
      const [x0,y0] = arr[i-1], [x1,y1] = pt;
      const cx = (x0 + x1) / 2;
      return `C ${cx.toFixed(1)},${y0.toFixed(1)} ${cx.toFixed(1)},${y1.toFixed(1)} ${x1.toFixed(1)},${y1.toFixed(1)}`;
    }).join(' ');
  } else {
    d = xy.map((pt,i) => `${i===0?'M':'L'} ${pt[0].toFixed(1)},${pt[1].toFixed(1)}`).join(' ');
  }
  const gradId = 'sg-'+(Math.random()*1e9|0).toString(36);
  const fillPath = fill ? d+' L '+xy[xy.length-1][0].toFixed(1)+','+height+' L 0,'+height+' Z' : '';
  const dot = showDot && xy.length > 0
    ? `<circle cx="${xy[xy.length-1][0].toFixed(1)}" cy="${xy[xy.length-1][1].toFixed(1)}" r="2" fill="${stroke}"/>`
    : '';
  el.innerHTML = `<svg viewBox="0 0 ${w} ${height}" preserveAspectRatio="none" width="100%" height="${height}">
    ${fill ? `<defs><linearGradient id="${gradId}" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="${stroke}" stop-opacity="0.25"/>
      <stop offset="100%" stop-color="${stroke}" stop-opacity="0.02"/>
    </linearGradient></defs>
    <path d="${fillPath}" fill="url(#${gradId})"/>` : ''}
    <path d="${d}" fill="none" stroke="${stroke}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/>
    ${dot}
  </svg>`;
}

/* ═══════════════════════════════════════════════════════════════════════════
   §3  RENDERERS
   ═══════════════════════════════════════════════════════════════════════════ */
let lastSnapshot = null;
const BOSS_TICKETS = __BOSS_TICKETS__;
function storeGet(key){ try{ return window.localStorage.getItem(key); }catch(e){ return null; } }
function storeSet(key, value){ try{ window.localStorage.setItem(key, value); }catch(e){} }
let invExpanded = storeGet('ov-inv-open') === '1';
let gemExpanded = storeGet('ov-gem-open') === '1';
let viewingSelf = true;
function invCellHtml(name, entry){
  const image = entry.img
    ? '<img src="'+esc(imgSrc(entry.img))+'" alt="'+esc(name)+'" title="'+esc(name)+'" loading="lazy" width="64" height="64" onerror="this.style.display=\'none\'">'
    : '<span class="inv-glyph" aria-hidden="true"><svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.3"><path d="M12 3 20 7.5v9L12 21 4 16.5v-9L12 3Z"/><path d="M4 7.5 12 12l8-4.5M12 12v9"/></svg></span>';
  return '<div class="inv-cell" title="'+esc(name)+'">'
    + '<span class="inv-media">' + image + '</span>'
    + '<span class="qty-badge">'+fmt.num(entry.quantity)+'</span>'
    + '<span class="inv-name">'+esc(name)+'</span>'
    + '</div>';
}

function renderAll(d){
  lastSnapshot = d;

  // KPI strip
  $('#kpi-cash-val').textContent = fmt.num(d.cash_balance);
  $('#kpi-cycles-val').textContent = fmt.num(d.cycle);
  const cashSub = document.getElementById('kpi-cash-sub');
  if(cashSub) cashSub.textContent = 'cowoncy on hand';
  const cyclesSub = document.getElementById('kpi-cycles-sub');
  if(cyclesSub) cyclesSub.textContent = 'automation loops run';
  const titleSub = document.getElementById('ov-title-sub');
  if(titleSub){
    const who = d.discord_name || d.account_name || 'this account';
    titleSub.textContent = who + (d.account_name ? ' (' + d.account_name + ')' : '') + ' · live state.';
  }
  $('#kpi-uptime-val').textContent = fmt.uptime(d.started_at);
  $('#kpi-uptime-sub').textContent = d.started_at ? 'since ' + new Date(d.started_at*1000).toLocaleDateString() : '';
  const staleness = d._timestamp ? fmt.rel(d._timestamp) : '';
  $('#kpi-onair-val').textContent = staleness || '\u2014';
  $('#kpi-onair-sub').textContent = staleness ? 'last update' : '';
  const footCycle = document.getElementById('foot-cycle');
  if(footCycle){
    footCycle.textContent = fmt.num(d.cycle);
    const footUp = document.getElementById('foot-uptime');
    const footAge = document.getElementById('foot-age');
    if(footUp) footUp.textContent = d.started_at ? fmt.uptime(d.started_at) : '\u2014';
    if(footAge) footAge.textContent = staleness ? staleness.replace(' ago','') : '\u2014';
  }

  // Cash detail
  const big = $('#cash-big');
  big.textContent = fmt.num(d.cash_balance);
  big.className = 'big-num' + (d.cash_balance == null ? ' null' : '');
  const hist = Array.isArray(d.cash_history) ? d.cash_history : [];
  if(hist.length) spark($('#spark-cash'), hist, {height:56});
  else $('#spark-cash').innerHTML = '<div class="card-null">no cash checks yet</div>';
  if(hist.length >= 1){
    const vals = hist.map(p => Number(p && p.balance) || 0);
    $('#cash-min').textContent = 'low ' + fmt.num(Math.min.apply(null, vals));
    $('#cash-max').textContent = 'high ' + fmt.num(Math.max.apply(null, vals));
    if(hist.length >= 2){
      const delta = vals[vals.length - 1] - vals[0];
      const chip = $('#cash-delta');
      chip.hidden = false;
      chip.textContent = (delta > 0 ? '+' : '') + fmt.num(delta);
      chip.className = 'badge ' + (delta > 0 ? 'ok' : (delta < 0 ? 'err' : ''));
    }
  }

  // Engine
  $('#engine-loop').textContent = d.loop_paused ? 'paused' : 'running';
  $('#engine-cycle').textContent = fmt.num(d.cycle);
  $('#engine-tickets').textContent = fmt.num(d.boss_tickets || 0);

  // Inventory
  const invBoxesEl = $('#inv-boxes');
  if(invBoxesEl) invBoxesEl.textContent = fmt.num(d.lootboxes);
  const invCratesEl = $('#inv-crates');
  if(invCratesEl) invCratesEl.textContent = fmt.num(d.crates);
  const invList = $('#inv-list');
  const inv = (d.inventory_summary && typeof d.inventory_summary === 'object') ? d.inventory_summary : {};
  const invKeys = Object.keys(inv);
  const invToggle = $('#inv-toggle');
  if(invKeys.length){
    const allItems = invKeys
      .map(k => [k, inv[k] || {}])
      .filter(e => e[0] !== 'box' && e[0] !== 'crate');
    const items = allItems;
    invList.innerHTML = '<div class="inv-grid">' + items.map(e => invCellHtml(e[0], e[1])).join('') + '</div>';
    if(invToggle){
      invToggle.hidden = allItems.length <= 6;
      invToggle.setAttribute('aria-expanded', invExpanded ? 'true' : 'false');
      $('#inv-toggle-label').textContent = invExpanded
        ? 'show less'
        : 'show all ' + fmt.num(allItems.length) + ' items';
    }
  } else {
    invList.innerHTML = '<div class="card-null">no items cached</div>';
    if(invToggle) invToggle.hidden = true;
  }

  // Quests
  const qc = d.quests_count || 0;
  $('#quest-count').textContent = '('+qc+')';
  const ql = $('#quest-list');
  if(Array.isArray(d.quest_rows) && d.quest_rows.length){
    ql.innerHTML = d.quest_rows.map(row => {
      const text = String(row.text || '');
      const prog = Number(row.progress) || 0;
      const targ = Number(row.target) || 0;
      const pct = targ > 0 ? Math.min(100, Math.round(prog / targ * 100)) : (row.done ? 100 : 0);
      const isDone = !!row.done || (targ > 0 && prog >= targ);
      const frac = targ > 0 ? (prog+' / '+targ) : (row.done ? 'done' : 'open');
      let extra = '';
      if(Array.isArray(row.rewards) && row.rewards.length){
        extra += ' <span class="acct-sub">'+esc(row.rewards.map(r => '+'+fmt.num(r.amount)+' '+(r.icon || '')).join(' '))+'</span>';
      }
      if(row.completed) extra += ' <span class="acct-sub">completed</span>';
      return '<div class="quest-item">'
        + '<div class="quest-line"><span class="quest-text">'+esc(text)+extra+'</span>'
        + '<span class="quest-frac">'+esc(frac)+'</span></div>'
        + '<div class="quest-track"><div class="quest-fill'+(isDone ? ' done' : '')+'" style="width:'+pct+'%"></div></div>'
        + '</div>';
    }).join('');
  } else if(d.quests && d.quests.length){
    ql.innerHTML = d.quests.map(q => {
      const text = String(q);
      const m = text.match(/\[(\d+)\s*\/\s*(\d+)\]/);
      if(!m) return '<div class="quest-item"><span class="quest-text">'+esc(text)+'</span></div>';
      const done = Number(m[1]) || 0;
      const total = Number(m[2]) || 1;
      const pct = Math.min(100, Math.round(done / total * 100));
      const label = text.replace(m[0], '').trim();
      return '<div class="quest-item">'
        + '<div class="quest-line"><span class="quest-text">'+esc(label)+'</span>'
        + '<span class="quest-frac">'+done+' / '+total+'</span></div>'
        + '<div class="quest-track"><div class="quest-fill'+(pct>=100?' done':'')+'" style="width:'+pct+'%"></div></div>'
        + '</div>';
    }).join('');
  } else {
    ql.innerHTML = '<div class="card-null">no quests loaded</div>';
  }

  // Gems
  const gr = $('#gem-row');
  const gemInv = (d.inventory_summary && typeof d.inventory_summary === 'object') ? d.inventory_summary : {};
  const GEM_RARITY_ORDER = ['f','l','e','m','r','u','c'];
  const gemNumOf = g => {
    if(g && typeof g === 'object' && g.num != null) return String(g.num).replace(/^gem/i, '');
    return String(g == null ? '' : g).replace(/^gem/i, '');
  };
  const gemArtFor = g => {
    const target = 'gem' + gemNumOf(g);
    for(const r of GEM_RARITY_ORDER){
      const e = gemInv[r + target];
      if(e && e.img) return {img: e.img, name: r + target};
    }
    let named = null;
    for(const k of Object.keys(gemInv)){
      const nk = String(k).toLowerCase().replace(/[^a-z0-9]/g, '');
      if(nk === target || nk.endsWith(target)){
        const e = gemInv[k] || {};
        if(e.img) return {img: e.img, name: k};
        if(!named) named = {img: null, name: k};
      }
    }
    return named;
  };
  const activeNums = new Set((Array.isArray(d.active_gems) ? d.active_gems : [])
    .map(g => gemNumOf(g))
    .filter(n => /^\d$/.test(n)));
  const requiredRaw = Array.isArray(d.required_gems) ? d.required_gems : [1, 3, 4];
  const required = [];
  requiredRaw.forEach(n => {
    const num = Number(n);
    if(Number.isInteger(num) && num >= 1 && num <= 9 && required.indexOf(num) < 0) required.push(num);
  });
  if(!required.length) required.push(1, 3, 4);
  required.sort((a, b) => a - b);
  const activeRequired = required.filter(n => activeNums.has(String(n)));
  const stockQtyFor = num => {
    let total = 0;
    GEM_RARITY_ORDER.forEach(r => {
      const e = gemInv[r + 'gem' + num];
      if(e) total += Number(e.quantity) || 0;
    });
    return total;
  };
  const tileFor = (label, art, qty, on) => {
    const image = art && art.img
      ? '<img src="'+esc(imgSrc(art.img))+'" alt="'+esc(label)+'" loading="lazy" width="64" height="64" onerror="this.style.display=\'none\'">'
      : '<span class="inv-glyph" aria-hidden="true">'+ic('gem')+'</span>';
    const hoverName = label + ((art && art.name) ? ' · ' + art.name : '') + ' · stock ' + qty;
    return '<div class="gem-tile '+(on ? 'on' : 'miss')+'" title="'+esc(hoverName)+'">'
      + '<span class="inv-media">'+image+'</span>'
      + '</div>';
  };
  let starArt = null;
  let starQty = 0;
  GEM_RARITY_ORDER.forEach(r => {
    const e = gemInv[r + 'star'];
    if(e){
      starQty += Number(e.quantity) || 0;
      if(e.img && !starArt) starArt = {img: e.img};
    }
  });
  let gHtml = '<div class="gem-tiles" style="grid-template-columns:repeat(2,minmax(0,1fr))">' + required.map(n =>
    tileFor('gem ' + n, gemArtFor('gem' + n), stockQtyFor(n), activeNums.has(String(n)))
  ).join('') + tileFor('star', starArt, starQty, !!d.star_gem_active) + '</div>';
  const gemCountEl = $('#gem-count');
  if(gemCountEl) gemCountEl.textContent = 'gem ' + required.join(', ') + ' · ' + activeRequired.length + '/' + required.length + ' on';
  let gFoot = '';
  const gemMissing = required.filter(n => !activeNums.has(String(n)));
  if(gemMissing.length) gFoot += '<span class="badge warn">missing gem ' + gemMissing.join(', ') + '</span>';
  const gemFootEl = $('#gem-foot');
  if(gemFootEl) gemFootEl.innerHTML = gFoot;
  gr.innerHTML = gHtml;
  const estEl = $('#gem-estimate');
  if(estEl){
    const est = d.gem_estimate;
    if(est && est.slots){
      const slotNums = (est.slot_numbers && est.slot_numbers.length ? est.slot_numbers : required);
      const maxHunts = Math.max(1, ...slotNums.map(n => Number((est.slots[String(n)] || {}).hunts) || 0));
      const estRows = slotNums.map(n => {
        const slot = est.slots[String(n)] || {};
        const art = gemArtFor('gem' + n);
        const mini = art && art.img
          ? '<img src="'+esc(imgSrc(art.img))+'" alt="" loading="lazy" onerror="this.style.display=\'none\'">'
          : '<span class="inv-glyph" aria-hidden="true">'+ic('gem')+'</span>';
        const pct = Math.max(2, Math.round((Number(slot.hunts) || 0) * 100 / maxHunts));
        const isLimit = String(n) === String(est.bottleneck_slot);
        return '<div class="gem-est-row" title="'+esc('gem ' + n + ' · stock ' + fmt.num(slot.stock_qty))+'">'
          + mini
          + '<span class="gem-est-name">gem '+n+'</span>'
          + '<span class="gem-est-bar"><span class="'+(isLimit ? 'limit' : '')+'" style="width:'+pct+'%"></span></span>'
          + '<span class="gem-est-val">~'+fmt.num(slot.hunts)+((slot.secs > 0) ? ' <span class="acct-sub">~'+fmt.wcl(Math.round(slot.secs))+'</span>' : '')+'</span></div>';
      }).join('');
      const starRow = '<div class="gem-est-row"><span class="inv-glyph" aria-hidden="true">'+ic('star')+'</span>'
        + '<span class="gem-est-name">star</span>'
        + '<span class="acct-sub">stock '+fmt.num(est.star_stock_qty)+'</span></div>';
      estEl.hidden = false;
      estEl.innerHTML = '<div class="gem-estimate-line">estimated hunts <strong>~'
        + fmt.num(est.bottleneck_hunts) + '</strong>'
        + ((est.bottleneck_secs > 0) ? ' <span class="acct-sub">avg ~'+fmt.wcl(Math.round(est.bottleneck_secs))+'</span>' : '')
        + (est.bottleneck_slot != null ? ' <span class="acct-sub">limited by gem ' + esc(est.bottleneck_slot) + '</span>' : '')
        + '</div>' + estRows + starRow;
    }else{
      estEl.hidden = true;
      estEl.innerHTML = '';
    }
  }
  const stock = Object.keys(gemInv)
    .filter(k => { const nk = String(k).toLowerCase(); return nk.indexOf('gem') >= 0 || nk.indexOf('star') >= 0; })
    .map(k => [k, gemInv[k] || {}])
    .sort((a, b) => ((b[1].quantity)||0) - ((a[1].quantity)||0));
  const stockEl = $('#gem-stock');
  const gemToggle = $('#gem-toggle');
  if(stockEl){
    stockEl.hidden = false;
    stockEl.innerHTML = stock.length
      ? '<div class="inv-grid" style="margin-top:10px">' + stock.slice(0,4).map(e => invCellHtml(e[0], e[1])).join('') + '</div>'
      : '<div class="card-null" style="padding:8px 0 0">no gem stock cached</div>';
  }
  if(gemToggle){
    gemToggle.hidden = false;
    gemToggle.setAttribute('aria-expanded', gemExpanded ? 'true' : 'false');
    $('#gem-toggle-label').textContent = gemExpanded
      ? 'hide gem stock'
      : 'show gem stock (' + stock.length + ')';
  }
  renderCaptcha(d);

  // WCL
  $('#wcl-reset').textContent = 'resets in '+fmt.wcl(d.wcl_reset_secs);
  const lbTotal = d.lootboxes_wcl || 0, lbFound = d.lootboxes_found_wcl || 0;
  const crTotal = d.crates_wcl || 0, crFound = d.crates_found_wcl || 0;
  const lbPct = lbTotal > 0 ? Math.min(100, Math.round(lbFound/lbTotal*100)) : 0;
  const crPct = crTotal > 0 ? Math.min(100, Math.round(crFound/crTotal*100)) : 0;
  $('#wcl-loot-nums').innerHTML = lbTotal > 0
    ? '<b>'+esc(lbFound)+'</b> / '+esc(lbTotal) : '\u2014';
  $('#wcl-crate-nums').innerHTML = crTotal > 0
    ? '<b>'+esc(crFound)+'</b> / '+esc(crTotal) : '\u2014';
  const lf = $('#wcl-loot-fill');
  lf.style.width = lbPct+'%';
  lf.className = 'wcl-bar-fill'+(lbPct>=100?' done':'');
  const cf = $('#wcl-crate-fill');
  cf.style.width = crPct+'%';
  cf.className = 'wcl-bar-fill'+(crPct>=100?' done':'');
  const wiEl = $('#wcl-items');
  if(wiEl){
    wiEl.innerHTML = (Array.isArray(d.checklist_items) && d.checklist_items.length) ? d.checklist_items.map(it => {
      const cur = Number(it.current) || 0;
      const tot = it.total == null ? null : it.total;
      const hasTot = tot > 0;
      const pct = hasTot ? Math.min(100, Math.round(cur / tot * 100)) : 0;
      const dn = !!it.done;
      let h = '<div class="wcl-bar-label">'+esc(String(it.label || ''));
      h += hasTot ? ' <span class="wcl-nums">'+cur+' / '+tot+'</span></div><div class="wcl-bar"><div class="wcl-bar-fill'+(dn ? ' done' : '')+'" style="width:'+pct+'%"></div></div>' : '</div><div class="acct-sub">'+(it.done ? 'done' : 'open')+'</div>';
      return h;
    }).join('') : '';
  }
  const wclState = $('#wcl-state');
  let wclSt = 'idle';
  if(Array.isArray(d.checklist_items) && d.checklist_items.length){
    wclSt = d.checklist_items.every(it => it.done) ? 'done' : 'hunting';
  } else if (lbTotal > 0 && lbFound < lbTotal) wclSt = 'hunting loot';
  else if (crTotal > 0 && crFound < crTotal) wclSt = 'hunting crates';
  else if (lbTotal > 0 || crTotal > 0) wclSt = 'done';
  wclState.textContent = wclSt;
  wclState.className = 'wcl-state ' + (wclSt === 'idle' ? '' : (wclSt === 'done' ? 'done' : 'hunting'));

  // Pause button state
  const pauseBtn = $('#btn-pause');
  const loopPaused = !!d.loop_paused;
  const pauseLabel = $('#pause-label');
  if(pauseLabel) pauseLabel.textContent = loopPaused ? 'resume loop' : 'pause loop';
  const pauseIcon = $('#pause-icon');
  if(pauseIcon) pauseIcon.innerHTML = ic(loopPaused ? 'play' : 'pause');
  pauseBtn.className = 'btn' + (loopPaused ? ' btn-paused' : '');

  // Zoo
  $('#zoo-cycle').textContent = d.last_zoo_sell_cycle || 'never';
  $('#zoo-earned').textContent = fmt.num(d.last_zoo_sell_cowoncy);
  $('#zoo-total').textContent = fmt.num(d.zoo_sold_total);

  // Autohunt
  function ahReturnText(d){const n=Date.now()/1e3,f=(r,p)=>p+fmt.clock(r)+' (in '+fmt.wcl(Math.max(0,Math.ceil(r-n)))+')';if(d.autohunt_return_at)return f(d.autohunt_return_at,'back at ');if(d.autohunt_deadline)return f(d.autohunt_deadline,d.autohunt_running?'wakes at ':'next at ');return null;}
  const ahRet = ahReturnText(d);
  const pill = $('#hunt-pill');
  const isRunning = d.autohunt_running;
  pill.textContent = isRunning ? 'running' : 'waiting';
  pill.className = 'status-pill ' + (isRunning ? 'running' : 'waiting');
  const nextEl = $('#hunt-next');
  nextEl.textContent = ahRet != null ? ahRet : ((!isRunning && d.autohunt_remaining > 0)
    ? 'next in '+fmt.wcl(Math.ceil(d.autohunt_remaining))
    : (isRunning ? 'autohunt active' : 'idle'));

  // Boss tickets
  const bt = d.boss_tickets || 0;
  $('#boss-num').textContent = bt;
  let tv = '';
  for(let i=0;i<BOSS_TICKETS;i++) tv += '<span class="ticket '+(i < bt ? 'filled' : 'empty')+'"></span>';
  $('#boss-visual').innerHTML = tv;

  // Autohunt card (this account)
  const ahState = $('#ov-ah-state');
  if(ahState){
    ahState.textContent = isRunning ? 'running' : 'waiting';
    ahState.className = 'status-pill ' + (isRunning ? 'running' : 'waiting');
  }
  const ahRunning = $('#ov-ah-running');
  if(ahRunning) ahRunning.textContent = isRunning ? 'running' : 'waiting';
  const ahRem = $('#ov-ah-remaining');
  if(ahRem) ahRem.textContent = ahRet != null ? ahRet : ((!isRunning && d.autohunt_remaining > 0)
    ? 'next in '+fmt.wcl(Math.ceil(d.autohunt_remaining))
    : (isRunning ? 'active' : 'idle'));
  const ahReturn = $('#ov-ah-return');
  if(ahReturn) ahReturn.textContent = ahRet != null ? ahRet : (isRunning ? 'active' : 'idle');
  const ahCap = $('#ov-ah-captcha');
  if(ahCap) ahCap.textContent = d.captcha_kind || '—';
  const ahCycle = $('#ov-ah-cycle');
  if(ahCycle) ahCycle.textContent = fmt.num(d.cycle);

  // Timeline
  renderTimeline(d);
}

/* ═══════════════════════════════════════════════════════════════════════════
   §3.5  CAPTCHA PANEL
   ═══════════════════════════════════════════════════════════════════════════ */
let captchaStatus = '';

function renderCaptcha(d){
  const card = $('#card-captcha');
  if(!card) return;
  card.hidden = !viewingSelf || !d.captcha_detected || d.captcha_panel_enabled === false;
  if(card.hidden) return;
  $('#captcha-kind').textContent = d.captcha_kind || '—';
  $('#captcha-count').textContent = (d.captcha_letter_count == null) ? '—' : d.captcha_letter_count;
  $('#captcha-tried').textContent = fmt.num(d.captcha_answers_tried);
  $('#captcha-time').textContent = d.captcha_detected_at ? fmt.clock(d.captcha_detected_at) : '—';
  const image = $('#captcha-image');
  const url = d.captcha_image_url;
  if(url){
    image.src = url;
    image.hidden = false;
    $('#captcha-noimg').hidden = true;
  }else{
    image.removeAttribute('src');
    image.hidden = true;
    $('#captcha-noimg').hidden = false;
  }
  $('#captcha-status').textContent = captchaStatus;
}

async function captchaPost(path, body){
  try{
    const r = await fetch(path,{
      method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify(body || {})
    });
    const d = await r.json().catch(()=>({}));
    captchaStatus = r.ok ? (d.detail || 'done') : (d.error || ('HTTP '+r.status));
  }catch(e){ captchaStatus = 'request failed'; }
  $('#captcha-status').textContent = captchaStatus;
}

function submitCaptcha(){
  const input = $('#captcha-answer');
  const answer = input.value.trim();
  if(!answer){
    captchaStatus = 'enter an answer';
    $('#captcha-status').textContent = captchaStatus;
    return;
  }
  input.value = '';
  captchaPost('/api/captcha/answer',{answer:answer});
}

/* ═══════════════════════════════════════════════════════════════════════════
   §4  TIMELINE
   ═══════════════════════════════════════════════════════════════════════════ */
let activeFilter = 'all';
const KIND_ORDER = ['all','cash','zoo','autohunt','gem','flootbox','quest','boss','captcha','system'];
const KIND_ICONS = {all:'layers',cash:'banknote',zoo:'paw-print',autohunt:'crosshair',gem:'gem',flootbox:'package-open',quest:'scroll-text',boss:'swords',captcha:'shield-alert',system:'cpu'};

function renderTimeline(d, force){
  const filters = $('#timeline-filters');
  const list = $('#timeline-list');
  const events = d.events || [];
  if(!force && (filters.contains(document.activeElement) || list.contains(document.activeElement))) return;

  filters.innerHTML = KIND_ORDER.map(k =>
    '<button class="chip'+(k===activeFilter?' is-active':'')+'" data-kind="'+k+'">'+ic(KIND_ICONS[k]||'info')+k+'</button>'
  ).join('');

  filters.onclick = e => {
    const btn = e.target.closest('.chip');
    if(!btn) return;
    activeFilter = btn.dataset.kind;
    renderTimeline(lastSnapshot || d, true);
  };

  const visible = activeFilter === 'all'
    ? events
    : events.filter(ev => ev.kind === activeFilter);

  list.innerHTML = visible.slice(0, 50).map(ev =>
    '<li class="timeline-item prio-'+esc(ev.priority||'info')+'">'+
      '<span class="rail-dot"></span>'+
      '<span class="timeline-clock">'+fmt.clock(ev.ts)+'</span>'+
      '<span class="timeline-kind">'+ic(KIND_ICONS[ev.kind]||'info')+esc(ev.kind)+'</span>'+
      '<span class="timeline-text">'+esc(ev.text)+'</span>'+
      (ev.meta && Object.keys(ev.meta).length
        ? '<span class="timeline-meta"><details><summary>meta</summary><pre>'+esc(JSON.stringify(ev.meta,null,2))+'</pre></details></span>'
        : '')+
    '</li>'
  ).join('');

  if(!list.innerHTML) list.innerHTML = '<li class="card-null" style="list-style:none">no events</li>';
  refreshIcons();
}

/* ═══════════════════════════════════════════════════════════════════════════
   §4.5  ADMIN (secret combo → unlock → actions)
   ═══════════════════════════════════════════════════════════════════════════ */
const ADMIN_COMBO = ['pulse-heart','kpi-cash','kpi-cycles','kpi-uptime','kpi-onair'];
let comboIdx = 0, comboTimer = null;

function resetCombo(){
  comboIdx = 0;
  if(comboTimer){ clearTimeout(comboTimer); comboTimer = null; }
}

function registerCombo(){
  ADMIN_COMBO.forEach(id => {
    const el = document.getElementById(id);
    if(!el) return;
    el.addEventListener('click', e => {
      if(el.id === 'pulse-heart') e.preventDefault();
      if(el.id !== ADMIN_COMBO[comboIdx]){ resetCombo(); return; }
      comboIdx++;
      if(comboIdx === 1) comboTimer = setTimeout(resetCombo, 20000);
      if(comboIdx === ADMIN_COMBO.length){
        resetCombo();
        adminPost('/api/admin/unlock', {combo: ADMIN_COMBO.join('|')});
      }
    });
  });
}

let adminUnlocked = false;

async function adminRefresh(){
  try{
    const r = await fetch('/api/admin/state', {headers:{'Cache-Control':'no-cache'}});
    if(!r.ok) return;
    const st = await r.json();
    adminUnlocked = !!(st.allowed && st.unlocked);
  }catch(e){ return; }
  const el = $('#admin');
  el.hidden = !adminUnlocked;
  $('#admin-session').textContent = adminUnlocked ? 'unlocked' : 'locked';
}

let armTimer = null, armedAction = null;

function setBtnLabel(btn, txt){
  const label = btn.querySelector('.btn-label');
  if(label) label.textContent = txt; else btn.textContent = txt;
}

function onAdminClick(e){
  const btn = e.target.closest('button');
  if(!btn) return;

  if(btn.id === 'btn-admin-lock'){
    adminPost('/api/admin/lock', {});
    return;
  }
  if(btn.id === 'btn-pause'){
    const pauseLbl = btn.querySelector('.btn-label');
    const pausing = ((pauseLbl ? pauseLbl.textContent : btn.textContent).indexOf('pause') === 0);
    adminPost('/api/admin/pause', {paused: pausing});
    return;
  }
  if(btn.dataset.armed){
    const act = btn.dataset.armed;
    if(armedAction === act){
      armedAction = null;
      if(armTimer){ clearTimeout(armTimer); armTimer = null; }
      setBtnLabel(btn, act === 'restart' ? 'send w restart' : 'stop bot');
      btn.classList.remove('armed');
      adminPost('/api/admin/'+act, {});
    }else{
      armedAction = act;
      setBtnLabel(btn, 'confirm '+act+'?');
      btn.classList.add('armed');
      if(armTimer) clearTimeout(armTimer);
      armTimer = setTimeout(()=>{
        armedAction = null;
        setBtnLabel(btn, act === 'restart' ? 'restart bot' : 'stop bot');
        btn.classList.remove('armed');
      }, 4000);
    }
    return;
  }
  if(btn.dataset.action){
    adminPost('/api/admin/action', {action: btn.dataset.action});
  }
}

function sendAdminCmd(){
  const input = $('#admin-cmd-input');
  const cmd = input.value.trim();
  if(!cmd) return;
  adminPost('/api/admin/command', {command: cmd});
  input.value = '';
}

async function adminPost(path, body){
  const feedback = $('#admin-feedback');
  try{
    const r = await fetch(path, {
      method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify(body || {}),
    });
    const d = await r.json().catch(()=>({}));
    if(r.ok){
      feedback.textContent = d.detail || 'done';
      feedback.className = 'admin-feedback ok';
      if(path === '/api/admin/unlock') adminRefresh();
    }else{
      feedback.textContent = d.error || 'HTTP '+r.status;
      feedback.className = 'admin-feedback err';
    }
  }catch(err){
    feedback.textContent = 'request failed';
    feedback.className = 'admin-feedback err';
  }
  setTimeout(()=>{ feedback.textContent=''; }, 4000);
}

/* ═══════════════════════════════════════════════════════════════════════════
   §4.5  ACCOUNT RAIL + COMBINED VIEW
   ═══════════════════════════════════════════════════════════════════════════ */
let selectedAccount = storeGet('ov-account');
(function(){
  const match = String(window.location.hash || '').match(/#account=([a-z0-9_-]+)/i);
  if(match) selectedAccount = match[1].toLowerCase();
})();
function compactCash(n){
  const v = Number(n) || 0;
  const abs = Math.abs(v);
  if(abs >= 1e6) return (v / 1e6).toFixed(2) + 'M';
  if(abs >= 1e3) return (v / 1e3).toFixed(1) + 'k';
  return String(v);
}
let selfName = 'main';
let accountsCache = null;
let peerSnapCache = {};
const SHARE_COLORS = ['var(--accent)','var(--green)','var(--amber)','var(--pink)','var(--cyan)','var(--violet)','var(--red)'];

function accountInitials(label){
  const parts = String(label || '?').split(/[\s_-]+/).filter(Boolean);
  const text = parts.slice(0, 2).map(w => w.charAt(0)).join('').toUpperCase();
  return text || '?';
}
function accountHue(label){
  let total = 0;
  const text = String(label || '');
  for(let i = 0; i < text.length; i++) total += text.charCodeAt(i);
  return total % 360;
}
function avatarHtml(row){
  const lean = row.lean || {};
  const label = lean.discord_name || row.name || '?';
  const url = imgSrc(lean.avatar_url || '');
  const img = url
    ? '<img src="'+esc(url)+'" alt="" loading="lazy" onerror="this.remove()">'
    : '';
  return '<span class="acct-ava" style="background:hsl('+accountHue(row.name||label)+' 42% 30%)" aria-hidden="true">'
    + esc(accountInitials(label)) + img + '</span>';
}
function stateDotClass(row){
  const lean = row.lean || {};
  if(!row.online) return row.enabled === false ? '' : ' warn';
  if(lean.captcha_detected) return ' warn';
  if(lean.autohunt_running) return ' hunting';
  if(lean.loop_paused) return ' warn';
  return ' on';
}
function renderRail(data, sel, force){
  const host = $('#acct-list');
  if(!host) return;
  if(!force && host.contains(document.activeElement)) return;
  const rows = Array.isArray(data.accounts) ? data.accounts : [];
  const summary = data.summary || {};
  const hunting = Number(summary.accounts_hunting) || 0;
  const online = Number(summary.accounts_online) || 0;
  let html = '<button type="button" class="acct-row'+(sel === 'all' ? ' is-active' : '')+'" data-account="all">'
    + '<span class="acct-ava all-ava" aria-hidden="true">'+ic('layers')+'</span>'
    + '<span class="acct-meta"><span class="acct-name">All accounts</span>'
    + '<span class="acct-sub" style="display:block">'+online+' / '+rows.length+' online</span></span>'
    + '<span class="acct-cash"><b>'+compactCash(summary.total_cash)+'</b>'+hunting+' hunting</span></button>';
  html += rows.map(row => {
    const lean = row.lean || {};
    const label = lean.discord_name || row.name;
    const state = String(row.state || (row.online ? 'running' : 'offline'));
    const sub = row.name + (row.is_self ? ' · this' : '');
    const cash = row.online
      ? '<b>'+compactCash(lean.cash_balance)+'</b>'+fmt.num(row.cash_share || 0)+'% cash'
      : '<b>offline</b>'+esc(state);
    return '<button type="button" class="acct-row'+(sel === row.name ? ' is-active' : '')+'" data-account="'+esc(row.name)+'">'
      + avatarHtml(row)
      + '<span class="acct-meta"><span class="acct-name" title="'+esc(label)+'">'+esc(label)+'</span>'
      + '<span class="acct-sub" style="display:block">'+esc(sub)+'</span></span>'
      + '<span class="acct-cash">'+cash+'</span></button>';
  }).join('');
  host.innerHTML = html;
  host.querySelectorAll('.acct-row').forEach(btn => {
    const ava = btn.querySelector('.acct-ava');
    const row = rows.find(r => r.name === btn.dataset.account);
    if(ava && row){
      const dot = document.createElement('span');
      dot.className = 'acct-dot' + stateDotClass(row);
      ava.appendChild(dot);
    }
  });
}
function miniSlots(lean){
  const gems = (lean && lean.gems) || {};
  const required = Array.isArray(gems.required) ? gems.required : [1, 3, 4];
  const active = new Set((gems.active_required || []).map(String));
  let html = '<span class="mini-slots" title="required gems, then star">';
  html += required.map(n => '<span class="mini-slot'+(active.has(String(n)) ? ' on' : '')+'">'+esc(n)+'</span>').join('');
  html += '<span class="mini-slot'+(gems.star_active ? ' star-on' : '')+'" title="star gem">'+ic('star')+'</span>';
  return html + '</span>';
}
function stateBadge(state){
  const cls = state === 'hunting' ? 'accent' : state === 'running' ? 'ok' : state === 'captcha' ? 'err' : state === 'paused' ? 'warn' : '';
  return '<span class="badge '+cls+'">'+esc(state)+'</span>';
}
function renderAllView(data){
  const summary = data.summary || {};
  const rows = Array.isArray(data.accounts) ? data.accounts : [];
  const set = (id, value) => { const el = document.getElementById(id); if(el) el.textContent = value; };
  set('all-cash', fmt.num(summary.total_cash));
  set('all-cash-sub', (summary.accounts_online || 0) + ' online accounts');
  set('all-cycles', fmt.num(summary.total_cycles));
  set('all-hunting', (summary.accounts_hunting || 0) + ' of ' + (summary.accounts_online || 0));
  set('all-hunting-sub', (summary.hunting_names || []).join(', ') || 'none hunting');
  set('all-online', (summary.accounts_online || 0) + ' of ' + (summary.accounts_total || rows.length));
  set('all-online-sub', 'accounts reporting live');
  $('#kpi-cash-val').textContent = fmt.num(summary.total_cash);
  $('#kpi-cycles-val').textContent = fmt.num(summary.total_cycles);
  set('kpi-cash-sub', (summary.accounts_online || 0) + ' online accounts');
  set('kpi-cycles-sub', 'across ' + (summary.accounts_online || 0) + ' processes');
  set('ov-title-sub', 'All accounts combined, live balances only. ' + (summary.accounts_online || 0) + ' online, ' + (summary.accounts_total || 0) + ' total. Hunting now: ' + ((summary.hunting_names || []).join(', ') || 'none') + '.');
  const started = rows.filter(r => r.online && (r.lean || {}).started_at).map(r => Number(r.lean.started_at));
  if(started.length){
    $('#kpi-uptime-val').textContent = fmt.uptime(Math.min.apply(null, started));
    $('#kpi-uptime-sub').textContent = 'longest running account';
  }
  const gen = Number(data.generated_at) || 0;
  if(gen){
    const rel = fmt.rel(gen);
    $('#kpi-onair-val').textContent = rel || '—';
    $('#kpi-onair-sub').textContent = 'fleet snapshot';
    const stalenessEl = $('#staleness');
    if(stalenessEl) stalenessEl.textContent = rel ? 'updated '+rel : '';
  }
  const footCycle = document.getElementById('foot-cycle');
  if(footCycle) footCycle.textContent = fmt.num(summary.total_cycles);
  const online = rows.filter(r => r.online);
  const barFor = (barId, legendId, key, shareKey) => {
    const bar = document.getElementById(barId);
    const legend = document.getElementById(legendId);
    if(!bar || !legend) return;
    bar.innerHTML = online.map((row, i) =>
      '<span class="share-seg" title="'+esc(row.name)+' '+fmt.num(row[shareKey] || 0)+ '%" style="width:'+(Number(row[shareKey]) || 0)+'%;background:hsl('+accountHue(row.name)+' 48% 54%)"></span>'
    ).join('');
    legend.innerHTML = online.length ? online.map((row, i) => {
      const lean = row.lean || {};
      const value = key === 'cash_balance' ? fmt.num(lean.cash_balance) : fmt.num(lean.cycle);
      return '<span class="lg"><span class="sw" style="background:hsl('+accountHue(row.name)+' 48% 54%)"></span>'
        + esc(lean.discord_name || row.name) + ' <b class="val">'+value+' · '+fmt.num(row[shareKey] || 0)+'%</b></span>';
    }).join('') : '<span class="lg">no online accounts</span>';
  };
  barFor('all-cash-bar', 'all-cash-legend', 'cash_balance', 'cash_share');
  barFor('all-cycle-bar', 'all-cycle-legend', 'cycle', 'cycle_share');
  const leaderChip = (label, account, value, sub) =>
    '<div class="leader-chip"><span class="k">'+esc(label)+'</span><span class="v">'+esc(account || '—')+'</span><span class="s">'+esc(value)+(sub ? ' · '+esc(sub) : '')+'</span></div>';
  const leaders = summary.leaders || {};
  const richRow = online.find(r => r.name === (leaders.richest || {}).account);
  const busyRow = online.find(r => r.name === (leaders.busiest || {}).account);
  const fastRow = online.slice().sort((a, b) => (Number((b.lean || {}).cash_per_hour) || 0) - (Number((a.lean || {}).cash_per_hour) || 0))[0];
  const stockedRow = online.find(r => r.name === (leaders.most_stocked || {}).account);
  const nameOf = r => r ? ((r.lean || {}).discord_name || r.name) : '—';
  $('#all-leaders').innerHTML =
    leaderChip('richest', nameOf(richRow), fmt.num((leaders.richest || {}).value) + ' cash')
    + leaderChip('busiest', nameOf(busyRow), fmt.num((leaders.busiest || {}).value) + ' cycles')
    + leaderChip('fastest cash', nameOf(fastRow), fmt.num(Math.round(Number((fastRow && fastRow.lean && fastRow.lean.cash_per_hour) || 0))) + ' / h')
    + leaderChip('most stocked', nameOf(stockedRow), fmt.num((leaders.most_stocked || {}).value) + ' stock boxes + crates');
  $('#all-rows').innerHTML = rows.length ? rows.map(row => {
    const lean = row.lean || {};
    const perHour = Number(lean.cash_per_hour) || 0;
    return '<tr><td><strong>'+esc(lean.discord_name || row.name)+'</strong><br><span class="acct-sub">'+esc(row.name)+'</span></td>'
      + '<td>'+stateBadge(row.state || 'offline')+'</td>'
      + '<td class="num">'+(row.online ? fmt.num(lean.cash_balance) + '<br><span class="acct-sub">'+fmt.num(row.cash_share || 0)+'%</span>' : '—')+'</td>'
      + '<td class="num">'+(row.online ? fmt.num(lean.cycle) + '<br><span class="acct-sub">'+fmt.num(row.cycle_share || 0)+'%</span>' : '—')+'</td>'
      + '<td class="num">'+(row.online ? (perHour > 0 ? '+' : '') + fmt.num(Math.round(perHour)) : '—')+'</td>'
      + '<td class="num">'+(row.online ? fmt.num(lean.lootboxes) : '—')+'</td>'
      + '<td class="num">'+(row.online ? fmt.num(lean.crates) : '—')+'</td>'
      + '<td class="num">'+(row.online ? fmt.num(lean.quests_count) : '—')+'</td>'
      + '<td>'+(row.online ? miniSlots(lean) : '—')+'</td>'
      + '<td class="num" title="'+esc(lean.gem_estimate && lean.gem_estimate.bottleneck_slot != null ? 'limited by gem ' + lean.gem_estimate.bottleneck_slot : '')+'">'+(row.online && lean.gem_estimate ? '~'+fmt.num(lean.gem_estimate.bottleneck_hunts) : '—')+'</td></tr>';
  }).join('') : '<tr><td colspan="10" class="card-null">no accounts yet</td></tr>';
  const merged = Array.isArray(summary.merged_inventory) ? summary.merged_inventory : [];
  $('#all-inv-list').innerHTML = merged.length
    ? '<div class="inv-grid">' + merged.map(e => invCellHtml(e.name, e)).join('') + '</div>'
    : '<div class="card-null">no items cached</div>';
  const flags = Array.isArray(summary.attention) ? summary.attention : [];
  $('#all-attn').innerHTML = flags.length
    ? flags.map(f => '<div class="attn-item">'+esc(f)+'</div>').join('')
    : '<div class="card-null" style="padding:0">nothing needs attention</div>';
}
function showView(mode){
  const all = $('#view-all');
  const app = $('#app');
  if(all) all.hidden = mode !== 'all';
  if(app) app.hidden = mode === 'all';
  if(mode === 'all'){
    const adm = $('#admin');
    if(adm) adm.hidden = true;
  }
}
function effectiveSelection(data){
  const rows = Array.isArray(data.accounts) ? data.accounts : [];
  if(selectedAccount === 'all') return 'all';
  if(selectedAccount && rows.some(r => r.name === selectedAccount)) return selectedAccount;
  return rows.length > 1 ? 'all' : selfName;
}

/* ═══════════════════════════════════════════════════════════════════════════
   §5  POLLER + ETag
   ═══════════════════════════════════════════════════════════════════════════ */
let etag = null;
let pollInFlight = false;

function setConn(ok){
  const dot = $('#conn-dot');
  const label = $('#conn-label');
  dot.className = 'dot' + (ok ? '' : ' err');
  label.textContent = ok ? 'live' : 'error';
}

async function loadAccounts(){
  const r = await fetch('/api/overview/accounts', {headers:{'Cache-Control':'no-cache'}});
  if(!r.ok) throw new Error('HTTP '+r.status);
  return await r.json();
}
async function fetchPeerSnapshot(name){
  const r = await fetch('/api/overview/accounts/' + encodeURIComponent(name), {headers:{'Cache-Control':'no-cache'}});
  if(!r.ok) throw new Error('HTTP '+r.status);
  return await r.json();
}
function applyAccounts(data){
  accountsCache = data;
  selfName = data.self_name || selfName || 'main';
  const sel = effectiveSelection(data);
  renderRail(data, sel);
  if(sel === 'all'){
    viewingSelf = sel === selfName;
    showView('all');
    renderAllView(data);
  }else{
    showView('one');
    if(sel === selfName){
      viewingSelf = true;
      if(lastSnapshot) renderAll(lastSnapshot);
    }else{
      viewingSelf = false;
      const cached = peerSnapCache[sel];
      if(cached) renderAll(cached);
    }
  }
}
async function refreshPeer(sel){
  if(!sel || sel === 'all' || sel === selfName) return;
  try{
    const d = await fetchPeerSnapshot(sel);
    peerSnapCache[sel] = d;
    if(effectiveSelection(accountsCache || {accounts:[]}) === sel) renderAll(d);
  }catch(e){
    const card = $('#card-captcha');
    if(card) card.hidden = true;
    const footCycle = document.getElementById('foot-cycle');
    if(footCycle && effectiveSelection(accountsCache || {accounts:[]}) === sel){
      footCycle.textContent = 'offline';
    }
  }
}
function renderGiveaway(g){
  if(!g) return;
  const st = $('#ov-gw-state');
  if(st){
    st.textContent = g.enabled ? 'enabled' : 'disabled';
    st.className = 'status-pill ' + (g.enabled ? 'running' : 'waiting');
  }
  const en = $('#ov-gw-enabled');
  if(en) en.textContent = g.enabled ? 'on' : 'off';
  const ch = $('#ov-gw-channels');
  if(ch){
    const n = Array.isArray(g.watched_channels) ? g.watched_channels.length
      : (Array.isArray(g.channel_ids) ? g.channel_ids.length : 0);
    ch.textContent = fmt.num(n);
  }
  const jo = $('#ov-gw-joined');
  if(jo) jo.textContent = fmt.num(g.joined_count || 0);
  const last = $('#ov-gw-last');
  if(last) last.textContent = g.last_joined_title || '—';
}
async function fetchGiveaway(){
  try{
    const r = await fetch('/api/giveaway',{headers:{'Cache-Control':'no-cache'}});
    if(!r.ok) return;
    renderGiveaway(await r.json());
  }catch(e){ return; }
}
async function poll(forceRail){
  if(document.hidden || pollInFlight) return;
  pollInFlight = true;
  try{
    const data = await loadAccounts();
    setConn(true);
    const note = document.getElementById('conn-note');
    if(note) note.remove();
    if(data && Array.isArray(data.accounts) && data.accounts.length){
      selfName = data.self_name || selfName;
      const sel = effectiveSelection(data);
      selectedAccount = sel;
      renderRail(data, sel, forceRail);
      if(sel === 'all'){
        viewingSelf = sel === selfName;
        showView('all');
        renderAllView(data);
      }else if(sel === selfName){
        const headers = { 'Cache-Control':'no-cache' };
        if(etag) headers['If-None-Match'] = etag;
        const r = await fetch('/api/status',{headers});
        if(r.status === 304){
          const ts = Number(r.headers.get('X-Snapshot-Timestamp'));
          if(lastSnapshot && Number.isFinite(ts) && ts > 0){
            lastSnapshot._timestamp = ts;
            if(viewingSelf){
              const rel = fmt.rel(ts);
              $('#kpi-onair-val').textContent = rel || '\u2014';
              const stalenessEl = $('#staleness');
              if(stalenessEl) stalenessEl.textContent = rel ? 'updated '+rel : '';
              const footAge = document.getElementById('foot-age');
              if(footAge) footAge.textContent = rel ? rel.replace(' ago','') : '\u2014';
            }
          }
        }else if(r.ok){
          etag = r.headers.get('ETag');
          const d = await r.json();
          viewingSelf = true;
          showView('one');
          renderAll(d);
        }
      }else{
        viewingSelf = false;
        showView('one');
        refreshPeer(sel);
      }
    }else{
      const headers = { 'Cache-Control':'no-cache' };
      if(etag) headers['If-None-Match'] = etag;
      const r = await fetch('/api/status',{headers});
      if(!r.ok && r.status !== 304) throw new Error('HTTP '+r.status);
      if(r.status === 200){
        etag = r.headers.get('ETag');
        renderAll(await r.json());
      }
    }
    refreshIcons();
    fetchGiveaway();
    adminRefresh();
  }catch(e){
    setConn(false);
    refreshIcons();
    let note = document.getElementById('conn-note');
    if(!note){
      note = document.createElement('div');
      note.id = 'conn-note';
      note.className = 'error-msg';
      note.textContent = 'failed to fetch status \u2014 retrying\u2026';
      const app = $('#app');
      if(app && app.parentNode) app.parentNode.insertBefore(note, app);
      else document.body.prepend(note);
    }
  }finally{
    pollInFlight = false;
  }
}

/* ═══════════════════════════════════════════════════════════════════════════
   §6  BOOT
   ═══════════════════════════════════════════════════════════════════════════ */
document.addEventListener('DOMContentLoaded',()=>{
  registerCombo();
  const invToggleBtn = $('#inv-toggle');
  if(invToggleBtn) invToggleBtn.addEventListener('click',()=>{
    invExpanded = !invExpanded;
    storeSet('ov-inv-open', invExpanded ? '1' : '0');
    if(lastSnapshot) renderAll(lastSnapshot);
  });
  const gemToggleBtn = $('#gem-toggle');
  if(gemToggleBtn) gemToggleBtn.addEventListener('click',()=>{
    gemExpanded = !gemExpanded;
    storeSet('ov-gem-open', gemExpanded ? '1' : '0');
    if(lastSnapshot) renderAll(lastSnapshot);
  });
  const rail = $('#acct-list');
  if(rail) rail.addEventListener('click', ev => {
    const btn = ev.target && ev.target.closest ? ev.target.closest('.acct-row') : null;
    if(!btn) return;
    selectedAccount = btn.dataset.account || 'all';
    storeSet('ov-account', selectedAccount);
    etag = null;
    poll(true);
  });
  $('#btn-captcha-send').addEventListener('click',submitCaptcha);
  $('#btn-captcha-resume').addEventListener('click',async()=>{
    const ok = await window.confirmDialog('Resume only if OwO has verified you. Resuming now will let the bot send again.','Resume bot');
    if(ok) captchaPost('/api/captcha/resume',{force:true});
  });
  $('#captcha-answer').addEventListener('keydown',e=>{ if(e.key === 'Enter') submitCaptcha(); });
  $('#admin').addEventListener('click', onAdminClick);
  $('#btn-admin-cmd').addEventListener('click', sendAdminCmd);
  $('#admin-cmd-input').addEventListener('keydown', e=>{ if(e.key === 'Enter') sendAdminCmd(); });
  refreshIcons();
  poll();
  setInterval(poll,__REFRESH_MS__);
  // local uptime ticker (no network)
  setInterval(()=>{
    if(!lastSnapshot || !viewingSelf) return;
    const upEl = $('#kpi-uptime-val');
    if(upEl && lastSnapshot.started_at) upEl.textContent = fmt.uptime(lastSnapshot.started_at);
    const stalenessEl = $('#kpi-onair-val');
    if(stalenessEl && lastSnapshot._timestamp) {
      const rel = fmt.rel(lastSnapshot._timestamp);
      stalenessEl.textContent = rel;
    }
  },1000);
});

})();
</script>
</body>
</html>"""


PAGE_CSS = HTML_PAGE.split("<style>", 1)[1].split("</style>", 1)[0]


def _render_page(page: str, current_slug: str = "status", admin_open: bool = False) -> str:
    """Fill runtime values into a page that shares the dashboard styling."""
    try:
        refresh_ms = max(1, int(config.get("dashboard.refresh_secs", 5))) * 1000
    except (TypeError, ValueError):
        refresh_ms = 5000
    try:
        boss_tickets = max(1, int(config.get("boss.tickets", 3)))
    except (TypeError, ValueError):
        boss_tickets = 3
    page = page.replace("__NAV__", webui.nav_html(current_slug, admin_open))
    page = page.replace("__FOOTER__", webui.shell.FOOTER_HTML)
    page = page.replace("__BOSS_TICKETS__", str(boss_tickets))
    return page.replace("__REFRESH_MS__", str(refresh_ms))


_CONFIG_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>NoctOwo · Settings</title>
<link rel="icon" href="/favicon.ico" type="image/png">
<script>try{var t=localStorage.getItem('owo-theme');if(t&&t!=='t3stock'&&['current','t3plum','electric','ocean','ember'].indexOf(t)>-1)document.documentElement.dataset.theme=t;}catch(e){}</script>
<script src="/assets/lucide.min.js"></script>
<style>
__BASE_CSS__
.config-search-wrap{display:flex;align-items:center;gap:6px}
.config-search-wrap .lucide{flex:none;stroke-width:1.6}
.config-search-wrap #config-search{flex:1;min-width:0}
.section-btn .lucide{width:14px;height:14px;vertical-align:-2px;stroke-width:1.9}
.section-title .lucide{width:17px;height:17px;margin-right:8px;vertical-align:-3px;stroke-width:2.4}
.nav-group-toggle .lucide{width:14px;height:14px;vertical-align:-2px;stroke-width:2.2}
.group-caret .lucide{width:13px;height:13px;stroke-width:2.2}
.theme-list{display:grid;grid-template-columns:repeat(3,1fr);gap:10px}
@media(max-width:980px){.theme-list{grid-template-columns:repeat(2,1fr)}}
@media(max-width:600px){.theme-list{grid-template-columns:1fr}}
.theme-row{display:flex;flex-direction:column;gap:10px;padding:12px;border:1px solid var(--hairline);border-radius:var(--radius-sm);background:var(--surface-h);cursor:pointer;position:relative;transition:border-color 0.15s,background 0.15s}
.theme-row:hover{border-color:var(--accent-line)}
.theme-row:focus-visible{outline:2px solid var(--accent-line);outline-offset:2px}
.theme-row.active{border-color:var(--accent-line);background:var(--accent-soft)}
.theme-thumb{width:100%;height:64px;border-radius:8px;flex:none;padding:6px;border:1px solid var(--hairline);display:flex;align-items:center}
.theme-thumb .tp-card{display:block;width:100%;border-radius:6px;padding:9px 11px;font-size:0.78rem;white-space:nowrap}
.theme-thumb .tp-bar{display:inline-block;width:30px;height:8px;border-radius:99px;vertical-align:middle;margin-right:8px}
.theme-thumb .tp-dot{display:inline-block;width:8px;height:8px;border-radius:50%;margin-left:5px;vertical-align:middle}
.theme-meta{flex:1;min-width:0;display:block}
.theme-name{font-size:0.95rem;font-weight:650;letter-spacing:-0.01em;display:flex;align-items:center;gap:9px;flex-wrap:wrap}
.theme-tag{font-family:var(--mono);font-size:0.64rem;font-weight:700;letter-spacing:0.08em;text-transform:uppercase;color:var(--accent-hi);border:1px solid var(--accent-line);background:var(--accent-soft);border-radius:99px;padding:2px 8px}
.theme-strip{display:flex;gap:5px;margin-top:8px}
.theme-strip i{width:13px;height:13px;border-radius:50%;border:1px solid var(--hairline);display:inline-block;flex:none}
.theme-check{color:var(--accent-hi);opacity:0;flex:none;display:inline-flex;position:absolute;top:10px;right:10px}
.theme-row.active .theme-check{opacity:1}
#config-themes{grid-column:2;min-width:0}
/* ═══════════════════════════════════════════════════════════════════════════
   CONFIG PAGE  (full height, grouped sidebar, scrolling form)
   ═══════════════════════════════════════════════════════════════════════════ */
html,body{height:100%}
body{
  display:flex;flex-direction:column;
  padding:0 24px 14px;min-height:100vh;overflow-y:auto;
}
#header{margin-bottom:14px}
.config-page{
  flex:0 0 auto;width:100%;max-width:1240px;margin:0 auto;
  display:flex;flex-direction:column;gap:12px;
}
.config-page .page-head{margin:0}
.config-page .page-title{font-size:1.3rem}
.config-page #page-foot{margin:14px 0 0;padding-bottom:2px;max-width:none;width:100%}

#config-root{
  display:grid;grid-template-columns:250px minmax(0,1fr);
  flex:0 0 auto;min-height:0;padding:0;
}
#config-sidebar{
  display:flex;flex-direction:column;gap:10px;
  position:sticky;top:84px;max-height:calc(100vh - 100px);overflow-y:auto;
  min-height:0;padding:14px 12px;
  border-right:1px solid var(--hairline-2);
  background:rgba(0,0,0,0.16);
}
#config-section-select{display:none}
#config-search{
  flex:0 0 auto;width:100%;
  background:var(--canvas);color:var(--ink);
  border:1px solid var(--hairline);border-radius:var(--radius-xs);
  padding:8px 10px;font-family:var(--sans);font-size:0.82rem;outline:none;
}
#config-search::placeholder{color:var(--ink-muted)}
#config-search:focus{border-color:var(--accent-line);box-shadow:0 0 0 3px color-mix(in srgb, var(--accent) 10%, transparent)}
#config-sections{
  display:flex;flex-direction:column;gap:1px;
  min-height:0;
  padding-right:2px;
}
.nav-group-toggle{
  display:flex;align-items:center;gap:6px;width:100%;
  font-family:var(--mono);font-size:0.7rem;font-weight:600;
  text-transform:uppercase;letter-spacing:0.1em;color:var(--ink-muted);
  background:transparent;border:0;padding:12px 8px 4px;cursor:pointer;text-align:left;
}
.nav-group-toggle:hover{color:var(--ink-dim)}
.nav-group-toggle:first-child{padding-top:2px}
.nav-group-toggle .group-caret{
  margin-left:auto;font-size:0.7rem;line-height:1;color:var(--ink-muted);
  transition:transform 0.12s;
}
.nav-group-toggle.open .group-caret{transform:rotate(180deg)}
.section-list{display:flex;flex-direction:column;gap:1px}
.section-list[hidden]{display:none}
.section-subhead{
  font-family:var(--mono);font-size:0.72rem;font-weight:600;
  text-transform:uppercase;letter-spacing:0.1em;color:var(--ink-muted);
  padding:16px 2px 2px;
}
.cfg-editor-link{color:var(--accent-hi);font-size:0.84rem;text-decoration:none}
.pair-cell{display:flex;flex-direction:column;gap:4px;font-size:0.72rem;color:var(--ink-muted)}
.config-field.dependent-off{opacity:0.55}
.config-field.dependent-off .cfg-editor-link{opacity:0.55}
.config-control[data-state]{display:flex;align-items:center;gap:8px}
.config-control[data-state]::before{content:attr(data-state);font-size:0.72rem;font-weight:600;color:var(--ink-muted);min-width:22px;text-align:right}
.cfg-editor-link:hover{text-decoration:underline}
.section-btn{
  display:flex;align-items:center;gap:8px;
  font-family:var(--sans);font-size:0.84rem;font-weight:500;
  text-align:left;color:var(--ink-dim);background:transparent;
  border:1px solid transparent;border-radius:var(--radius-xs);
  padding:6px 8px;cursor:pointer;transition:background 0.12s, color 0.12s;
  width:100%;
}
.section-btn:hover{background:var(--surface-h);color:var(--ink)}
.section-btn.active{
  background:var(--accent-soft);color:var(--accent-hi);
  border-color:var(--accent-line);
}
.section-name{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.section-btn .dirty-dot{
  width:5px;height:5px;border-radius:50%;background:var(--amber);
  flex:0 0 auto;box-shadow:0 0 0 3px var(--amber-soft);
}

#config-form{
  display:flex;flex-direction:column;gap:28px;min-width:0;min-height:0;
  padding:22px 26px 32px;
  scrollbar-width:thin;scrollbar-color:var(--hairline) transparent;
  scroll-behavior:smooth;
}
.config-section{display:block}
.section-head{
  display:flex;align-items:flex-start;justify-content:space-between;
  gap:12px;margin-bottom:6px;padding-bottom:10px;
  border-bottom:1px solid var(--hairline-2);
}
.section-title{font-size:0.98rem;font-weight:650;letter-spacing:-0.01em}
.section-desc{font-size:0.82rem;color:var(--ink-dim);margin-top:2px;max-width:62ch}
.section-count{
  font-family:var(--mono);font-size:0.72rem;color:var(--ink-muted);
  white-space:nowrap;padding-top:4px;
}
.config-fields{display:flex;flex-direction:column}
.config-field{
  display:flex;align-items:flex-start;gap:16px;
  padding:13px 2px;min-width:0;
  border-bottom:1px solid var(--hairline-2);
}
.config-field:last-child{border-bottom:0}
.config-field.dirty{background:color-mix(in srgb, var(--amber) 5%, transparent)}
.config-field:focus-within{background:color-mix(in srgb, var(--accent) 3%, transparent)}
.cfg-copy{flex:1;min-width:0;display:flex;flex-direction:column;gap:3px}
.config-field-head{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.config-label{font-size:0.84rem;font-weight:600;color:var(--ink);cursor:pointer}
.cfg-badges{display:inline-flex;gap:5px;align-items:center}
.config-help{font-size:0.77rem;line-height:1.45;color:var(--ink-muted)}
.config-control{flex:0 0 230px;min-width:0}
.config-field.wide{flex-wrap:wrap}
.config-field.wide .config-control{flex:1 1 100%}
.config-control input[type=text],
.config-control input[type=number],
.config-control select,
.config-control textarea{
  width:100%;background:var(--canvas);color:var(--ink);
  border:1px solid var(--hairline);border-radius:var(--radius-xs);
  padding:7px 9px;font-family:var(--mono);font-size:0.79rem;outline:none;
  transition:border-color 0.15s, box-shadow 0.15s;
}
.config-control textarea{resize:vertical;min-height:48px;line-height:1.5}
.config-control input:focus,.config-control select:focus,.config-control textarea:focus{
  border-color:var(--accent-line);box-shadow:0 0 0 3px color-mix(in srgb, var(--accent) 10%, transparent);
}
.config-control input:disabled,.config-control select:disabled,.config-control textarea:disabled{
  opacity:0.55;cursor:not-allowed;
}
/* Boolean rows: copy on the left, switch on the right. */
.config-bool{align-items:center;flex-wrap:nowrap}
.config-bool .config-control{flex:0 0 auto}
.config-bool input[type=checkbox]{
  appearance:none;-webkit-appearance:none;
  width:34px;height:20px;border-radius:20px;margin:0;
  background:var(--surface-2);border:1px solid var(--hairline);
  position:relative;cursor:pointer;transition:background 0.15s, border-color 0.15s;
  flex:0 0 auto;
}
.config-bool input[type=checkbox]::after{
  content:'';position:absolute;top:2px;left:2px;width:14px;height:14px;
  border-radius:50%;background:var(--ink-muted);
  transition:left 0.15s var(--ease), background 0.15s;
}
.config-bool input[type=checkbox]:checked{background:var(--accent);border-color:var(--accent)}
.config-bool input[type=checkbox]:checked::after{left:16px;background:#fff}
.config-bool input[type=checkbox]:disabled{opacity:0.5;cursor:not-allowed}
#config-empty{padding:40px 0;text-align:center;color:var(--ink-muted);font-size:0.84rem}

#config-actions{
  flex:0 0 auto;display:flex;align-items:center;gap:10px;flex-wrap:wrap;
  padding:12px 16px;position:sticky;bottom:0;z-index:50;
}
#config-actions .dirty-count{
  font-family:var(--mono);font-size:0.73rem;color:var(--ink-muted);
}
#config-actions .dirty-count.dirty{color:var(--amber)}
#btn-config-save:disabled{background:var(--surface-2);color:var(--ink-muted);border-color:var(--hairline)}
@media (hover:none){#config-actions .form-note{display:none}}
#config-actions .admin-feedback{margin-left:auto;text-align:right}
@media(max-width:860px){
  html{scroll-padding-bottom:72px}
  html,body{height:auto}
  body{display:block;padding:0 12px 16px;overflow:visible}
  .config-page{display:block}
  .config-page .page-head{margin-bottom:12px}
  #config-root{grid-template-columns:1fr;overflow:visible;max-height:none;flex:none;align-items:stretch}
  #config-sidebar{border-right:0;border-bottom:1px solid var(--hairline-2);position:static;max-height:none;overflow:visible;flex-direction:row;flex-wrap:wrap;align-items:center}
  #config-search{flex:1 1 150px}
  .config-search-wrap{flex:1 1 150px}
  .config-section-label{display:none}
  #config-section-select{
    display:block;flex:0 0 auto;width:100%;
    background:var(--canvas);color:var(--ink);
    border:1px solid var(--hairline);border-radius:var(--radius-xs);
    padding:9px 10px;font-family:var(--sans);font-size:0.9rem;outline:none;
  }
  #config-section-select:focus{border-color:var(--accent-line);box-shadow:0 0 0 3px color-mix(in srgb, var(--accent) 10%, transparent)}
  #config-sections{display:none}
  #config-form{overflow:visible;padding:16px 14px 72px}
  .config-control input,.config-control select,.config-control textarea,#config-search,#config-section-select{font-size:16px}
  #config-actions{
    position:sticky;bottom:0;z-index:50;margin-top:12px;background:var(--surface, var(--canvas));border-top:1px solid var(--hairline);
    padding-bottom:calc(12px + env(safe-area-inset-bottom));
  }
  #config-actions{gap:8px}
  #config-actions .dirty-count{white-space:nowrap}
  #config-actions .dirty-count:not(.dirty){display:none}
  #config-actions .admin-feedback{margin-left:0;flex:1 1 100%;text-align:left}
  #config-actions .admin-feedback:empty{display:none}
}
@media(max-width:640px){
  .config-field{flex-wrap:wrap;gap:10px;padding:12px 2px}
  .config-control{flex:1 1 100%}
  .config-bool{flex-wrap:nowrap}
  .config-bool .config-control{flex:0 0 auto}
}
</style>
</head>
<body>

<header id="header" class="glass">
  <a class="brand" href="/" aria-label="Overview">
    <span class="brand-mark" id="pulse-heart" aria-hidden="true"><img src="/brand.png" alt=""></span>
    <span class="brand-name">NoctOwo</span>
  </a>
  <nav id="nav">__NAV__</nav>
</header>

<main class="config-page">
  <div class="page-head">
    <div>
      <h1 class="page-title">Settings</h1>
      <p class="page-sub">All bot behaviour settings in one place. Most changes apply on the next cycle. Tokens and account keys live in <a href="/p/accounts">Secrets</a>, never here.</p>
    </div>
  </div>

  <div id="config-root" class="card">
    <aside id="config-sidebar">
      <label class="config-search-wrap"><i data-lucide="search"></i><input id="config-search" type="search" placeholder="Search settings (press /)" autocomplete="off" spellcheck="false" aria-label="Search settings"></label>
            <select id="config-section-select" aria-label="Settings section"></select>
      <div id="config-sections"></div>
    </aside>
    <div id="config-form"><div class="loading">loading settings…</div></div>
    <div id="config-themes" hidden>
      <section class="config-section">
        <div class="section-head"><div><h2 class="section-title"><i data-lucide="palette"></i>Themes</h2>
        <p class="section-desc">Color only. Layout stays the same, and icons take the theme color. Click a row to apply it. Your choice saves in this browser.</p></div></div>
                <div class="theme-list">
          <div class="theme-row" data-theme-card="t3stock" data-theme-apply="t3stock" role="button" tabindex="0" aria-pressed="true" aria-label="T3 Stock Blue theme">
            <span class="theme-thumb" style="background:#0A0A0A"><span class="tp-card" style="background:#111111;color:#F5F5F5"><span class="tp-bar" style="background:#366FFB"></span><b style="color:#5B84FC">48.2M</b></span></span>
            <span class="theme-meta"><span class="theme-name">T3 Stock Blue <span class="theme-tag">Default</span></span>
            <span class="theme-strip"><i style="background:#0A0A0A"></i><i style="background:#111111"></i><i style="background:#366FFB"></i><i style="background:#4ADE80"></i><i style="background:#FFB900"></i><i style="background:#FF6467"></i><i style="background:#FF7AB6"></i><i style="background:#38BDF8"></i></span></span>
            <span class="theme-check" aria-hidden="true"><i data-lucide="check"></i></span>
          </div>
          <div class="theme-row" data-theme-card="electric" data-theme-apply="electric" role="button" tabindex="0" aria-pressed="false" aria-label="Electric Indigo theme">
            <span class="theme-thumb" style="background:#070812"><span class="tp-card" style="background:#10122B;color:#F2F3FF"><span class="tp-bar" style="background:#7178FF"></span><b style="color:#9BA0FF">48.2M</b></span></span>
            <span class="theme-meta"><span class="theme-name">Electric Indigo <span class="theme-tag">Recommended</span></span>
            <span class="theme-strip"><i style="background:#070812"></i><i style="background:#10122B"></i><i style="background:#7178FF"></i><i style="background:#2EE89A"></i><i style="background:#FFB224"></i><i style="background:#FF5C6C"></i><i style="background:#FF6BC1"></i><i style="background:#22D3EE"></i></span></span>
            <span class="theme-check" aria-hidden="true"><i data-lucide="check"></i></span>
          </div>
          <div class="theme-row" data-theme-card="current" data-theme-apply="current" role="button" tabindex="0" aria-pressed="false" aria-label="Current Indigo Gray theme">
            <span class="theme-thumb" style="background:#0A0B0F"><span class="tp-card" style="background:#101218;color:#E9E7EF"><span class="tp-bar" style="background:#7C86FF"></span><b style="color:#9AA2FF">48.2M</b></span></span>
            <span class="theme-meta"><span class="theme-name">Current Indigo Gray</span>
            <span class="theme-strip"><i style="background:#0A0B0F"></i><i style="background:#101218"></i><i style="background:#7C86FF"></i><i style="background:#46D39A"></i><i style="background:#F5B14C"></i><i style="background:#FF6B6B"></i><i style="background:#FF7AB6"></i><i style="background:#5AD1E6"></i></span></span>
            <span class="theme-check" aria-hidden="true"><i data-lucide="check"></i></span>
          </div>
          <div class="theme-row" data-theme-card="t3plum" data-theme-apply="t3plum" role="button" tabindex="0" aria-pressed="false" aria-label="T3 Flagship Plum theme">
            <span class="theme-thumb" style="background:#1F1A24"><span class="tp-card" style="background:#29232D;color:#F9F8FB"><span class="tp-bar" style="background:#DB2777"></span><b style="color:#F472B6">48.2M</b></span></span>
            <span class="theme-meta"><span class="theme-name">T3 Flagship Plum</span>
            <span class="theme-strip"><i style="background:#1F1A24"></i><i style="background:#29232D"></i><i style="background:#DB2777"></i><i style="background:#4ADE80"></i><i style="background:#FBBF24"></i><i style="background:#FF6B81"></i><i style="background:#FF8FAB"></i><i style="background:#67E8F9"></i></span></span>
            <span class="theme-check" aria-hidden="true"><i data-lucide="check"></i></span>
          </div>
          <div class="theme-row" data-theme-card="ocean" data-theme-apply="ocean" role="button" tabindex="0" aria-pressed="false" aria-label="Ocean Cyan theme">
            <span class="theme-thumb" style="background:#05131B"><span class="tp-card" style="background:#0A1F2C;color:#ECF9FF"><span class="tp-bar" style="background:#38BDF8"></span><b style="color:#7DD3FC">48.2M</b></span></span>
            <span class="theme-meta"><span class="theme-name">Ocean Cyan</span>
            <span class="theme-strip"><i style="background:#05131B"></i><i style="background:#0A1F2C"></i><i style="background:#38BDF8"></i><i style="background:#2DD4BF"></i><i style="background:#FBBF24"></i><i style="background:#FB7185"></i><i style="background:#F472B6"></i><i style="background:#22D3EE"></i></span></span>
            <span class="theme-check" aria-hidden="true"><i data-lucide="check"></i></span>
          </div>
          <div class="theme-row" data-theme-card="ember" data-theme-apply="ember" role="button" tabindex="0" aria-pressed="false" aria-label="Ember Sunset theme">
            <span class="theme-thumb" style="background:#170E0A"><span class="tp-card" style="background:#211310;color:#FFF4EA"><span class="tp-bar" style="background:#F97316"></span><b style="color:#FB923C">48.2M</b></span></span>
            <span class="theme-meta"><span class="theme-name">Ember Sunset</span>
            <span class="theme-strip"><i style="background:#170E0A"></i><i style="background:#211310"></i><i style="background:#F97316"></i><i style="background:#4ADE80"></i><i style="background:#FBBF24"></i><i style="background:#FF6B5E"></i><i style="background:#EC4899"></i><i style="background:#22D3EE"></i></span></span>
            <span class="theme-check" aria-hidden="true"><i data-lucide="check"></i></span>
          </div>
        </div>
      </section>
    </div>
  </div>

  <div id="config-actions" class="card">
    <button class="btn btn-primary" id="btn-config-save" disabled title="Ctrl+S saves"><i data-lucide="save"></i><span class="btn-label">Save changes</span></button>
    <span class="form-note shortcut-hint">Ctrl+S</span>
    <span class="dirty-count" id="config-dirty">No unsaved changes</span>
    <span class="admin-feedback" id="config-feedback"></span>
    <button class="btn btn-ghost btn-danger" id="btn-config-reset"><i data-lucide="rotate-ccw"></i><span class="btn-label">Reset all defaults</span></button>
  </div>
  __FOOTER__
</main>

<div id="toast"></div>

__HELPERS__
<script>
(function(){
'use strict';
const $ = s => document.querySelector(s);
const esc = s => { const d=document.createElement('div'); d.textContent=String(s ?? ''); return d.innerHTML.replace(/"/g,'&quot;').replace(/'/g,'&#39;'); };
const JSON_TYPES = ['extras','json'];

const GROUPS = [
  {name:'Basics', sections:['General','Dashboard','Themes']},
  {name:'Automation', sections:['Hunting','Captcha','Gems','Inventory','Checklist','Quests','Boss','Giveaway','Prayer','Events','Schedule','Humanizer','Auto-enhance','OCR']},
  {name:'Economy', sections:['Economy','Gambling','Level']},
  {name:'System', sections:['Watchdog','Safety','Custom commands','Analytics']}
];
const SECTION_DESC = {
  'General':'Fields marked restart apply at the next bot start.',
  'Dashboard':'Who can open the dashboard, and how often it refreshes.',
  'Hunting':'How the hunt and battle loop paces itself.',
  'Captcha':'How password puzzles are solved, or flagged for a person.',
  'Gems':'Which gems stay active, and what happens when one runs out.',
  'Inventory':'Boxes, crates and selling, handled automatically.',
  'Checklist':'Daily checklist reads and reward claiming.',
  'Quests':'Quest running, rerolls and claiming.',
  'Boss':'Guild boss battles joined automatically.',
  'Giveaway':'Giveaways joined automatically.',
  'Prayer':'The standalone prayer streak bot.',
  'Events':'Event posts that switch special modes on.',
  'Schedule':'Daily window rests this bot; the schedule starts and stops each account. Set the timezone in General > Timezone.',
  'Economy':'Cash, zoo selling and spending rules.',
  'Gambling':'Bet sizing and stop limits for the gambling cog.',
  'Humanizer':'Run and pause cycles, breaks and typing delays.',
  'Safety':'Fixed protections that stay on, plus the human-check exit switch.',
  'Auto-enhance':'Trait upgrades bought with essence.',
  'Custom commands':'Timed messages the bot sends on its own.',
  'OCR':'Reading checklist and quest images as text.',
  'Analytics':'History database and retention.',
  'Level':'Chat XP grinding and presence text.',
  'Watchdog':'Stall detection and automatic restart.',
};
const SAVE_KEY = 'o';
const SECTION_LABELS={'Auto-enhance':'Enhance','Custom commands':'Commands'};
function secLabel(s){ return SECTION_LABELS[s]||s; }
const ic = n => '<i data-lucide="'+n+'"></i>';
const SECTION_ICONS={'General':'settings','Dashboard':'layout-dashboard','Hunting':'crosshair','Captcha':'shield-alert','Gems':'gem','Inventory':'package','Checklist':'clipboard-check','Quests':'scroll-text','Boss':'swords','Giveaway':'gift','Prayer':'hand','Events':'zap','Schedule':'calendar-clock','Humanizer':'activity','Auto-enhance':'wand-sparkles','Economy':'coins','Gambling':'dices','Level':'star','Watchdog':'heart-pulse','Safety':'shield-check','Custom commands':'terminal','Analytics':'chart-line','OCR':'eye','Themes':'palette'};
function secIcon(s){ return SECTION_ICONS[s]||'settings'; }
const GROUP_ICONS={'Basics':'layout-dashboard','Automation':'bot','Economy':'coins','System':'server','Other':'folder'};

let schema=[], values={}, sections=[], activeSection=null, searchTerm='';
let openGroups={}, lastSection=null;
let dirtyPaths={}, fieldByPath={};
const controls={};

let feedbackTimer=null;
function feedback(msg, isError){
  const el=$('#config-feedback');
  el.textContent=msg||'';
  el.className='admin-feedback '+(isError?'err':'ok');
  if(feedbackTimer) clearTimeout(feedbackTimer);
  if(!isError) feedbackTimer=setTimeout(()=>{ if(el.textContent===msg) el.textContent=''; },8000);
}
function valueAt(path){
  let node=values;
  for(const part of path.split('.')){
    if(node==null || typeof node!=='object') return undefined;
    node=node[part];
  }
  return node;
}
function setValueAt(path, value){
  const parts=path.split('.');
  let node=values;
  for(let i=0;i<parts.length-1;i+=1){
    if(node[parts[i]]==null || typeof node[parts[i]]!=='object') node[parts[i]]={};
    node=node[parts[i]];
  }
  node[parts[parts.length-1]]=value;
}
function makeControl(f){
  const t=f.type, v=valueAt(f.path);
  let el;
  if(t==='bool'){
    el=document.createElement('input'); el.type='checkbox'; el.checked=!!v;
    el.addEventListener('change',()=>{
      const hostEl=el.closest ? el.closest('.config-control') : null;
      if(hostEl) hostEl.setAttribute('data-state', el.checked?'On':'Off');
    });
  }else if(t==='int'||t==='float'){
    el=document.createElement('input'); el.type='number';
    if(f.min!==undefined) el.min=String(f.min);
    if(f.max!==undefined) el.max=String(f.max);
    el.step=(t==='float')?'any':'1'; el.value=(v==null?'':String(v));
  }else if(t==='choice'){
    el=document.createElement('select');
    (f.choices||[]).forEach(c=>{
      const o=document.createElement('option');
      if(c && typeof c==='object'){ o.value=String(c.value); o.textContent=String(c.label||c.value); }
      else { o.value=String(c); o.textContent=String(c); }
      el.appendChild(o);
    });
    if(v!==undefined) el.value=String(v);
  }else if(t==='pair_int'||t==='pair_float'){
    el=document.createElement('div'); el.className='pair';
    const low=document.createElement('input'); low.type='number';
    low.step=(t==='pair_float')?'any':'1';
    low.setAttribute('aria-label',(f.label||f.path)+' minimum');
    const high=document.createElement('input'); high.type='number';
    high.step=(t==='pair_float')?'any':'1';
    high.setAttribute('aria-label',(f.label||f.path)+' maximum');
    const pair=(Array.isArray(v)&&v.length===2)?v:[0,0];
    low.value=String(pair[0]); high.value=String(pair[1]);
    low.disabled=!!f.read_only; high.disabled=!!f.read_only;
    const lowCell=document.createElement('label');
    lowCell.className='pair-cell';
    const lowCap=document.createElement('span'); lowCap.textContent='Minimum';
    lowCell.appendChild(lowCap); lowCell.appendChild(low);
    const highCell=document.createElement('label');
    highCell.className='pair-cell';
    const highCap=document.createElement('span'); highCap.textContent='Maximum';
    highCell.appendChild(highCap); highCell.appendChild(high);
    el.appendChild(lowCell); el.appendChild(highCell);
    el._pairLow=low; el._pairHigh=high;
  }else if(t==='int_list'||t==='str_list'){
    el=document.createElement('input'); el.type='text';
    el.value=Array.isArray(v)?v.join(', '):'';
    el.placeholder=f.path.indexOf('channel')>=0?'Channel IDs, comma-separated':f.path.indexOf('priority')>=0?'e.g. gain, duration':f.path.indexOf('whitelist')>=0?'e.g. fang, egg':f.path.indexOf('gems.numbers')>=0?'e.g. 1, 3, 4':f.path.indexOf('gaps_ms')>=0?'e.g. 687, 793':f.path.indexOf('halt_exempt')>=0?'User IDs, comma-separated':'Comma-separated';
  }else if(t==='extras'){
    el=document.createElement('textarea'); el.rows=3;
    const rows=Array.isArray(v)?v:[];
    el.value=rows.map(r=>String(r[0])+', '+r[1]).join('\n');
    el.placeholder='w zoo, 0.03';
  }else if(JSON_TYPES.indexOf(t)>=0){
    el=document.createElement('textarea'); el.rows=(t==='extras'?3:1);
    el.value=JSON.stringify(v===undefined?[]:v);
  }else{
    el=document.createElement('input'); el.type='text'; el.value=(v==null?'':String(v));
    if(f.zone){ el.setAttribute('list','cfg-tz-list'); el.placeholder='e.g. Europe/London'; }
  }
  el.disabled=!!f.read_only;
  el.dataset.path=f.path;
  el.addEventListener('input',()=>markDirty(f.path,true));
  el.addEventListener('change',()=>markDirty(f.path,true));
  controls[f.path]=el;
  return el;
}
function sectionNames(list){
  const names=[];
  list.forEach(f=>{ if(names.indexOf(f.section)<0) names.push(f.section); });
  return names;
}
function matches(f){
  if(!searchTerm) return true;
  return [f.label,f.path,f.help,f.section].some(x => String(x||'').toLowerCase().indexOf(searchTerm)>=0);
}
function groupOf(section){
  for(const g of GROUPS){ if(g.sections.indexOf(section)>=0) return g.name; }
  return 'Other';
}
const THEME_SLUGS=['t3stock','current','t3plum','electric','ocean','ember'];
const THEME_DEFAULT='t3stock';
function currentTheme(){
  try{ const t=localStorage.getItem('owo-theme'); return THEME_SLUGS.indexOf(t)>-1?t:THEME_DEFAULT; }
  catch(e){ return THEME_DEFAULT; }
}
function applyTheme(slug){
  if(THEME_SLUGS.indexOf(slug)<0) slug=THEME_DEFAULT;
  try{ localStorage.setItem('owo-theme',slug); }catch(e){}
  if(slug===THEME_DEFAULT) document.documentElement.removeAttribute('data-theme');
  else document.documentElement.dataset.theme=slug;
  document.querySelectorAll('[data-theme-card]').forEach(card=>{
    const on=card.getAttribute('data-theme-card')===slug;
    card.classList.toggle('active',on);
    card.setAttribute('aria-pressed', on?'true':'false');
  });
  if(window.refreshIcons) window.refreshIcons();
}
function showThemes(on){
  const panel=$('#config-themes'); if(!panel) return;
  panel.hidden=!on;
  const form=$('#config-form'); if(form) form.hidden=on;
  const actions=$('#config-actions'); if(actions) actions.hidden=on;
}
function renderSidebar(){
  const dirtyBySection={};
  Object.keys(dirtyPaths).forEach(p=>{
    const f=fieldByPath[p];
    if(f) dirtyBySection[f.section]=(dirtyBySection[f.section]||0)+1;
  });
  const visible=sections.filter(s=>schema.some(f=>f.section===s));
  const groupNames=GROUPS.map(g=>g.name).concat(['Other']);
  const activeGroup=activeSection?groupOf(activeSection):'';
  let html='',     options='<option value="">'+(searchTerm?'Search results':'Choose a section\u2026')+'</option>';
  groupNames.forEach(name=>{
    const grp=GROUPS.find(g=>g.name===name);
    const inGroup=grp
      ? grp.sections.filter(s=>visible.indexOf(s)>=0 || s==='Themes')
      : visible.filter(s=>groupOf(s)===name);
    if(!inGroup.length) return;
    const open=!!searchTerm || openGroups[name]===true || (openGroups[name]===undefined && name===activeGroup);
    html += '<button type="button" class="nav-group-toggle'+(open?' open':'')+'" data-group="'+esc(name)+'" aria-expanded="'+(open?'true':'false')+'">'+ic(GROUP_ICONS[name]||'folder')+'<span>'+esc(name)+'</span><span class="group-caret" aria-hidden="true"><i data-lucide="chevron-down"></i></span></button>';
    html += '<div class="section-list"'+(open?'':' hidden')+'>';
    let opt='<optgroup label="'+esc(name)+'">';
    inGroup.forEach(s=>{
      html += '<button class="section-btn'+(s===activeSection?' active':'')+'"'+(s===activeSection?' aria-current="true"':'')+' data-section="'+esc(s)+'">'
        + ic(secIcon(s))+'<span class="section-name">'+esc(secLabel(s))+'</span>'
        + (dirtyBySection[s]?'<span class="dirty-dot" title="Unsaved changes"></span>':'')
        + '</button>';
      opt += '<option value="'+esc(s)+'"'+(s===activeSection?' selected':'')+'>'+esc(secLabel(s))+(dirtyBySection[s]?' \u2022 unsaved':'')+'</option>';
    });
    html += '</div>'; options += opt+'</optgroup>';
  });
  $('#config-sections').innerHTML=html;
  const sel=$('#config-section-select');
  if(sel){
    sel.innerHTML=options;
    sel.value=searchTerm?'':(activeSection||lastSection||'');
    sel.style.display=searchTerm?'none':'';
  }
  if(window.refreshIcons) window.refreshIcons();
}
function rangeSuffix(f){
  if(f.min!==undefined&&f.max!==undefined) return ' Range: '+f.min+' to '+f.max+'.';
  if(f.min!==undefined&&f.min!==0) return ' At least '+f.min+'.';
  if(f.max!==undefined) return ' Up to '+f.max+'.';
  return '';
}
function rowHtml(f){
  const help=String(f.help||''), path=String(f.path||'');
  const restart=!!f.restart;
  const badges=(f.read_only?'<span class="always-on">read-only</span>':'')
    + (restart?'<span class="badge warn" title="Save, then restart the bot for this change to apply">restart bot</span>':'');
  const dirty=dirtyPaths[path]?' dirty':'';
  const label='<label class="config-label" data-path="'+esc(path)+'">'+esc(f.label||path)+'</label>';
  const copy='<div class="cfg-copy"><div class="config-field-head">'+label
    + '<span class="cfg-badges">'+badges+'</span></div>'
    + (help?'<span class="config-help">'+esc(help)+esc(rangeSuffix(f))+'</span>':'')
    + '</div>';
  const control='<div class="config-control" data-path="'+esc(path)+'"></div>';
  if(f.editor && f.editor.indexOf('link:')===0){
    return '<div class="config-field'+dirty+'" data-field="'+esc(path)+'">'
      + copy
      + '<div class="config-control"><a class="cfg-editor-link" href="'+esc(f.editor.slice(5))+'">'+esc(f.editor_label||'Open the editor page')+(Array.isArray(valueAt(path))?' \u00b7 '+valueAt(path).length+(valueAt(path).length===1?' entry':' entries'):'')+'</a></div>'
      + '</div>';
  }
  if(f.type==='bool'){
    return '<div class="config-field config-bool'+dirty+'" data-field="'+esc(path)+'">'
      + copy + control + '</div>';
  }
  const wide=JSON_TYPES.indexOf(f.type)>=0 ? ' wide':'';
  return '<div class="config-field'+wide+dirty+'" data-field="'+esc(path)+'">'
    + copy + control + '</div>';
}
const SECTION_MASTER={
  Hunting:'hunting.enabled', Quests:'quests.enabled', Boss:'boss.enabled',
  Giveaway:'giveaway.enabled', Economy:'economy.enabled', Gambling:'gambling.enabled',
  Level:'level.enabled', Watchdog:'watchdog.enabled', 'Auto-enhance':'autoenhance.enabled',
  'Custom commands':'custom_commands.enabled', Schedule:'schedule.enabled'
};
const SECTION_LINKS={
  Giveaway:['/p/giveaway','Open Giveaways'],
  Gambling:['/p/gambling','Open Gambling'],
  Watchdog:['/p/watchdog','Open Watchdog'],
  Analytics:['/p/analytics','Open Analytics'],
  Schedule:['/p/schedule','Open the schedule grid']
};
function rowsHtml(sec, fields){
  let html='', lastGroup=null;
  fields.forEach(f=>{
    if(sec==='Schedule'){
      const g=f.path.indexOf('humanizer.')===0?'Daily window':'Weekly schedule';
      if(g!==lastGroup){ html+='<div class="section-subhead">'+g+'</div>'; lastGroup=g; }
    }
    html+=rowHtml(f);
  });
  const secLink=SECTION_LINKS[sec];
  if(secLink){
    html+='<div class="config-field" data-link-for="'+esc(sec)+'"><div class="cfg-copy"><span class="config-help">This section has its own page.</span></div><div class="config-control"><a class="cfg-editor-link" href="'+esc(secLink[0])+'">'+esc(secLink[1])+'</a></div></div>';
  }
  return html;
}
const DEPENDENTS={
  'humanizer.schedule_enabled':['humanizer.schedule_start_hour','humanizer.schedule_end_hour'],
  'humanizer.break_enabled':['humanizer.break_after_minutes','humanizer.break_minutes'],
  'humanizer.typing_enabled':['humanizer.typing_speed','humanizer.typing_probability','humanizer.typing_mistake_rate'],
  'hunting.enabled':['hunting.wh_wb_gaps_ms','hunting.cycle_gaps_ms'],
  'hunting.autohunt_enabled':['hunting.autohunt_buffer_secs','hunting.autohunt_post_delay_secs','hunting.captcha_timeout_secs','hunting.captcha_retry_secs'],
  'hunting.extra_commands_enabled':['hunting.extra_commands'],
  'inventory.crates_enabled':['inventory.crate_interval_secs'],
  'schedule.enabled':['schedule.mode','schedule.check_secs','schedule.restart_delay_secs'],
  'quests.enabled':['quests.help_channel_id','quests.action_target','quests.gambles_per_tick','quests.social_interval_secs','quests.passive_cycles','quests.reroll_enabled','quests.claim_enabled'],
  'checklist.enabled':['checklist.recheck_cycles','checklist.claim_rewards'],
  'captcha.letterword_enabled':['captcha.letterword_min_confidence','captcha.letterword_mean_confidence','captcha.model_path'],
  'inventory.zoo_sell_enabled':['inventory.zoo_sell_every_cycles'],
  'economy.enabled':['economy.dry_run','economy.bank_enabled','economy.bank_target','economy.bank_threshold','economy.bank_reserve','economy.bank_daily_cap','economy.balance_max_age_secs','economy.sell_enabled','economy.sell_whitelist','economy.duplicate_keep','economy.max_sells_per_run','economy.equip_enabled','economy.cooldown_secs'],
  'gems.gem_gate_enabled':['gems.reset_buffer_secs'],
  'gambling.strategy':['gambling.martingale_multiplier'],
  'gambling.enabled':['gambling.dry_run','gambling.game','gambling.strategy','gambling.base_bet','gambling.max_bet','gambling.stop_loss','gambling.cooldown_secs','gambling.martingale_multiplier','gambling.take_profit','gambling.daily_loss_limit'],
  'economy.bank_enabled':['economy.bank_target','economy.bank_threshold','economy.bank_reserve','economy.bank_daily_cap'],
  'economy.sell_enabled':['economy.sell_whitelist','economy.duplicate_keep','economy.max_sells_per_run'],
    'captcha.panel_enabled':['captcha.panel_expire_secs','captcha.remind_secs'],
  'level.presence_enabled':['level.presence_text','level.presence_rotate_secs'],
  'dashboard.enabled':['dashboard.host','dashboard.port','dashboard.admin_ips','dashboard.refresh_secs'],
  'events.crate_open_enabled':['events.crune_marker'],
  'custom_commands.enabled':['custom_commands.dry_run','custom_commands.shuffle_extra','custom_commands.max_per_cycle','custom_commands.entries'],
  'boss.enabled':['boss.join_chance_percent','boss.tickets','boss.channel_id'],
  'giveaway.enabled':['giveaway.channel_ids','giveaway.click_delay_ms','giveaway.history_scan_limit'],
  'pray.enabled':['pray.target_id','pray.channel_id','pray.owner_id','pray.gap_secs','pray.long_nap_every_secs','pray.long_nap_secs','pray.start_count','pray.halt_exempt_ids'],
  'level.enabled':['level.min_gap_secs','level.jitter_secs','level.max_lines','level.target_level','level.presence_enabled','level.presence_text','level.presence_rotate_secs']
};
function setControlDisabled(el, off){
  if(!el) return;
  if(el._pairLow){ el._pairLow.disabled=off; el._pairHigh.disabled=off; return; }
  if(el.tagName==='INPUT'||el.tagName==='SELECT'||el.tagName==='TEXTAREA') el.disabled=off;
}
function applyDependents(){
  const offMasters=new Set();
  Object.keys(DEPENDENTS).forEach(master=>{
    const el=controls[master];
    if(!el) return;
    if(el.tagName==='INPUT' && !el.checked) offMasters.add(master);
    else if(el.tagName==='SELECT'){
      if(master==='gambling.strategy' && el.value!=='martingale') offMasters.add(master);
    }
  });
  const runEl=controls['humanizer.run_minutes'];
  if(runEl && runEl.tagName==='INPUT' && Number(runEl.value)===0) offMasters.add('humanizer.run_minutes');
  const deps=new Set();
  Object.keys(DEPENDENTS).forEach(mKey=>DEPENDENTS[mKey].forEach(d=>deps.add(d)));
  ['humanizer.pause_minutes','humanizer.pause_jitter_percent'].forEach(d=>deps.add(d));
  deps.forEach(dep=>{
    let off=false;
    Object.keys(DEPENDENTS).forEach(mKey=>{
      if(DEPENDENTS[mKey].indexOf(dep)>=0 && offMasters.has(mKey)) off=true;
    });
    if((dep==='humanizer.pause_minutes'||dep==='humanizer.pause_jitter_percent') && offMasters.has('humanizer.run_minutes')) off=true;
    const row=document.querySelector('.config-field[data-field="'+dep.replace(/"/g,'')+'"]');
    if(row){
      row.classList.toggle('dependent-off', off);
    }
    const f=fieldByPath[dep];
    if(f && f.read_only) return;
    setControlDisabled(controls[dep], off);
  });
  Object.keys(DEPENDENTS).forEach(master=>{
    const el=controls[master];
    if(!el || el._depBound) return;
    el._depBound=true;
    el.addEventListener('change',()=>applyDependents());
  });
  if(runEl && !runEl._depBound){
    runEl._depBound=true;
    runEl.addEventListener('input',()=>applyDependents());
  }
  document.querySelectorAll('[data-link-for]').forEach(row=>{
    const master=SECTION_MASTER[row.dataset.linkFor]||'';
    const mEl=master?controls[master]:null;
    const offMaster=mEl && ((mEl.tagName==='INPUT' && !mEl.checked) || (mEl.tagName==='SELECT' && mEl.value==='off'));
    const helpEl=row.querySelector('.config-help');
    if(helpEl){
      if(!helpEl.dataset.base) helpEl.dataset.base=helpEl.textContent;
      helpEl.textContent=helpEl.dataset.base;
    }
    const linkEl=row.querySelector('a');
    if(linkEl){
      if(!linkEl.dataset.base) linkEl.dataset.base=linkEl.textContent;
      const mf=master?fieldByPath[master]:null;
      const mlabel=mf && mf.label ? String(mf.label) : '';
      linkEl.textContent=offMaster && mlabel ? linkEl.dataset.base+' (off)' : linkEl.dataset.base;
    }
  });
}
function renderForm(){
  if(activeSection==='Themes' && !searchTerm && $('#config-themes')){ showThemes(true); return; }
  showThemes(false);
  const form=$('#config-form');
  const list=searchTerm ? schema.filter(matches) : schema.filter(f=>f.section===activeSection);
  if(!list.length){
    form.innerHTML='<div id="config-empty">No setting matches <b>'+esc(searchTerm)+'</b>.</div>';
    return;
  }
  form.innerHTML=sectionNames(list).map(sec=>{
    const fields=list.filter(f=>f.section===sec);
    const desc=SECTION_DESC[sec]||'';
    return '<section class="config-section" data-section="'+esc(sec)+'">'
      + '<div class="section-head"><div><h2 class="section-title">'+ic(secIcon(sec))+esc(secLabel(sec))+'</h2>'
      + (desc?'<p class="section-desc">'+esc(desc).replace('General &gt; Timezone','<a href="/config?section=General">General &gt; Timezone</a>')+'</p>':'')+'</div>'
      + '<span class="section-count">'+fields.length+' setting'+(fields.length===1?'':'s')+'</span></div>'
      + '<div class="config-fields">'+rowsHtml(sec,fields)+'</div></section>';
  }).join('');
  let tzOpts='';
  try{ tzOpts=(Intl.supportedValuesOf('timeZone')||[]).map(z=>'<option value="'+esc(z)+'">').join(''); }catch(e){}
  if(!tzOpts) tzOpts=['UTC','Europe/London','Europe/Amsterdam','Europe/Berlin','America/New_York','America/Chicago','America/Denver','America/Los_Angeles','Asia/Tokyo','Asia/Shanghai','Asia/Kolkata','Australia/Sydney'].map(z=>'<option value="'+z+'">').join('');
  form.innerHTML += '<datalist id="cfg-tz-list">' + tzOpts + '</datalist>';
  form.querySelectorAll('.config-control').forEach(host=>{
    const el=controls[host.dataset.path];
    if(!el) return;
    el.id='cfg-'+String(host.dataset.path).replace(/[^A-Za-z0-9_]/g,'_');
    host.appendChild(el);
    const label=form.querySelector('.config-label[data-path="'+host.dataset.path+'"]');
    if(label && el._pairLow){ el._pairLow.id=el.id+'-low'; label.htmlFor=el._pairLow.id; }
    else if(label && (el.tagName==='INPUT'||el.tagName==='SELECT'||el.tagName==='TEXTAREA')) label.htmlFor=el.id;
    if(el.tagName==='INPUT' && el.type==='checkbox') host.setAttribute('data-state', el.checked?'On':'Off');
  });
  applyDependents();
  if(window.refreshIcons) window.refreshIcons();
}
function showSection(sec){
  activeSection=sec;
  lastSection=sec;
  if(sec==='Themes'){
    searchTerm='';
    const searchEl=$('#config-search'); if(searchEl) searchEl.value='';
    window.scrollTo({top:0});
    try{
      const u=new URL(window.location.href);
      u.searchParams.set('section',sec);
      history.replaceState(null,'',u);
    }catch(e){}
    renderSidebar(); showThemes(true);
    const themesBtn=document.querySelector('.section-btn[data-section="Themes"]');
    if(themesBtn && themesBtn.getClientRects().length) themesBtn.focus({preventScroll:true});
    return;
  }
  openGroups[groupOf(sec)]=true;
  searchTerm='';
  $('#config-search').value='';
  window.scrollTo({top:0});
  try{
    const u=new URL(window.location.href);
    u.searchParams.set('section',sec);
    history.replaceState(null,'',u);
  }catch(e){}
  renderSidebar(); renderForm();
  const activeBtn=document.querySelector('.section-btn[data-section="'+sec+'"]');
  if(activeBtn && activeBtn.getClientRects().length) activeBtn.focus({preventScroll:true});
}
function markDirty(path, on){
  if(path && on){
    const field=fieldByPath[path];
    if(field){
      try{
        if(sameValue(readControl(field), valueAt(path))) on=false;
      }catch(e){}
    }
  }
  if(path){
    if(on) dirtyPaths[path]=1; else delete dirtyPaths[path];
    const field=document.querySelector('.config-field[data-field="'+path.replace(/"/g,'')+'"]');
    if(field){ field.classList.toggle('dirty', !!on); }
  }
  const count=Object.keys(dirtyPaths).length;
  const el=$('#config-dirty');
  el.textContent=count ? (count+' unsaved change'+(count===1?'':'s')) : 'No unsaved changes';
  el.className='dirty-count'+(count?' dirty':'');
  const saveBtn=$('#btn-config-save');
  saveBtn.disabled=!count;
  document.querySelectorAll('#config-sections .section-btn').forEach(btn=>{
    const secName=btn.dataset.section;
    const dot=btn.querySelector('.dirty-dot');
    const dirtyHere=Object.keys(dirtyPaths).some(p2=>{ const f2=fieldByPath[p2]; return f2 && f2.section===secName; });
    if(dirtyHere && !dot){ const d=document.createElement('span'); d.className='dirty-dot'; d.title='Unsaved changes'; btn.appendChild(d); }
    else if(!dirtyHere && dot){ dot.remove(); }
  });
}
async function load(){
  const r=await fetch('/api/config',{headers:{'Cache-Control':'no-cache'}});
  if(!r.ok){ const err=new Error('HTTP '+r.status); err.status=r.status; throw err; }
  const d=await r.json();
  values=d.values||{}; schema=d.schema||[];
  sections=sectionNames(schema);
  fieldByPath={}; schema.forEach(f=>{ fieldByPath[f.path]=f; });
  const want=String(new URLSearchParams(window.location.search).get('section')||'').trim();
  if(sections.indexOf(want)>=0) activeSection=want;
  else if(sections.indexOf(activeSection)<0) activeSection=sections[0]||null;
  dirtyPaths={};
  Object.keys(controls).forEach(k=>delete controls[k]);
  schema.forEach(f=>makeControl(f));
  markDirty(null,false);
  renderSidebar(); renderForm();
  if(want==='Themes') showSection('Themes');
}
function readControl(f){
  const el=controls[f.path], t=f.type;
  if(!el) return valueAt(f.path);
  if(t==='bool') return el.checked;
  if(t==='int'||t==='float'){
    if(el.value==='') throw new Error((f.label||f.path)+': enter a number');
    const n=Number(el.value);
    if(!Number.isFinite(n)) throw new Error((f.label||f.path)+': invalid number');
    if(f.min!==undefined && n<f.min) throw new Error((f.label||f.path)+': minimum is '+f.min);
    if(f.max!==undefined && n>f.max) throw new Error((f.label||f.path)+': maximum is '+f.max);
    return n;
  }
  if(f.editor && f.editor.indexOf('link:')===0) return valueAt(f.path);
  if(t==='pair_int'||t==='pair_float'){
    const nums=[el._pairLow,el._pairHigh].map(inp=>{
      if(!inp || inp.value==='') throw new Error((f.label||f.path)+': enter both values');
      const n=Number(inp.value);
      if(!Number.isFinite(n)) throw new Error((f.label||f.path)+': invalid number');
      return t==='pair_int'?Math.trunc(n):n;
    });
    if(nums[0]>nums[1]) throw new Error((f.label||f.path)+': the first value must not exceed the second');
    return nums;
  }
  if(t==='str_list'){
    return el.value.split(',').map(s=>s.trim()).filter(s=>s.length>0);
  }
  if(t==='extras'){
    const out=[];
    el.value.split('\n').forEach(line=>{
      const s=line.trim();
      if(!s) return;
      const cut=s.lastIndexOf(',');
      if(cut<0) throw new Error((f.label||f.path)+': each line needs a command and a chance like "w zoo, 0.03"');
      const cmd=s.slice(0,cut).trim();
      const prob=Number(s.slice(cut+1).trim());
      if(!cmd || !Number.isFinite(prob)) throw new Error((f.label||f.path)+': each line needs a command and a chance like "w zoo, 0.03"');
      out.push([cmd,prob]);
    });
    return out;
  }
  if(t==='int_list'){
    const parts=el.value.split(/[\s,]+/).filter(s=>s.length>0);
    const out=[];
    for(const s of parts){
      const n=Number(s);
      if(!Number.isFinite(n) || Math.trunc(n)!==n) throw new Error((f.label||f.path)+': enter whole numbers separated by commas');
      out.push(n);
    }
    return out;
  }
  if(JSON_TYPES.indexOf(t)>=0){
    try{ return JSON.parse(el.value); }
    catch(e){ throw new Error((f.label||f.path)+': invalid value'); }
  }
  return el.value;
}
function sameValue(a, b){
  if(a === b) return true;
  if(a == null || b == null) return false;
  try{ return JSON.stringify(a) === JSON.stringify(b); }
  catch(e){ return false; }
}
async function postJSON(path, body){
  const r=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  const d=await r.json().catch(()=>({}));
  if(!r.ok){ const err=new Error(d.error||'Settings could not be saved.'); err.status=r.status; throw err; }
  return d;
}
let saveChain=Promise.resolve();
async function saveOnce(){
  const patch={};
  try{
    schema.forEach(f=>{
      if(f.read_only) return;
      const next=readControl(f);
      if(!sameValue(next, valueAt(f.path))) patch[f.path]=next;
    });
  }
  catch(e){ feedback(e.message,true); return; }
  const risky=Object.keys(patch).filter(pk=>['dashboard.host','dashboard.port','dashboard.enabled'].indexOf(pk)>=0);
  if(risky.length){
    const riskyMsg='Saving these settings can lock you out of the dashboard after the next restart: '+risky.map(pk=>(fieldByPath[pk]||{}).label||pk).join(', ')+'. Save anyway?';
    const confirmed=await window.confirmDialog(riskyMsg,'Save anyway');
    if(!confirmed){ feedback('Save cancelled',true); return; }
  }
  if(!Object.keys(patch).length){ feedback('Saved; no changes',false); markDirty(null,false); return; }
  try{
    const d=await postJSON('/api/config',{patch:patch});
    const n=(d.changed||[]).length;
    // Merge the saved values into the local baseline instead of reloading.
    // A reload would rebuild every control and discard an edit the user made
    // while the request was in flight.
    Object.keys(patch).forEach(p=>{
      const ack=(d.values && Object.prototype.hasOwnProperty.call(d.values,p)) ? d.values[p] : patch[p];
      setValueAt(p, ack);
      const field=fieldByPath[p];
      let current=ack;
      if(field){
        try{ current=readControl(field); }catch(e){ current=ack; }
      }
      if(sameValue(current, ack)) markDirty(p,false);
    });
    renderSidebar();
    feedback(n?('Saved '+n+' setting'+(n===1?'':'s')):'Saved; no changes',false);
  }catch(e){ feedback(e.message,true); }
}
function save(){
  // Queue saves so commits land in submission order.  A second click must not
  // let an older in-flight patch overwrite the value the user just typed.
  saveChain=saveChain.then(saveOnce,saveOnce);
  return saveChain;
}
async function reset(){
  const resetMsg='Reset every setting to its default?';
  if(!(await window.confirmDialog(resetMsg,'Reset all defaults'))) return;
  try{
    await postJSON('/api/config/reset',{});
    feedback('Defaults restored',false); await load();
  }catch(e){ feedback(e.message,true); }
}
document.addEventListener('DOMContentLoaded',()=>{
  if(window.refreshIcons) window.refreshIcons();
  const themesPanel=$('#config-themes');
  if(themesPanel){
    themesPanel.addEventListener('click',e=>{
      const b=e.target.closest('[data-theme-apply]');
      if(!b) return;
      applyTheme(b.dataset.themeApply);
      if(window.toast) window.toast('Theme applied. It saves in this browser.');
    });
    themesPanel.addEventListener('keydown',e=>{
      if(e.key!=='Enter' && e.key!==' ') return;
      const b=e.target.closest('[data-theme-apply]');
      if(!b) return;
      e.preventDefault();
      applyTheme(b.dataset.themeApply);
    });
    applyTheme(currentTheme());
  }
  $('#btn-config-save').addEventListener('click',save);
  window.addEventListener('beforeunload',e=>{
    if(Object.keys(dirtyPaths).length){ e.preventDefault(); e.returnValue=''; }
  });
  $('#btn-config-reset').addEventListener('click',reset);
  if(window.matchMedia && window.matchMedia('(hover: none)').matches) $('#config-search').placeholder='Search settings';
  $('#config-search').addEventListener('input',e=>{
    searchTerm=e.target.value.trim().toLowerCase();
    activeSection=searchTerm ? null : ((lastSection && sections.indexOf(lastSection)>=0) ? lastSection : (sections[0]||null));
    window.scrollTo({top:0});
    renderSidebar(); renderForm();
  });
  $('#config-sections').addEventListener('click',e=>{
    const grp=e.target.closest('.nav-group-toggle');
    if(grp){
      const gname=grp.dataset.group;
      openGroups[gname]=!grp.classList.contains('open');
      renderSidebar();
      const tgl=document.querySelector('.nav-group-toggle[data-group="'+gname+'"]');
      if(tgl) tgl.focus({preventScroll:true});
      return;
    }
    const btn=e.target.closest('.section-btn');
    if(btn) showSection(btn.dataset.section);
  });
  const sectionSelect=$('#config-section-select');
  if(sectionSelect) sectionSelect.addEventListener('change',e=>{
    if(e.target.value) showSection(e.target.value);
  });
  document.addEventListener('keydown',e=>{
    if((e.ctrlKey||e.metaKey) && e.key.toLowerCase()==='s'){ e.preventDefault(); save(); }
    const active=document.activeElement;
    const tag=active && active.tagName;
    const typing=tag==='INPUT'||tag==='TEXTAREA'||tag==='SELECT'||!!(active && active.isContentEditable);
    if(e.key==='/' && !typing){ e.preventDefault(); $('#config-search').focus(); }
  });
  load().catch(e=>feedback(e.status===403?'Settings need the admin unlock. Refresh after unlocking.':'Could not load settings. Refresh the page to try again.',true));
});
})();
</script>
</body>
</html>"""
CONFIG_PAGE = (
    _CONFIG_TEMPLATE
    .replace("__BASE_CSS__", PAGE_CSS)
    .replace("__FOOTER__", webui.shell.FOOTER_HTML)
    .replace("__HELPERS__", f"<script>\n{webui.shell.HELPERS_JS}\n</script>")
)




class DashboardServer:
    """The dashboard site. It serves before Discord login.

    ``bot`` is optional. ``start()`` binds the port and installs every
    ``webui`` page. ``attach_bot()`` connects the site to a running client
    later, so one app serves the setup page and the dashboard.
    """

    def __init__(
        self,
        bot: commands.Bot | None = None,
        *,
        require_setup: bool = True,
    ) -> None:
        self.bot = bot
        self.require_setup = require_setup
        self._runner: aiohttp.web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        self._task: asyncio.Task[None] | None = None
        self._restart_task: asyncio.Task[None] | None = None
        self._shutdown_task: asyncio.Task[None] | None = None
        self._admin_until: dict[str, float] = {}
        self._unlock_failures: dict[str, list[float]] = {}
        self._password_mark: str | None = None
        self._channel: object | None = None
        self._overview_cache: dict | None = None
        self._overview_cache_at: float = 0.0
        self._sync_password()

    @property
    def bot_online(self) -> bool:
        """True when a client is attached and ready."""
        bot = self.bot
        if bot is None:
            return False
        try:
            return bool(bot.is_ready())
        except Exception:
            return False

    @property
    def configured(self) -> bool:
        """True when a real token and channel are stored."""
        return setup_checks.is_configured()

    async def start(self) -> None:
        """Bind the port once. A second call is a no-op."""
        if self._runner is not None:
            return
        await self._run_server()
        log.info(
            "dashboard: server starting on %s:%d",
            DASHBOARD_BIND_HOST,
            DASHBOARD_PORT,
        )

    async def attach_bot(self, bot: commands.Bot) -> None:
        """Attach the client that the pages read from, and resolve the channel."""
        self.bot = bot
        channel_id = int(
            os.getenv("CHANNEL_ID") or config.get("general.channel_id") or 0
        )
        channel = None
        if channel_id:
            channel = bot.get_channel(channel_id)
            if channel is None:
                try:
                    channel = await bot.fetch_channel(channel_id)
                except Exception:
                    log.warning(
                        "dashboard: cannot resolve channel %s",
                        channel_id,
                        exc_info=True,
                    )
        self._channel = channel

    async def stop(self) -> None:
        if self._site:
            await self._site.stop()
            self._site = None
        if self._runner:
            await self._runner.cleanup()
            self._runner = None
        if self._task and not self._task.done():
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        log.info("dashboard: server stopped")


    async def _run_server(self) -> None:
        app = web.Application()
        app.router.add_get("/", self.handle_index)
        app.router.add_get("/config", self.handle_config)
        app.router.add_get("/p/{slug}", self.handle_page)
        app.router.add_get("/api/nav", self.handle_nav_json)
        app.router.add_get("/api/status", self.handle_status_json)
        app.router.add_get("/api/overview/accounts", self.handle_overview_accounts)
        app.router.add_get(
            "/api/overview/accounts/{name}", self.handle_overview_account
        )
        app.router.add_get("/api/config", self.handle_config_json)
        app.router.add_post("/api/config", self.handle_config_patch)
        app.router.add_post("/api/config/reset", self.handle_config_reset)
        app.router.add_post("/api/captcha/answer", self.handle_captcha_answer)
        app.router.add_post("/api/captcha/resume", self.handle_captcha_resume)
        app.router.add_get("/api/admin/state", self.handle_admin_state)
        app.router.add_post("/api/admin/unlock", self.handle_admin_unlock)
        app.router.add_post("/api/admin/lock", self.handle_admin_lock)
        app.router.add_post("/api/admin/restart", self.handle_admin_restart)
        app.router.add_post(
            "/api/admin/process-restart", self.handle_admin_process_restart
        )
        app.router.add_post("/api/admin/stop", self.handle_admin_stop)
        app.router.add_post("/api/admin/pause", self.handle_admin_pause)
        app.router.add_post("/api/admin/action", self.handle_admin_action)
        app.router.add_post("/api/admin/command", self.handle_admin_command)
        app.router.add_get("/favicon.ico", self.handle_favicon)
        app.router.add_get("/brand.png", self.handle_brand)
        app.router.add_get("/assets/{path:.+}", self.handle_asset)

        webui.set_base_css(PAGE_CSS)
        app[_DASHBOARD_APP_KEY] = self
        app.middlewares.append(_admin_middleware)
        app.middlewares.append(_security_headers_middleware)
        app.middlewares.append(_host_middleware)
        app.middlewares.append(_csrf_middleware)
        webui.install(app, self)
        webui.auth.install(app, self)

        app.router.add_route("*", "/{path:.+}", self.handle_not_found)

        runner = web.AppRunner(app, access_log=None)
        try:
            await runner.setup()
            site = web.TCPSite(runner, DASHBOARD_BIND_HOST, DASHBOARD_PORT)
            await site.start()
        except Exception:
            self._site = None
            with contextlib.suppress(Exception):
                await runner.cleanup()
            self._runner = None
            raise
        self._runner = runner
        self._site = site


    async def handle_index(self, request: web.Request) -> web.Response:
        if self.require_setup and not self.configured:
            raise web.HTTPFound("/welcome")
        return web.Response(
            text=_render_page(HTML_PAGE, "status", self.access_open(request)),
            content_type="text/html",
            charset="utf-8",
        )

    async def handle_config(self, request: web.Request) -> web.Response:
        if not self.access_open(request):
            return web.HTTPFound("/")
        if self.require_setup and not self.configured:
            raise web.HTTPFound("/welcome")
        return web.Response(
            text=_render_page(CONFIG_PAGE, "config", self.access_open(request)),
            content_type="text/html",
            charset="utf-8",
        )

    async def handle_page(self, request: web.Request) -> web.Response:
        """Render a registered feature page, or a 404 page with the nav."""
        slug = request.match_info.get("slug", "")
        admin_open = self.access_open(request)
        page = next(
            (item for item in webui.pages(admin_open) if item.slug == slug),
            None,
        )
        if (
            page is not None
            and page.needs_bot
            and self.require_setup
            and not self.configured
        ):
            raise web.HTTPFound("/welcome")
        status = 200
        if page is None:
            status = 404
            page = webui.Page(
                slug=slug,
                title="no such page",
                nav="not found",
                body=(
                    '<section class="card"><div class="card-label">404</div>'
                    '<p class="card-null">no such page: '
                    + html.escape(slug)
                    + "</p></section>"
                ),
            )
        return web.Response(
            text=webui.render(page, self, admin_open=admin_open),
            status=status,
            content_type="text/html",
            charset="utf-8",
        )

    async def handle_nav_json(self, request: web.Request) -> web.Response:
        """Nav items the client may see, plus the admin flag."""
        admin_open = self.access_open(request)
        items = [{"slug": "status", "nav": "Overview", "href": "/"}]
        welcome_done = bool(config.get("dashboard.welcome_done", False)) and not os.environ.get("OWOSELF_FORCE_SETUP")
        for page in webui.pages(admin_open):
            if page.nav_hidden:
                continue
            if page.slug == "welcome" and welcome_done:
                continue
            items.append(
                {"slug": page.slug, "nav": page.nav, "href": f"/p/{page.slug}"}
            )
        if admin_open:
            items.append({"slug": "config", "nav": "Settings", "href": "/config"})
        return web.json_response({"items": items, "admin_open": admin_open})

    async def handle_config_json(self, request: web.Request) -> web.Response:
        """Config values and field metadata.  No secret is stored here.

        This carries the admin allowlist and the save route, so it needs the
        same gate as the feature routes.
        """
        denied = self._require_admin(request)
        if denied:
            return denied
        return web.json_response({"values": config.snapshot(), "schema": config.schema()})

    async def handle_config_patch(self, request: web.Request) -> web.Response:
        denied = self._require_admin(request)
        if denied:
            return denied
        try:
            data = await request.json()
        except Exception:
            data = {}
        patch = data.get("patch") if isinstance(data, dict) else None
        try:
            changed = config.apply_patch(patch)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        if changed:
            await shared_state.add_event(
                shared_state.EventKind.SYSTEM,
                f"\u2699\uFE0F Admin: config changed ({len(changed)} setting(s))",
                shared_state.EventPriority.WARN,
                {"changed": changed},
            )
        values = {}
        if isinstance(patch, dict):
            values = {path: config.get(path) for path in patch}
        return web.json_response({"ok": True, "changed": changed, "values": values})

    async def handle_config_reset(self, request: web.Request) -> web.Response:
        denied = self._require_admin(request)
        if denied:
            return denied
        config.reset_defaults()
        await shared_state.add_event(
            shared_state.EventKind.SYSTEM,
            "\u2699\uFE0F Admin: config reset to defaults",
            shared_state.EventPriority.WARN,
        )
        return web.json_response({"ok": True})


    def _captcha_handler(self, name: str):
        """Resolve a captcha control from the bot, or from main lazily."""
        handler = getattr(self.bot, name, None)
        if callable(handler):
            return handler
        try:
            import main
        except Exception:
            return None
        fallback = getattr(main, name, None)
        return fallback if callable(fallback) else None

    async def handle_captcha_answer(self, request: web.Request) -> web.Response:
        denied = self._require_admin(request)
        if denied:
            return denied
        try:
            data = await request.json()
        except Exception:
            data = {}
        answer = (data.get("answer") or "").strip() if isinstance(data, dict) else ""
        if not answer:
            return web.json_response({"error": "answer required"}, status=400)
        handler = self._captcha_handler("submit_captcha_answer")
        if handler is None:
            return web.json_response({"error": "captcha control unavailable"}, status=503)
        try:
            result = handler(answer)
            if inspect.isawaitable(result):
                result = await result
        except Exception:
            log.warning("captcha answer failed", exc_info=True)
            return web.json_response({"error": "captcha answer failed"}, status=500)
        if isinstance(result, dict) and result.get("ok") is False:
            return web.json_response(
                {"error": result.get("message") or result.get("detail") or "answer rejected"},
                status=409,
            )
        message = None
        if isinstance(result, dict):
            message = result.get("message") or result.get("detail")
        return web.json_response({"ok": True, "detail": message or "answer submitted"})

    async def handle_captcha_resume(self, request: web.Request) -> web.Response:
        denied = self._require_admin(request)
        if denied:
            return denied
        handler = self._captcha_handler("resume_captcha")
        if handler is None:
            return web.json_response({"error": "captcha control unavailable"}, status=503)
        try:
            data = await request.json()
        except Exception:
            data = {}
        force = bool(data.get("force")) if isinstance(data, dict) else False
        try:
            try:
                result = handler(force=force)
            except TypeError:
                result = handler()
            if inspect.isawaitable(result):
                result = await result
        except Exception:
            log.warning("captcha resume failed", exc_info=True)
            return web.json_response({"error": "captcha resume failed"}, status=500)
        if isinstance(result, dict) and result.get("ok") is False:
            return web.json_response(
                {"error": result.get("message") or "captcha is not verified"},
                status=409,
            )
        return web.json_response({"ok": True, "detail": "resume requested"})

    def _required_gems(self) -> list[int]:
        """Return the configured required gem numbers."""
        try:
            raw = config.get("gems.numbers") or [1, 3, 4]
        except Exception:
            return [1, 3, 4]
        numbers: list[int] = []
        for item in raw if isinstance(raw, (list, tuple, set)) else []:
            if isinstance(item, bool):
                continue
            try:
                number = int(item)
            except (TypeError, ValueError):
                continue
            if 1 <= number <= 9 and number not in numbers:
                numbers.append(number)
        return sorted(numbers) or [1, 3, 4]

    async def _local_snapshot(self) -> dict:
        """Return this process snapshot with the required gems set."""
        snap = await shared_state.get_snapshot()
        snap["configured"] = self.configured
        snap["first_run"] = not self.configured
        snap["bot_online"] = self.bot_online
        snap["required_gems"] = self._required_gems()
        snap["gem_estimate"] = multiaccount.estimate_hunts(snap)
        return snap

    async def _fetch_status(self, session, port: int) -> dict | None:
        """Fetch one child status snapshot. Return None on any fault."""
        try:
            port = int(port)
        except (TypeError, ValueError):
            return None
        if not 1024 <= port <= 65535 or port == DASHBOARD_PORT:
            return None
        try:
            async with session.get(f"http://127.0.0.1:{port}/api/status") as resp:
                if resp.status != 200:
                    return None
                data = await resp.json()
        except Exception:
            return None
        return data if isinstance(data, dict) else None

    def _supervisor_rows(self) -> dict:
        """Return supervisor running state by account name, best effort."""
        getter = getattr(self.bot, "get_cog", None)
        if not callable(getter):
            return {}
        try:
            cog = getter("Accounts")
            rows = cog.status() if cog is not None else []
        except Exception:
            return {}
        if not isinstance(rows, list):
            return {}
        out: dict = {}
        for row in rows:
            if isinstance(row, dict) and row.get("name"):
                out[str(row["name"])] = row
        return out

    async def _collect_accounts(self, force: bool = False) -> dict:
        """Build lean rows for this account and every profile account."""
        now = time.time()
        if (
            not force
            and self._overview_cache is not None
            and now - self._overview_cache_at < 3.0
        ):
            return self._overview_cache
        me = multiaccount.self_name()
        profiles = account.load()
        by_name = {p.name: p for p in profiles}
        local = await self._local_snapshot()
        supervisor = self._supervisor_rows()
        rows: list[dict] = [{
            "name": me,
            "note": getattr(by_name.get(me), "note", "") or "",
            "enabled": True,
            "is_self": True,
            "online": True,
            "running": True,
            "pid": None,
            "exit_code": None,
            "dashboard_port": DASHBOARD_PORT,
            "lean": multiaccount.lean_from_snapshot(local, now),
        }]
        peers = [
            p for p in profiles
            if p.name != me and int(getattr(p, "dashboard_port", 0) or 0) != DASHBOARD_PORT
        ]
        fetched: dict[str, dict | None] = {}
        if peers:
            timeout = aiohttp.ClientTimeout(total=1.5)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                results = await asyncio.gather(
                    *(self._fetch_status(session, p.dashboard_port) for p in peers)
                )
            fetched = {p.name: snap for p, snap in zip(peers, results, strict=True)}
        for profile in peers:
            snap = fetched.get(profile.name)
            sup = supervisor.get(profile.name) or {}
            rows.append({
                "name": profile.name,
                "note": profile.note or "",
                "enabled": bool(profile.enabled),
                "is_self": False,
                "online": snap is not None,
                "running": bool(sup.get("running")) if sup else snap is not None,
                "pid": sup.get("pid"),
                "exit_code": sup.get("exit_code"),
                "dashboard_port": profile.dashboard_port,
                "lean": multiaccount.lean_from_snapshot(snap, now),
            })
        multiaccount.enrich_rows(rows)
        payload = {
            "accounts": rows,
            "summary": multiaccount.summarize(rows),
            "self_name": me,
            "generated_at": now,
        }
        self._overview_cache = payload
        self._overview_cache_at = now
        return payload

    async def handle_overview_accounts(
        self, request: web.Request
    ) -> web.Response:
        """Return lean live rows and combined figures for all accounts."""
        force = request.query.get("fresh") in ("1", "true")
        payload = await self._collect_accounts(force=force)
        return web.json_response(payload)

    async def handle_overview_account(
        self, request: web.Request
    ) -> web.Response:
        """Return the full snapshot for one named account."""
        me = multiaccount.self_name()
        wanted = multiaccount.clean_account(request.match_info.get("name", ""))
        if wanted in ("", "self") or wanted == me:
            snap = await self._local_snapshot()
            if not self.access_open(request):
                snap.pop("captcha_image_url", None)
            return web.json_response(snap)
        profile = next(
            (p for p in account.load() if p.name == wanted), None
        )
        if profile is None:
            return web.json_response(
                {"error": "unknown account"}, status=404
            )
        timeout = aiohttp.ClientTimeout(total=2.0)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            snap = await self._fetch_status(session, profile.dashboard_port)
        if snap is None:
            return web.json_response(
                {"error": "account offline", "account": wanted}, status=503
            )
        if not isinstance(snap.get("required_gems"), list):
            snap["required_gems"] = self._required_gems()
        if not isinstance(snap.get("gem_estimate"), dict):
            snap["gem_estimate"] = multiaccount.estimate_hunts(snap)
        if not self.access_open(request):
            snap.pop("captcha_image_url", None)
        return web.json_response(snap)

    async def handle_status_json(self, request: web.Request) -> web.Response:
        snap = await self._local_snapshot()
        if not self.access_open(request):
            snap.pop("captcha_image_url", None)
        snap.pop("_timestamp", None)
        serialized = json.dumps(snap, default=str, separators=(",", ":"))
        etag = hashlib.sha1(serialized.encode()).hexdigest()
        now = time.time()
        stamp = f"{now:.3f}"
        if_none = request.headers.get("If-None-Match")
        if if_none and if_none == etag:
            return web.Response(
                status=304,
                headers={
                    "ETag": etag,
                    "Cache-Control": "no-cache",
                    "X-Snapshot-Timestamp": stamp,
                },
            )
        if serialized == "{}":
            body = '{"_timestamp":' + repr(now) + "}"
        else:
            body = serialized[:-1] + ',"_timestamp":' + repr(now) + "}"
        return web.Response(
            text=body,
            content_type="application/json",
            charset="utf-8",
            headers={
                "ETag": etag,
                "Cache-Control": "no-cache",
                "X-Snapshot-Timestamp": stamp,
            },
        )

    async def handle_favicon(self, request: web.Request) -> web.Response:
        logo = Path(__file__).resolve().parent.parent / "imgs" / "logo.png"
        if logo.is_file():
            return web.Response(body=logo.read_bytes(), content_type="image/png")
        return web.Response(status=204)

    async def handle_brand(self, request: web.Request) -> web.Response:
        resp = await self.handle_favicon(request)
        if resp.status == 200:
            resp.headers["Cache-Control"] = "public, max-age=86400"
        return resp

    async def handle_asset(self, request: web.Request) -> web.StreamResponse:
        """Serve one file under ``webui/assets`` and nothing outside it."""
        rel = request.match_info.get("path", "")
        root = ASSETS_DIR.resolve()
        try:
            target = (root / rel).resolve()
        except (OSError, RuntimeError, ValueError):
            raise web.HTTPNotFound() from None
        if root != target and root not in target.parents:
            raise web.HTTPNotFound()
        if not target.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(
            target, headers={"Cache-Control": "public, max-age=86400"}
        )

    async def handle_not_found(self, request: web.Request) -> web.Response:
        return web.Response(
            text=json.dumps({"error": "not found"}),
            status=404,
            content_type="application/json",
            charset="utf-8",
        )


    def _admin_ips(self) -> list[str]:
        """Allowlisted IPs from config.json or the DASHBOARD_ADMIN_IPS env override."""
        raw = os.getenv("DASHBOARD_ADMIN_IPS", "")
        if not raw.strip():
            raw = str(config.get("dashboard.admin_ips", "") or "")
        return [ip.strip() for ip in raw.split(",") if ip.strip()]

    def _admin_allowed(self, request: web.Request) -> bool:
        """True iff the client's peer IP is allowlisted.  Empty list = disabled."""
        allowed = self._admin_ips()
        if not allowed:
            return False
        return request.remote in allowed

    def _sync_password(self) -> None:
        """Drop every admin unlock when the dashboard password changes.

        ``webui.auth`` ends the login sessions on a password change.  The
        per-IP combo unlock is a separate store, so it ends here as well.
        """
        try:
            current = webui.auth._password()
        except Exception:
            return
        mark = (
            hashlib.sha1(current.encode("utf-8", "replace")).hexdigest()
            if current
            else ""
        )
        if self._password_mark is None:
            self._password_mark = mark
            return
        if mark != self._password_mark:
            self._password_mark = mark
            if self._admin_until:
                self._admin_until.clear()
                log.info("dashboard: password changed, admin unlocks dropped")

    def _admin_open(self, request: web.Request) -> bool:
        """True iff this client is allowlisted and its own session is fresh."""
        self._sync_password()
        if not self._admin_allowed(request):
            return False
        ip = request.remote or ""
        until = self._admin_until.get(ip, 0.0)
        if until <= time.time():
            self._admin_until.pop(ip, None)
            return False
        return True

    def _unlock_wait(self, ip: str) -> int:
        """Seconds until ``ip`` may try the combo again, or 0 when it may now."""
        now = time.time()
        stamps = [
            stamp
            for stamp in self._unlock_failures.get(ip, [])
            if now - stamp < UNLOCK_WINDOW_SECS
        ]
        if not stamps:
            self._unlock_failures.pop(ip, None)
            return 0
        self._unlock_failures[ip] = stamps
        if len(stamps) < UNLOCK_MAX_FAILURES:
            return 0
        return max(1, math.ceil(UNLOCK_WINDOW_SECS - (now - stamps[0])))

    def _record_unlock_failure(self, ip: str) -> None:
        """Add one wrong-combo time for ``ip`` and drop the old ones."""
        now = time.time()
        stamps = [
            stamp
            for stamp in self._unlock_failures.get(ip, [])
            if now - stamp < UNLOCK_WINDOW_SECS
        ]
        stamps.append(now)
        self._unlock_failures[ip] = stamps

    def _require_admin(self, request: web.Request) -> web.Response | None:
        """Guard for admin actions: returns a 403 response or None when open."""
        if not self.access_open(request):
            log.warning("admin mode not unlocked for this client")
            return web.json_response({"error": "not allowed"}, status=403)
        return None

    def _is_local(self, request: web.Request) -> bool:
        """True for a client on the machine that runs the bot."""
        remote = request.remote
        if remote in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
            return True
        transport = getattr(request, "transport", None)
        if transport is None or not remote:
            return False
        try:
            sockname = transport.get_extra_info("sockname") or ()
            return bool(sockname) and str(remote) == str(sockname[0])
        except Exception:
            return False

    def access_open(self, request: web.Request) -> bool:
        """True when this client may read and change settings.

        Three ways in, strongest first:
        1. the admin combo, from an allowlisted IP;
        2. a valid dashboard login.  The password is the admin credential, so
           a logged-in client may use every route, the admin ones included;
        3. a client on this machine, when no password is set and
           ``dashboard.local_full_access`` is on (the default).
        """
        if self._admin_open(request):
            return True
        if webui.auth.request_authenticated(request):
            return True
        if webui.auth.gate_enabled():
            try:
                local_bypass = bool(config.get("dashboard.auth_local_bypass", True))
            except Exception:
                local_bypass = True
            return local_bypass and self._is_local(request)
        try:
            local_full = bool(config.get("dashboard.local_full_access", True))
        except Exception:
            local_full = True
        return local_full and self._is_local(request)

    @property
    def nav_admin_open(self) -> bool:
        """Admin state for nav visibility when a render call has no request."""
        self._sync_password()
        now = time.time()
        return any(until > now for until in self._admin_until.values())

    def guard(
        self,
        handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
    ) -> Callable[[web.Request], Awaitable[web.StreamResponse]]:
        """Wrap a route handler with the admin gate.

        This is the single gate for feature routes: it returns the 403
        response when admin mode is closed, else it awaits the handler.
        """

        async def guarded(request: web.Request) -> web.StreamResponse:
            denied = self._require_admin(request)
            if denied is not None:
                return denied
            return await handler(request)

        guarded.__name__ = getattr(handler, "__name__", "guarded")
        guarded.__doc__ = getattr(handler, "__doc__", None)
        return guarded


    async def handle_admin_state(self, request: web.Request) -> web.Response:
        """Report the admin state for this client.

        A client that already holds full access, through a password session or
        through local full access, may use every admin route, so it is told
        that the panel is open.
        """
        if self.access_open(request):
            return web.json_response({"allowed": True, "unlocked": True})
        return web.json_response(
            {
                "allowed": self._admin_allowed(request),
                "unlocked": self._admin_open(request),
            }
        )

    async def handle_admin_unlock(self, request: web.Request) -> web.Response:
        ip = request.remote or ""
        if not self._admin_allowed(request):
            return web.json_response({"error": "not allowed"}, status=403)
        wait = self._unlock_wait(ip)
        if wait:
            log.warning("dashboard: unlock rate limited for %s for %ds", ip, wait)
            return web.json_response(
                {"error": f"too many attempts, retry in {wait}s"}, status=429
            )
        try:
            data = await request.json()
        except Exception:
            data = {}
        combo = data.get("combo", "")
        if not isinstance(combo, str) or not hmac.compare_digest(
            combo.encode("utf-8", "replace"),
            "|".join(ADMIN_COMBO).encode("utf-8"),
        ):
            self._record_unlock_failure(ip)
            return web.json_response({"error": "bad combo"}, status=403)
        self._unlock_failures.pop(ip, None)
        self._admin_until[ip] = time.time() + ADMIN_SESSION_SECS
        await shared_state.add_event(
            shared_state.EventKind.SYSTEM,
            "\U0001F513 Admin mode unlocked",
            shared_state.EventPriority.OK,
            {"ip": ip},
        )
        return web.json_response({"ok": True})

    async def handle_admin_lock(self, request: web.Request) -> web.Response:
        denied = self._require_admin(request)
        if denied:
            return denied
        self._admin_until.pop(request.remote or "", None)
        await shared_state.add_event(
            shared_state.EventKind.SYSTEM,
            "\U0001F512 Admin mode locked",
            shared_state.EventPriority.INFO,
        )
        return web.json_response({"ok": True})

    def _hold_response(self) -> web.Response | None:
        """Refuse an automation command while the bot is held or paused.

        ``main.send`` waits for a captcha hold to clear, so a route that calls
        it would hang.  Lifecycle routes (restart, stop, pause) skip this on
        purpose: they are the recovery path out of a stuck hold.
        """
        try:
            import main
        except Exception:
            return web.json_response(
                {"ok": False, "error": "the bot module is not available"},
                status=409,
            )
        if getattr(main, "CAPTCHA_HOLD", False):
            return web.json_response(
                {"ok": False, "error": "the bot is holding for a captcha"},
                status=409,
            )
        if getattr(main, "RUN_PAUSED", False):
            return web.json_response(
                {"ok": False, "error": "the bot is paused"}, status=409
            )
        return None

    async def handle_admin_process_restart(
        self, request: web.Request
    ) -> web.Response:
        """Restart this process, so a new secret in `.env` takes effect.

        The account children are stopped first.  Inside a container the
        process exits and the restart policy starts it again.  Elsewhere the
        process replaces itself with a fresh copy.
        """
        denied = self._require_admin(request)
        if denied:
            return denied
        log.info("dashboard: process restart requested")
        await shared_state.add_event(
            shared_state.EventKind.SYSTEM,
            "\U0001F504 Admin: restarting the process",
            shared_state.EventPriority.WARN,
        )
        self._restart_task = asyncio.create_task(self._restart_process())
        return web.json_response({"ok": True, "detail": "restarting"})

    async def handle_admin_restart(self, request: web.Request) -> web.Response:
        """Send the text ``w restart`` to the channel.

        Nothing in this repository restarts the process, so the route reports
        the send it made, not a restart it did not do.
        """
        denied = self._require_admin(request)
        if denied:
            return denied
        if self._channel is None:
            return web.json_response(
                {"ok": False, "error": "channel not found"}, status=500
            )
        log.info("dashboard: admin restart requested")
        try:
            await self._channel.send("w restart")
        except Exception:
            log.warning("admin action %r failed", "restart", exc_info=True)
            return web.json_response(
                {"ok": False, "error": "could not send the restart text"}, status=500
            )
        await shared_state.add_event(
            shared_state.EventKind.SYSTEM,
            "\U0001F504 Admin: sent \u201Cw restart\u201D",
            shared_state.EventPriority.WARN,
        )
        return web.json_response(
            {
                "ok": True,
                "detail": "sent the text \u201Cw restart\u201D; the bot process did not restart",
            }
        )

    async def handle_admin_stop(self, request: web.Request) -> web.Response:
        denied = self._require_admin(request)
        if denied:
            return denied
        log.info("dashboard: admin stop requested")
        await shared_state.add_event(
            shared_state.EventKind.SYSTEM,
            "\U0001F6D1 Admin: stopping bot",
            shared_state.EventPriority.ERROR,
        )
        self._shutdown_task = asyncio.create_task(self._shutdown_process())
        return web.json_response({"ok": True})

    async def _stop_children(self) -> None:
        """Stop the account supervisor's child processes, if it is loaded."""
        bot = self.bot
        try:
            cog = bot.get_cog("Accounts") if bot is not None else None
        except Exception:
            cog = None
        stop_all = getattr(cog, "stop_all", None)
        if callable(stop_all):
            try:
                await asyncio.wait_for(
                    asyncio.to_thread(stop_all), timeout=20
                )
            except Exception:
                log.exception("dashboard: could not stop the account children")

    async def _shutdown_process(self) -> None:
        """Stop the child accounts, close the client, then exit.

        ``os._exit`` skips ``atexit``, so the account supervisor cannot stop
        its children on its own.  Stop them here first, or they keep hunting
        after the manager is gone.
        """
        await asyncio.sleep(1)
        await self._stop_children()
        if self.bot is not None:
            try:
                await asyncio.wait_for(self.bot.close(), timeout=5)
            except Exception:
                log.debug("dashboard: client close failed", exc_info=True)
        os._exit(0)

    async def _restart_process(self) -> None:
        """Stop the children and replace the process with a fresh one."""
        await asyncio.sleep(1)
        await self._stop_children()
        if self.bot is not None:
            try:
                await asyncio.wait_for(self.bot.close(), timeout=5)
            except Exception:
                log.debug("dashboard: client close failed", exc_info=True)
        if os.path.exists("/.dockerenv"):
            os._exit(1)
        try:
            os.execv(sys.executable, [sys.executable, *sys.argv])
        except Exception:
            log.exception("dashboard: could not restart the process")
        os._exit(1)

    async def handle_admin_pause(self, request: web.Request) -> web.Response:
        denied = self._require_admin(request)
        if denied:
            return denied
        import main

        try:
            data = await request.json()
        except Exception:
            data = {}
        requested = data.get("paused") if isinstance(data, dict) else None
        if requested is None:
            requested = not getattr(main, "RUN_PAUSED", False)
        if isinstance(requested, str):
            requested = requested.strip().lower() in ("1", "true", "yes", "on")
        paused = bool(requested)
        main.RUN_PAUSED = paused
        if paused:
            await shared_state.add_event(
                shared_state.EventKind.SYSTEM,
                "\u23F8\uFE0F Admin: cycle paused",
                shared_state.EventPriority.WARN,
            )
        else:
            await shared_state.add_event(
                shared_state.EventKind.SYSTEM,
                "\u25B6\uFE0F Admin: cycle resumed",
                shared_state.EventPriority.OK,
            )
        return web.json_response({"ok": True, "paused": paused})

    async def handle_admin_action(self, request: web.Request) -> web.Response:
        denied = self._require_admin(request)
        if denied:
            return denied
        held = self._hold_response()
        if held is not None:
            return held
        try:
            data = await request.json()
        except Exception:
            data = {}
        action = (data.get("action") or "").strip()
        if action not in ("cash", "inventory", "wcl", "zoo", "lootboxes"):
            return web.json_response({"ok": False, "error": "unknown action"}, status=400)
        if self._channel is None:
            return web.json_response(
                {"ok": False, "error": "channel not found"}, status=500
            )
        try:
            from main import check_cash, check_checklist, check_inventory, zoo_sell_all

            if action == "cash":
                resp = await check_cash(self._channel)
                detail = f"cash check: {resp if resp is not None else 'no response'}"
            elif action == "inventory":
                resp = await check_inventory(self._channel)
                detail = "inventory refreshed" if resp else "inventory: no response"
            elif action == "wcl":
                await check_checklist(self._channel, self.bot)
                detail = "wcl refreshed"
            elif action == "zoo":
                await zoo_sell_all(self._channel)
                detail = "zoo sold"
            else:
                await self._channel.send("wlb all")
                detail = "sent \u201Cwlb all\u201D"
        except Exception:
            log.warning("admin action %r failed", action, exc_info=True)
            return web.json_response({"ok": False, "error": "action failed"}, status=500)
        await shared_state.add_event(
            shared_state.EventKind.SYSTEM,
            "\U0001F6E0\uFE0F Admin: " + action,
            shared_state.EventPriority.OK,
        )
        return web.json_response({"ok": True, "detail": detail})

    async def handle_admin_command(self, request: web.Request) -> web.Response:
        denied = self._require_admin(request)
        if denied:
            return denied
        held = self._hold_response()
        if held is not None:
            return held
        try:
            data = await request.json()
        except Exception:
            data = {}
        command = (data.get("command") or "").strip()
        if not command or len(command) > 200:
            return web.json_response(
                {"error": "command required (max 200 chars)"}, status=400
            )
        if self._channel is None:
            return web.json_response({"error": "channel not found"}, status=500)
        try:
            import main
        except Exception:
            main = None
        try:
            if main is not None:
                await main.send(self._channel, command)
            else:
                await self._channel.send(command)
        except Exception:
            log.warning("admin command failed", exc_info=True)
            return web.json_response(
                {"ok": False, "error": "command send failed"}, status=500
            )
        log.info("dashboard: admin command sent (%d characters)", len(command))
        return web.json_response({"ok": True})


class Dashboard(DashboardServer, commands.Cog):
    """Cog wrapper for the site. Keeps the historical ``Dashboard(bot)`` API."""

    def __init__(self, bot: commands.Bot) -> None:
        DashboardServer.__init__(self, bot, require_setup=False)

    async def cog_load(self) -> None:
        await self.attach_bot(self.bot)
        await self.start()

    async def cog_unload(self) -> None:
        await self.stop()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Dashboard(bot))
