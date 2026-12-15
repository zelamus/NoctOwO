"""webui/watchdog.py — the Watchdog page and its JSON API.

The page shows the watchdog state that ``watchdog.py`` publishes through
``shared_state``: state word, last check, stall seconds, restart count, reason
and the restart history.  It can run one check.
Settings live in Settings at /config?section=Watchdog.

Every route tolerates a missing watchdog object and a broken snapshot.  A read
fault answers 200 with the default values, never a 500.
"""

from __future__ import annotations

import inspect
import logging
from typing import Any

from aiohttp import web

import webui
from cogs import watchdog as watchdog_module  # noqa: F401  registers watchdog.* fields for Settings
from core import config, shared_state

log = logging.getLogger(__name__)

STATE_KEY = "watchdog_state"
LAST_CHECK_KEY = "watchdog_last_check"
STALL_KEY = "watchdog_stall_secs"
RESTARTS_KEY = "watchdog_restarts"
REASON_KEY = "watchdog_reason"

HISTORY_MAX = 20

SETTING_FIELDS = (
    ("enabled", "watchdog.enabled", True),
    ("stall_minutes", "watchdog.stall_minutes", 15),
    ("check_secs", "watchdog.check_secs", 75),
    ("max_restarts_per_hour", "watchdog.max_restarts_per_hour", 3),
    ("grace_secs", "watchdog.grace_secs", 180),
)


def _as_float(value: Any) -> float:
    """Return ``value`` as a float, or 0.0 when it is not a number."""
    if value is None or isinstance(value, bool):
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _as_int(value: Any) -> int:
    """Return ``value`` as an int, or 0 when it is not a number."""
    if value is None or isinstance(value, bool):
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _as_text(value: Any, limit: int = 120) -> str:
    """Return ``value`` as a short string, or an empty string."""
    try:
        text = "" if value is None else str(value)
    except Exception:
        return ""
    return text[:limit]


def _as_bool(value: Any, default: bool = False) -> bool:
    """Return ``value`` as a bool.  Strings accept the usual words."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    if value is None:
        return default
    return bool(value)


def _state_fallback() -> dict:
    """Read the five keys from the live state object when the snapshot fails."""
    getter = getattr(shared_state, "get_state_sync", None)
    if not callable(getter):
        return {}
    try:
        state = getter()
    except Exception:
        return {}
    return {
        STATE_KEY: getattr(state, STATE_KEY, None),
        LAST_CHECK_KEY: getattr(state, LAST_CHECK_KEY, None),
        STALL_KEY: getattr(state, STALL_KEY, None),
        RESTARTS_KEY: getattr(state, RESTARTS_KEY, None),
        REASON_KEY: getattr(state, REASON_KEY, None),
    }


async def _snapshot() -> dict:
    """Return the live snapshot.  Tolerate a coroutine, a fault and a non-dict."""
    getter = getattr(shared_state, "get_snapshot", None)
    if callable(getter):
        try:
            value = getter()
            if inspect.isawaitable(value):
                value = await value
            if isinstance(value, dict):
                return value
        except Exception:
            log.debug("watchdog page: snapshot failed", exc_info=True)
    return _state_fallback()


def _settings() -> dict:
    """Read every watchdog setting.  A fault falls back to the default."""
    out: dict[str, Any] = {}
    for key, path, default in SETTING_FIELDS:
        try:
            value = config.get(path, default)
        except Exception:
            value = default
        if isinstance(default, bool):
            out[key] = _as_bool(value, default)
        else:
            out[key] = _as_int(value)
    return out


def _watchdog_object(dashboard):
    """Return the live watchdog object, or None.

    The dashboard cog keeps the bot, and ``main.Bot`` starts the watchdog in
    ``on_ready`` after the cogs load.  So look on the bot too, at call time.
    """
    obj = getattr(dashboard, "watchdog", None)
    if obj is not None:
        return obj
    bot = getattr(dashboard, "bot", None)
    return getattr(bot, "watchdog", None)


def _history(dashboard) -> list[dict]:
    """Return the restart history of the watchdog, newest last."""
    obj = _watchdog_object(dashboard)
    getter = getattr(obj, "history", None)
    if not callable(getter):
        return []
    try:
        items = getter()
    except Exception:
        log.debug("watchdog page: history failed", exc_info=True)
        return []
    out: list[dict] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        out.append({
            "time": _as_float(item.get("ts")),
            "reason": _as_text(item.get("reason")),
            "action": _as_text(item.get("action") or "restart", 32),
        })
    return out[-HISTORY_MAX:]


async def handle_state(request, dashboard=None) -> web.Response:
    """GET /api/watchdog — state, counters, history and settings."""
    snapshot = await _snapshot()
    payload = {
        "state": _as_text(snapshot.get(STATE_KEY) or "disabled", 32),
        "last_check": _as_float(snapshot.get(LAST_CHECK_KEY)),
        "stall_secs": _as_int(snapshot.get(STALL_KEY)),
        "restarts": _as_int(snapshot.get(RESTARTS_KEY)),
        "reason": _as_text(snapshot.get(REASON_KEY)),
        "history": _history(dashboard),
        "settings": _settings(),
    }
    return web.json_response(payload)


async def handle_check(request, dashboard=None) -> web.Response:
    """POST /api/watchdog/check — run one watchdog check now."""
    obj = _watchdog_object(dashboard)
    check = getattr(obj, "check_once", None)
    if not callable(check):
        return web.json_response(
            {"ok": False, "error": "the watchdog is not loaded"}, status=503
        )
    try:
        result = check()
        if inspect.isawaitable(result):
            result = await result
    except Exception:
        log.exception("watchdog page: check failed")
        return web.json_response(
            {"ok": False, "error": "check failed"}, status=500
        )
    return web.json_response({"ok": True, "action": _as_text(result, 32)})


_BODY = """\
<div class="page-head">
  <div>
    <h1 class="page-title">Watchdog</h1>
    <p class="page-sub">The watchdog restarts the bot when the main loop stops sending commands. It never restarts during a captcha, a pause, the startup grace period or after the hourly restart limit.</p>
  </div>
  <div class="page-actions">
    <span class="badge" id="wd-badge">disabled</span>
    <span class="as-of" id="wd-meta">not read yet</span>
  </div>
</div>

<div class="stat-grid">
  <div class="stat"><span>Last check</span><b id="wd-age">&mdash;</b><small>time since</small></div>
  <div class="stat"><span>Stall</span><b id="wd-stall">&mdash;</b><small>idle time</small></div>
  <div class="stat"><span>Restarts</span><b id="wd-restarts">0</b><small>this session</small></div>
  <div class="stat"><span>Reason</span><b id="wd-reason">&mdash;</b><small>last trigger</small></div>
</div>

<div class="app">
<p class="settings-link-line col-12">Values for this page live in <a href="/config?section=Watchdog">Settings &gt; Watchdog</a>.</p>

  <section class="card col-5">
    <div class="card-head">
      <div>
        <div class="card-label">controls</div>
        <div class="card-sub">Check now runs the guard once.</div>
      </div>
      <div class="card-actions">
        <button class="btn btn-sm" id="wd-check" type="button">Check now</button>
      </div>
    </div>
    <div class="kv-list" style="margin-top:12px">
      <div class="kv"><span>limits</span><strong id="wd-settings">&mdash;</strong></div>
    </div>
  </section>

  <section class="card col-7">
    <div class="card-head">
      <div>
        <div class="card-label">restart history</div>
        <div class="card-sub">Newest first. The page lists the last 20 entries.</div>
      </div>
    </div>
    <table class="table" id="wd-table">
      <thead><tr><th>Time</th><th>Reason</th><th>Action</th></tr></thead>
      <tbody id="wd-history"></tbody>
    </table>
    <div class="empty" id="wd-empty" hidden>
      <div class="empty-title">No restarts yet</div>
      Rows appear after the watchdog restarts the bot.
    </div>
  </section>
</div>
"""

_SCRIPT = r"""
(function(){
'use strict';

const badge = document.getElementById('wd-badge');
const ageEl = document.getElementById('wd-age');
const stallEl = document.getElementById('wd-stall');
const restartsEl = document.getElementById('wd-restarts');
const reasonEl = document.getElementById('wd-reason');
const checkBtn = document.getElementById('wd-check');
const metaEl = document.getElementById('wd-meta');
const settingsEl = document.getElementById('wd-settings');
const historyBody = document.getElementById('wd-history');
const tableEl = document.getElementById('wd-table');
const emptyEl = document.getElementById('wd-empty');

if(!badge || !historyBody) return;

const DASH = '\u2014';
let busy = false;

function setText(el, value){
  if(el) el.textContent = (value == null || value === '') ? DASH : String(value);
}

function badgeClass(state){
  const name = String(state || '').toLowerCase();
  if(name === 'ok') return 'badge ok';
  if(name === 'waiting' || name === 'wait') return 'badge warn';
  if(name === 'restarting') return 'badge err';
  return 'badge';
}

function timeText(secs){
  const value = Number(secs);
  if(!Number.isFinite(value) || value <= 0) return DASH;
  try{
    return new Date(value * 1000).toLocaleString();
  }catch(e){
    return DASH;
  }
}

function fillHistory(items){
  historyBody.textContent = '';
  const rows = Array.isArray(items) ? items : [];
  if(tableEl) tableEl.hidden = !rows.length;
  if(emptyEl) emptyEl.hidden = rows.length > 0;
  if(!rows.length) return;
  rows.slice().reverse().forEach(function(row){
    const tr = document.createElement('tr');
    [timeText(row && row.time),
     String((row && row.reason) || DASH),
     String((row && row.action) || DASH)].forEach(function(text){
      const td = document.createElement('td');
      td.textContent = text;
      tr.appendChild(td);
    });
    historyBody.appendChild(tr);
  });
}

function renderSettings(settings){
  const data = settings || {};
  const parts = [];
  if(data.stall_minutes != null) parts.push('stall ' + fmtNum(data.stall_minutes) + 'm');
  if(data.check_secs != null) parts.push('check ' + fmtNum(data.check_secs) + 's');
  if(data.max_restarts_per_hour != null){
    parts.push('max ' + fmtNum(data.max_restarts_per_hour) + '/h');
  }
  if(data.grace_secs != null) parts.push('grace ' + fmtNum(data.grace_secs) + 's');
  settingsEl.textContent = parts.length ? parts.join(' \u00b7 ') : DASH;
}

function render(data){
  const state = String((data && data.state) || 'disabled');
  badge.className = badgeClass(state);
  badge.textContent = state;

  const last = Number(data && data.last_check);
  if(Number.isFinite(last) && last > 0){
    const ageSecs = Math.max(0, (Date.now() / 1000) - last);
    setText(ageEl, fmtAge(ageSecs) + ' ago');
  }else{
    setText(ageEl, DASH);
  }

  setText(stallEl, fmtAge(Number(data && data.stall_secs) || 0));
  setText(restartsEl, fmtNum(data && data.restarts));
  setText(reasonEl, (data && data.reason) || DASH);

  const settings = (data && data.settings) || {};
  renderSettings(settings);
  fillHistory(data && data.history);
  metaEl.textContent = 'updated ' + new Date().toLocaleTimeString([], {hour12: false});
}

async function refresh(){
  if(busy || document.hidden) return;
  busy = true;
  try{
    const data = await api('/api/watchdog');
    render(data);
  }catch(e){
    metaEl.textContent = 'could not read the watchdog: ' + e.message;
    toast(e.message, 'error');
  }finally{
    busy = false;
  }
}

async function checkNow(){
  checkBtn.disabled = true;
  try{
    const data = await api('/api/watchdog/check', {method: 'POST'});
    if(!data || !data.ok){
      toast((data && data.error) || 'Check failed', 'error');
      return;
    }
    const action = String(data.action || 'ok');
    const detail = (data && (data.action || data.detail)) || 'checked';
    if(action === 'restart'){
      toast('Check: ' + detail, 'error');
    }else if(action === 'wait'){
      toast('Check: ' + detail, 'warn');
    }else{
      toast('Check: ' + detail, 'ok');
    }
    refresh();
  }catch(e){
    toast(e.message, 'error');
  }finally{
    checkBtn.disabled = false;
  }
}

checkBtn.addEventListener('click', checkNow);
document.addEventListener('visibilitychange', function(){
  if(!document.hidden) refresh();
});

setInterval(function(){
  if(!document.hidden) refresh();
}, 5000);

refresh();

})();
"""


def register(app, dashboard) -> None:
    """Register the Watchdog page and its guarded routes."""
    webui.register(webui.Page(
        slug="watchdog",
        title="Watchdog",
        nav="Watchdog",
        body=_BODY,
        script=_SCRIPT,
        order=22,
        admin=True,
    ))

    async def state(request):
        return await handle_state(request, dashboard)

    async def check(request):
        return await handle_check(request, dashboard)

    app.router.add_get("/api/watchdog", dashboard.guard(state))
    app.router.add_post("/api/watchdog/check", dashboard.guard(check))
