"""webui/schedule.py - the weekly account timetable page and its JSON API.

The page shows seven days by twenty-four hours.  The owner picks one account,
paints the hours, and turns a day on or off.  The supervisor in
``cogs/accounts.py`` reads the same file and starts or stops the process.

The timetable lives in ``schedule.json``.  It holds no secret.  A route never
returns a token.

Schedule settings live in Settings at ``/config?section=Schedule``.  This
page edits only the timetable.
"""

from __future__ import annotations

import asyncio
import logging

from aiohttp import web

import webui
from cogs import schedule
from core import account, config

log = logging.getLogger(__name__)

config.register_fields(schedule.FIELDS)

_ATTACH_LOCK = asyncio.Lock()
_BACKGROUND: set[asyncio.Task] = set()




def _bad(message: str) -> web.Response:
    """Return a 400 with one error line."""
    return web.json_response({"error": message}, status=400)


def _supervisor(dashboard):
    """Return the live Accounts cog, or None."""
    bot = getattr(dashboard, "bot", None)
    getter = getattr(bot, "get_cog", None)
    if not callable(getter):
        return None
    try:
        from cogs.accounts import Accounts

        candidate = getter("Accounts")
    except Exception:
        return None
    return candidate if isinstance(candidate, Accounts) else None


async def _ensure_supervisor(dashboard):
    """Return the Accounts cog, attaching it on the manager process only."""
    cog = _supervisor(dashboard)
    if cog is not None or not schedule.is_manager():
        return cog
    bot = getattr(dashboard, "bot", None)
    getter = getattr(bot, "get_cog", None)
    adder = getattr(bot, "add_cog", None)
    if not callable(getter) or not callable(adder):
        return None
    async with _ATTACH_LOCK:
        cog = _supervisor(dashboard)
        if cog is not None:
            return cog
        try:
            from cogs.accounts import Accounts

            await adder(Accounts(bot))
        except Exception:
            log.exception("schedule: could not attach the supervisor")
            return None
        return _supervisor(dashboard)


def _spawn(coro) -> None:
    """Run one timetable check in the background and keep a reference."""
    task = asyncio.create_task(coro)
    _BACKGROUND.add(task)
    task.add_done_callback(_BACKGROUND.discard)


def _cfg_bool(path: str, default: bool) -> bool:
    """Read one boolean setting."""
    value = config.get(path, default)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def _settings() -> dict:
    """Return the three settings that the page owns."""
    return {
        "enabled": _cfg_bool("schedule.enabled", False),
        "mode": str(config.get("schedule.mode", "full") or "full"),
        "timezone": config.timezone(),
    }


def _status_rows(dashboard) -> dict[str, dict]:
    """Return the supervisor status keyed by account name."""
    cog = _supervisor(dashboard)
    if cog is None:
        return {}
    try:
        rows = cog.status()
    except Exception:
        log.exception("schedule: could not read the supervisor status")
        return {}
    return {
        str(row.get("name")): row
        for row in rows
        if isinstance(row, dict) and row.get("name") is not None
    }




async def handle_state(request, dashboard=None) -> web.Response:
    """GET /api/schedule - settings, timetables and live process state."""
    profiles = account.load()
    weeks = schedule.load()
    values = _settings()
    timezone_name = values["timezone"]
    now = schedule.now_for(timezone_name)
    status = _status_rows(dashboard)
    if not status and schedule.is_manager():
        cog = await _ensure_supervisor(dashboard)
        if cog is not None:
            try:
                status = {
                    str(row.get("name")): row
                    for row in cog.status()
                    if isinstance(row, dict) and row.get("name") is not None
                }
            except Exception:
                log.exception("schedule: could not read the supervisor status")

    rows: list[dict] = []
    running = 0
    scheduled_now = 0
    for profile in profiles:
        week = weeks.get(profile.name)
        if week is None:
            week = schedule.blank(schedule.color_for(profile.name))
        color = week.color or schedule.color_for(profile.name)
        live = status.get(profile.name, {})
        is_running = bool(live.get("running"))
        active = bool(profile.enabled) and values["enabled"] and schedule.is_active(week, now)
        change = None
        if week.enabled:
            change = schedule.next_change(week, now)
        next_in = None
        if change is not None and profile.enabled:
            next_in = max(0, int((change[0] - now).total_seconds()))
        next_start_in = None
        if change is not None and change[1]:
            next_start_in = max(0, int((change[0] - now).total_seconds()))
        running += 1 if is_running else 0
        scheduled_now += 1 if active else 0
        rows.append({
            "name": profile.name,
            "color": color,
            "week_enabled": bool(week.enabled),
            "account_enabled": bool(profile.enabled),
            "days": [bool(value) for value in week.days],
            "hours": [[bool(value) for value in row] for row in week.hours],
            "active_now": active,
            "running": is_running,
            "exit_code": live.get("exit_code") if not is_running else None,
            "next_in": next_in,
            "next_start_in": next_start_in,
        })

    return web.json_response({
        "enabled": values["enabled"],
        "timezone_label": schedule.timezone_label(timezone_name),
        "weekday": now.weekday(),
        "hour": now.hour,
        "minute": now.minute,
        "accounts": rows,
        "running": running,
        "scheduled_now": scheduled_now,
    })


async def handle_week(request, dashboard=None) -> web.Response:
    """POST /api/schedule/week - store one account timetable."""
    try:
        data = await request.json()
    except Exception:
        return _bad("Invalid request body.")
    if not isinstance(data, dict):
        return _bad("Invalid request body.")
    name = data.get("account")
    if not isinstance(name, str) or not name.strip():
        return _bad("Account is required.")
    name = name.strip()

    profiles = {profile.name for profile in account.load()}
    if name not in profiles:
        return web.json_response(
            {"error": f"Unknown account {name}."}, status=404
        )

    weeks = schedule.load()
    base = weeks.get(name) or schedule.blank(schedule.color_for(name))
    was_enabled = bool(base.enabled)
    week, error = schedule.week_from_payload(data, base)
    if error or week is None:
        return _bad("That schedule is invalid. Check the days and hours, then try again.")
    if not week.color:
        week.color = schedule.color_for(name)
    weeks[name] = week
    try:
        schedule.save(weeks)
    except OSError:
        log.exception("schedule: could not write the timetable")
        return web.json_response(
            {"error": "Could not save the schedule."}, status=500
        )
    if week.enabled and not was_enabled:
        cog = _supervisor(dashboard)
        if cog is not None:
            _spawn(cog.check_schedule())
    return web.json_response({
        "ok": True,
        "account": name,
        "week": schedule.week_to_dict(week),
    })



_BODY = """\
<style>
.sc-layout{
  display:grid;grid-template-columns:minmax(0,1fr) 268px;gap:18px;
  align-items:start;
}
@media(max-width:920px){.sc-layout{grid-template-columns:1fr}}
.sc-scroll{overflow-x:auto;scrollbar-width:thin;scrollbar-color:var(--hairline) transparent}
.sc-scroll-wrap{position:relative}
.sc-fade{position:absolute;top:0;bottom:0;width:24px;pointer-events:none;z-index:5;opacity:0;transition:opacity .15s}
.sc-fade-l{left:0;background:linear-gradient(to right, var(--canvas), transparent)}
.sc-fade-r{right:0;background:linear-gradient(to left, var(--canvas), transparent)}
.sc-scroll-wrap:has(.sc-scroll[data-fade="left"]) .sc-fade-l{opacity:1}
.sc-scroll-wrap:has(.sc-scroll[data-fade="right"]) .sc-fade-r{opacity:1}
.sc-scroll-wrap:has(.sc-scroll[data-fade="both"]) .sc-fade{opacity:1}
.sc-swipe-hint{display:none;color:var(--ink-muted);font-size:0.8rem;margin:8px 0 0}
@media (hover:none){.card-actions .form-note{display:none}}
.sc-hours{touch-action:pan-x pan-y}
.sc-day{touch-action:pan-x pan-y}
.sc-inst-mobile{display:none}
@media(max-width:720px){.sc-inst-mobile{display:inline}.sc-inst-desktop{display:none}}
a.status-pill{text-decoration:none}
a.status-pill::after{content:' ↗'}
@media(max-width:720px){.sc-swipe-hint{display:block}}
.sc-grid{min-width:720px}
.sc-head,.sc-row{display:grid;grid-template-columns:176px minmax(0,1fr);gap:8px}
@media(max-width:720px){.sc-grid{min-width:1176px}.sc-cell{min-height:44px}.sc-day{min-height:44px}.sc-state{display:none}.sc-clear{padding:10px 6px}.sc-head,.sc-row{grid-template-columns:120px minmax(0,1fr)}}
.sc-head{margin-bottom:6px}
.sc-hours{display:grid;grid-template-columns:repeat(24,1fr)}
.sc-hour{
  font-family:var(--mono);font-size:0.65rem;color:var(--ink-muted);
  text-align:center;padding:1px 0;
}
.sc-hour.now{color:var(--ink);font-weight:700;text-decoration:underline;text-underline-offset:2px}
.sc-row{margin-bottom:6px}
.sc-day{
  display:flex;flex-direction:column;justify-content:space-between;gap:3px;
  position:sticky;left:0;z-index:2;
  padding:5px 7px;background:var(--surface-h);
  border:1px solid var(--hairline);border-radius:var(--radius-xs);min-width:0;
}
.sc-day-top{display:flex;align-items:center;gap:6px;min-width:0}
.sc-day-name{
  font-family:var(--mono);font-size:0.67rem;letter-spacing:0.03em;
  color:var(--ink);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;
}
.sc-day-bottom{display:flex;align-items:center;gap:4px;min-width:0}
.sc-day-sub{
  font-family:var(--mono);font-size:0.63rem;color:var(--ink-muted);
  overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1;min-width:0;
}
.sc-clear{
  border:0;background:none;color:var(--ink-muted);cursor:pointer;
  font-size:0.84rem;line-height:1;padding:10px 12px;min-height:40px;
}
.sc-clear:hover{color:var(--red)}
.sc-track{
  position:relative;min-height:46px;background:var(--surface-h);
  border:1px solid var(--hairline);border-radius:var(--radius-xs);
  overflow:hidden;
}
.sc-cells{position:absolute;inset:0;display:grid;grid-template-columns:repeat(24,1fr)}
.sc-cell{
  position:relative;padding:0;border:0;
  border-right:1px solid rgba(35,39,51,0.7);background:transparent;
  cursor:crosshair;touch-action:pan-x pan-y;
}
.sc-cell:last-child{border-right:none}
.sc-cell:hover{background:var(--accent-soft)}
.sc-cell.on{background:rgba(255,255,255,0.045)}
.sc-cell:focus-visible{outline:1px solid var(--accent);outline-offset:-1px}
.sc-blocks{position:absolute;inset:0;pointer-events:none;z-index:1}
.sc-block{pointer-events:auto;cursor:pointer;touch-action:pan-x pan-y;background:var(--block-bg,#5E6AD2);
  position:absolute;display:flex;align-items:center;gap:5px;
  padding:0 6px;border-radius:4px;overflow:hidden;white-space:nowrap;
  font-family:var(--mono);font-size:0.67rem;color:#fff;
  text-shadow:0 1px 2px rgba(0,0,0,0.6);font-weight:600;
  box-shadow:inset 0 0 0 1px rgba(255,255,255,0.14);
}
.sc-block-name{overflow:hidden;text-overflow:ellipsis;font-weight:700}
.sc-block-hours{margin-left:auto;opacity:0.8;flex:0 0 auto}
.sc-block.selected{box-shadow:inset 0 0 0 1px rgba(255,255,255,0.8)}
.sc-block:focus-visible{outline:2px solid #fff;outline-offset:-2px}
.sc-block.dim{opacity:0.3;filter:saturate(0.55)}
@media (pointer:coarse){.sc-block{height:44px !important;min-height:44px}}
.sc-nowline{
  position:absolute;top:-3px;bottom:-3px;width:2px;z-index:2;
  background:var(--amber);box-shadow:0 0 6px rgba(245,177,76,0.7);
  pointer-events:none;
}
.sc-nowline::before{
  content:'';position:absolute;top:-1px;left:-3px;width:8px;height:8px;
  border-radius:50%;background:var(--amber);
}
.sc-rail{border-left:1px solid var(--hairline);padding-left:16px;min-width:0}
@media(max-width:920px){
  .sc-rail{border-left:0;border-top:1px solid var(--hairline);
           padding-left:0;padding-top:14px}
}
.sc-account{
  display:flex;align-items:center;gap:7px;padding:6px 7px;
  border:1px solid transparent;border-radius:var(--radius-xs);
}
.sc-account + .sc-account{margin-top:2px}
.sc-account:hover{background:var(--surface-h)}
.sc-account.active{border-color:var(--accent-line);background:var(--accent-soft)}
.sc-account-main{
  flex:1;min-width:0;display:flex;flex-direction:column;gap:1px;
  background:none;border:0;padding:0;cursor:pointer;text-align:left;
  color:var(--ink);
}
.sc-name{
  font-family:var(--mono);font-size:0.75rem;font-weight:700;
  overflow:hidden;text-overflow:ellipsis;white-space:nowrap;
}
.sc-sub{
  font-family:var(--mono);font-size:0.72rem;color:var(--ink-dim);
  flex:1;line-height:1.35;
}
.sc-run{
  width:8px;height:8px;border-radius:50%;flex:0 0 auto;
  background:var(--ink-muted);opacity:0.5;
}
.sc-run.on{background:var(--green);opacity:1;box-shadow:0 0 6px rgba(70,211,154,0.5)}
.sc-run.err{background:var(--red);opacity:1}
.sc-account-toggle{display:flex;align-items:center}
.sc-swatch{width:10px;height:10px;border-radius:3px;flex:0 0 auto;background:var(--ink-muted)}
.sc-switch{position:relative;display:inline-block;width:44px;height:24px;flex:0 0 auto}
.sc-state{font-size:0.72rem;font-weight:600;color:var(--ink-muted);min-width:24px}
body.sc-master-off .sc-block{background:color-mix(in srgb, var(--block-bg) 52%, var(--canvas))}
body.sc-master-off .sc-day-sub{opacity:0.45}
body.sc-master-off .sc-sub{opacity:0.45}
.sc-switch input{
  position:absolute;inset:0;width:100%;height:100%;margin:0;opacity:0;
  cursor:pointer;z-index:2;
}
.sc-knob{
  position:absolute;inset:0;border-radius:9px;
  background:var(--surface-2);border:1px solid var(--hairline);
  transition:background 0.15s,border-color 0.15s;
}
.sc-knob::after{
  content:'';position:absolute;top:2px;left:2px;width:16px;height:16px;
  border-radius:50%;background:var(--ink-muted);
  transition:transform 0.15s,background 0.15s;
}
.sc-switch input:checked + .sc-knob{
  background:var(--accent-soft);border-color:var(--accent-line);
}
.sc-switch input:checked + .sc-knob::after{
  transform:translateX(20px);background:var(--accent);
}
.sc-switch input:focus-visible + .sc-knob{
  outline:1px solid var(--accent);outline-offset:2px;
}
.sc-help{
  margin:10px 0 0;font-size:0.8rem;line-height:1.55;color:var(--ink-dim);
}
.sc-painting{user-select:none}
</style>
<div class="page-head">
  <div>
    <h1 class="page-title">Schedule</h1>
    <p class="page-sub">The bot starts and stops each account from this schedule. Changes save by themselves. <span class="sc-inst-desktop">Click an hour to turn it on or off. Drag across hours to mark several.</span><span class="sc-inst-mobile">Tap an hour to turn it on or off.</span></p>
  </div>
  <div class="page-actions">
    <span class="status-pill waiting" id="sc-pill">Schedule off</span>
    <span class="as-of" id="sc-updated">not read yet</span>
  </div>
</div>

<div class="stat-grid">
  <div class="stat"><span>Accounts</span><b id="sc-accounts-count">&mdash;</b><small>in this schedule</small></div>
  <div class="stat"><span>Running now</span><b id="sc-running">&mdash;</b><small>accounts running</small></div>
  <div class="stat"><span>Scheduled now</span><b id="sc-scheduled">&mdash;</b><small>in an active hour</small></div>
  <div class="stat"><span>Hours stored</span><b id="sc-hours">&mdash;</b><small>including days off</small></div>
</div>

<div class="app">
  <p class="settings-link-line col-12">The timetable lives on this page. Schedule settings live in <a href="/config?section=Schedule">Settings &gt; Schedule</a>.</p>

  <section class="card col-12">
    <div class="card-head" id="sc-plan-head">
      <div>
        <div class="card-label">schedule</div>
        <div class="card-sub">Editing <b id="sc-editing">no account</b>. One row per day. The bar shows every account. The amber line marks now.</div>
      </div>
      <div class="card-actions">
        <span class="badge" id="sc-clock">&mdash;</span>
        <button class="btn btn-ghost btn-sm" id="sc-undo" type="button" title="Ctrl+Z undoes">Undo</button>
        <span class="form-note shortcut-hint">Ctrl+Z</span>
        <button class="btn btn-ghost btn-sm" id="sc-clear" type="button">Clear week</button>
        <span class="form-note" id="sc-save"></span>
      </div>
    </div>
    <p class="sc-swipe-hint">Swipe sideways to see all 24 hours.</p>
    <div class="sc-layout">
      <div class="sc-scroll-wrap"><div class="sc-fade sc-fade-l"></div><div class="sc-fade sc-fade-r"></div><div class="sc-scroll">
        <div class="sc-grid" id="sc-grid"></div>
      </div></div>
      <aside class="sc-rail">
        <div class="card-label">accounts</div>
        <div id="sc-accounts"></div>
        <p class="sc-help">Green dot is running. Red dot stopped with an error. Grey is off.</p>
        <p class="sc-help">On a day off, no hours run.</p>
      </aside>
    </div>
  </section>


</div>
"""

_SCRIPT = r"""
(function(){
'use strict';

const gridEl = document.getElementById('sc-grid');
if(!gridEl) return;

const els = {
  clock: document.getElementById('sc-clock'),
  save: document.getElementById('sc-save'),
  accounts: document.getElementById('sc-accounts'),
  pill: document.getElementById('sc-pill'),
  updated: document.getElementById('sc-updated'),
  undo: document.getElementById('sc-undo'),
  clear: document.getElementById('sc-clear')
};

const DAY_NAMES = ['Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday'];
const DAY_SHORT = ['Mon','Tue','Wed','Thu','Fri','Sat','Sun'];
const LANE_H = 44;
const BLOCK_H = 36;
const REFRESH_MS = 10000;

let data = null;
let weeks = new Map();
let selected = null;
let dirty = new Set();
let pending = new Set();
let saveTimers = new Map();
let versions = new Map();
let revision = 0;
let history = [];
let paint = null;
let fetchedAt = 0;
let nowLine = null;
let readFailed = false;
let failedAccounts = new Set();
let toggleToasts = new Map();

function pad(value){ return String(value).padStart(2, '0'); }
function fmtHour(hour){ return pad(hour) + ':00'; }
function weekOf(name){ return weeks.get(name) || null; }
function cloneWeek(week){
  return {
    enabled: !!week.enabled,
    color: String(week.color || ''),
    days: week.days.slice(),
    hours: week.hours.map(function(row){ return row.slice(); })
  };
}
function setSave(text, kind){
  if(!els.save) return;
  els.save.textContent = text;
  els.save.className = 'form-note' + (kind ? ' ' + kind : '');
}
function refreshSaveIndicator(){
  if(failedAccounts.size){
    setSave('not saved', 'err');
  }else if(dirty.size || pending.size){
    setSave('saving\u2026');
  }else{
    setSave('saved', 'ok');
  }
}
function hourBlocks(row){
  const out = [];
  let start = -1;
  for(let hour = 0; hour < 24; hour += 1){
    if(row[hour] && start < 0){ start = hour; }
    else if(!row[hour] && start >= 0){ out.push([start, hour]); start = -1; }
  }
  if(start >= 0) out.push([start, 24]);
  return out;
}
function storedHours(week){
  let total = 0;
  for(let day = 0; day < 7; day += 1){
    for(let hour = 0; hour < 24; hour += 1){
      if(week.hours[day][hour]) total += 1;
    }
  }
  return total;
}
function nowParts(){
  if(!data) return {day: 0, hour: 0, minute: 0};
  const elapsed = Math.max(0, (Date.now() - fetchedAt) / 1000);
  let total = data.weekday * 1440 + data.hour * 60 + data.minute + elapsed / 60;
  total = ((total % 10080) + 10080) % 10080;
  return {
    day: Math.floor(total / 1440),
    hour: Math.floor((total % 1440) / 60),
    minute: Math.floor(total % 60)
  };
}

/* -- rendering ----------------------------------------------------------- */

function renderAll(){
  renderSummary();
  renderGrid();
  renderRail();
  renderToolbar();
  tick();
}

function setText(id, value){
  const el = document.getElementById(id);
  if(!el) return;
  el.textContent = (value == null || value === '') ? '\u2014' : String(value);
}

function renderSummary(){
  if(!data){ return; }
  const sg=document.querySelector('.stat-grid');
  if(sg) sg.style.display=(Array.isArray(data.accounts)&&data.accounts.length)?'':'none';
  document.body.classList.toggle('sc-master-off', !data.enabled);
  let hours = 0;
  let paintedAccounts = 0;
  weeks.forEach(function(week){ hours += storedHours(week); if(storedHours(week) > 0) paintedAccounts += 1; });
  const running = Number(data.running) || 0;
  setText('sc-accounts-count', Array.isArray(data.accounts) ? data.accounts.length : paintedAccounts);
  setText('sc-running', running);
  setText('sc-scheduled', Number(data.scheduled_now) || 0);
  setText('sc-hours', hours);
  if(els.pill){
    els.pill.textContent = data.enabled ? 'Schedule on' : 'Schedule off';
    els.pill.className = 'status-pill ' + (data.enabled ? 'running' : 'waiting');
  }
}

function renderToolbar(){
  const week = selected ? weekOf(selected) : null;
  els.undo.disabled = history.length === 0;
  const editingEl = document.getElementById('sc-editing');
  if(editingEl) editingEl.textContent = selected || 'no account';
  els.clear.disabled = !week || !(week && week.hours.some(function(row){ return row.some(Boolean); }));
}

function renderGrid(){
  const activeCell = document.activeElement && gridEl.contains(document.activeElement) ? document.activeElement : null;
  const focusDay = activeCell ? activeCell.dataset.day : null;
  const focusHour = activeCell ? activeCell.dataset.hour : null;
  const activeDayEl = document.activeElement && document.activeElement.closest ? document.activeElement.closest('.sc-row') : null;
  const focusTrack = activeDayEl ? activeDayEl.querySelector('.sc-track') : null;
  const focusToggleDay = focusTrack ? focusTrack.dataset.day : null;
  const focusKind = document.activeElement && document.activeElement.classList && document.activeElement.classList.contains('sc-check') ? 'toggle' : (document.activeElement && document.activeElement.classList && document.activeElement.classList.contains('sc-clear') ? 'clear' : null);
  const activeBlock = document.activeElement && document.activeElement.classList && document.activeElement.classList.contains('sc-block') ? document.activeElement : null;
  const focusBlockAccount = activeBlock ? activeBlock.dataset.account : null;
  const focusBlockTrack = activeBlock && activeBlock.closest ? activeBlock.closest('.sc-track') : null;
  const focusBlockDay = focusBlockTrack ? focusBlockTrack.dataset.day : null;
  const focusBlockStart = activeBlock ? activeBlock.dataset.start : null;
  gridEl.textContent = '';
  gridEl.dataset.blockTabUsed = '';
  if(focusDay !== null && focusHour !== null){
    requestAnimationFrame(function(){
      const cellTarget = gridEl.querySelector('.sc-cell[data-day="' + focusDay + '"][data-hour="' + focusHour + '"]');
      if(cellTarget){
        gridEl.querySelectorAll('.sc-cell').forEach(function(c){ c.tabIndex = -1; });
        cellTarget.tabIndex = 0;
        cellTarget.focus({preventScroll: true});
      }
    });
  }
  if(focusBlockAccount !== null){
    requestAnimationFrame(function(){
      const trackEl2 = focusBlockDay !== null ? gridEl.querySelector('.sc-track[data-day="' + focusBlockDay + '"]') : null;
      const scope = trackEl2 || gridEl;
      gridEl.querySelectorAll('.sc-block').forEach(function(b){ b.tabIndex = -1; });
      const blocks = scope.querySelectorAll('.sc-block');
      for(let i = 0; i < blocks.length; i += 1){
        if(blocks[i].dataset.account === focusBlockAccount && (focusBlockStart == null || blocks[i].dataset.start === focusBlockStart)){
          blocks[i].tabIndex = 0;
          gridEl.dataset.blockTabUsed = '1';
          blocks[i].focus({preventScroll: true});
          break;
        }
      }
    });
  }
  if(focusKind && focusToggleDay !== null){
    requestAnimationFrame(function(){
      const trackEl = gridEl.querySelector('.sc-track[data-day="' + focusToggleDay + '"]');
      const rowEl = trackEl ? trackEl.closest('.sc-row') : null;
      let wanted = rowEl ? rowEl.querySelector(focusKind === 'toggle' ? '.sc-check' : '.sc-clear') : null;
      if(wanted && focusKind === 'clear' && getComputedStyle(wanted).display === 'none'){
        wanted = rowEl.querySelector('.sc-check');
      }
      if(wanted) wanted.focus({preventScroll: true});
    });
  }
  nowLine = null;
  if(!weeks.size){
    const empty = document.createElement('div');
    empty.className = 'empty';
    const title = document.createElement('div');
    title.className = 'empty-title';
    title.textContent = 'No accounts yet';
    const accountsLink = document.createElement('a');
    accountsLink.href = '/p/accounts';
    accountsLink.textContent = 'Accounts page';
    empty.append(title, document.createTextNode('Add one on the '), accountsLink, document.createTextNode('.'));
    gridEl.appendChild(empty);
    return;
  }
  const head = document.createElement('div');
  head.className = 'sc-head';
  head.appendChild(document.createElement('div'));
  const hours = document.createElement('div');
  hours.className = 'sc-hours';

  const current = nowParts();
  for(let hour = 0; hour < 24; hour += 1){
    const cell = document.createElement('span');
    cell.className = 'sc-hour' + (hour === current.hour ? ' now' : '');
    cell.textContent = pad(hour);
    cell.title = fmtHour(hour) + ' - ' + fmtHour((hour + 1) % 24);
    hours.appendChild(cell);
  }
  head.appendChild(hours);
  gridEl.appendChild(head);

  for(let day = 0; day < 7; day += 1){
    const parts = buildDay(day);
    gridEl.appendChild(parts.row);
    renderBlocks(day, parts.track, parts.layer);
    renderDaySub(day, parts.sub);
  }
  updateNowLine();
}

function buildDay(day){
  const week = selected ? weekOf(selected) : null;
  const row = document.createElement('div');
  row.className = 'sc-row';

  const dayCell = document.createElement('div');
  dayCell.className = 'sc-day';
  const top = document.createElement('div');
  top.className = 'sc-day-top';

  const switchLabel = document.createElement('label');
  switchLabel.className = 'sc-switch';
  switchLabel.title = 'Run on ' + DAY_NAMES[day] + ' for ' + (selected || 'the selected account');
  const toggle = document.createElement('input');
  toggle.type = 'checkbox';
  toggle.className = 'sc-check';
  toggle.checked = !!(week && week.days[day]);
  toggle.setAttribute('aria-label', 'Run on ' + DAY_NAMES[day] + ' for ' + (selected || 'the selected account'));
  const stateWord = document.createElement('span');
  stateWord.className = 'sc-state';
  stateWord.textContent = toggle.checked ? 'On' : 'Off';
  toggle.addEventListener('change', function(){ stateWord.textContent = toggle.checked ? 'On' : 'Off'; toggleDay(day, toggle.checked); });
  const knob = document.createElement('span');
  knob.className = 'sc-knob';
  switchLabel.append(toggle, knob);

  const dayName = document.createElement('span');
  dayName.className = 'sc-day-name';
  dayName.textContent = DAY_SHORT[day];
  top.append(switchLabel, stateWord, dayName);

  const bottom = document.createElement('div');
  bottom.className = 'sc-day-bottom';
  const sub = document.createElement('span');
  sub.className = 'sc-day-sub';
  sub.id = 'sc-sub-' + day;
  const clear = document.createElement('button');
  clear.type = 'button';
  clear.className = 'sc-clear';
  clear.title = 'Clear ' + DAY_NAMES[day] + ' for ' + (selected || 'the selected account');
  clear.textContent = 'Clear';
  clear.addEventListener('click', function(){ clearDay(day); });
  clear.setAttribute('aria-label', 'Clear ' + DAY_NAMES[day] + ' for ' + (selected || 'the selected account'));
  if(!(week && week.hours[day] && week.hours[day].some(Boolean))) clear.style.display = 'none';
  bottom.append(sub, clear);
  dayCell.append(top, bottom);

  const track = document.createElement('div');
  track.className = 'sc-track';
  track.dataset.day = String(day);
  const cells = document.createElement('div');
  cells.className = 'sc-cells';
  for(let hour = 0; hour < 24; hour += 1){
    const cell = document.createElement('button');
    cell.type = 'button';
    cell.className = 'sc-cell';
    cell.dataset.day = String(day);
    cell.dataset.hour = String(hour);
    cell.title = DAY_NAMES[day] + ' ' + fmtHour(hour) + ' - ' + fmtHour((hour + 1) % 24);
    cell.setAttribute('aria-label', DAY_NAMES[day] + ' ' + fmtHour(hour));
    cell.tabIndex = (day === 0 && hour === 0) ? 0 : -1;
    const on = !!(week && week.hours[day][hour]);
    cell.classList.toggle('on', on);
    cell.setAttribute('aria-pressed', on ? 'true' : 'false');
    cells.appendChild(cell);
  }
  const layer = document.createElement('div');
  layer.className = 'sc-blocks';
  layer.id = 'sc-blocks-' + day;
  track.append(cells, layer);
  row.append(dayCell, track);
  return {row: row, track: track, layer: layer, sub: sub};
}

function collectBlocks(day){
  const blocks = [];
  weeks.forEach(function(week, name){
    hourBlocks(week.hours[day] || []).forEach(function(range){
      blocks.push({
        name: name,
        start: range[0],
        end: range[1],
        color: week.color || '#5E6AD2',
        on: !!week.enabled && !!week.days[day]
      });
    });
  });
  blocks.sort(function(a, b){
    return a.start - b.start || b.end - a.end;
  });
  const laneEnds = [];
  blocks.forEach(function(block){
    let lane = 0;
    while(lane < laneEnds.length && laneEnds[lane] > block.start) lane += 1;
    if(lane === laneEnds.length) laneEnds.push(0);
    laneEnds[lane] = block.end;
    block.lane = lane;
  });
  return {blocks: blocks, lanes: Math.max(1, laneEnds.length)};
}

function buildBlock(block, showName){
  const el = document.createElement('div');
  el.className = 'sc-block';
  el.dataset.account = block.name;
  el.dataset.start = String(block.start);
  if(!block.on) el.classList.add('dim');
  if(block.name === selected) el.classList.add('selected');
  el.style.left = (block.start / 24 * 100) + '%';
  el.style.width = ((block.end - block.start) / 24 * 100) + '%';
  el.style.top = (block.lane * LANE_H + 4) + 'px';
  el.style.height = BLOCK_H + 'px';
  el.style.setProperty('--block-bg', block.color);
  el.title = block.name + ' ' + fmtHour(block.start) + ' - ' + fmtHour(block.end);
  el.setAttribute('role','button');
  el.tabIndex = (block.name === selected && !gridEl.dataset.blockTabUsed) ? 0 : -1;
  if(el.tabIndex === 0) gridEl.dataset.blockTabUsed = '1';
  el.setAttribute('aria-label','Select account ' + block.name);
  el.addEventListener('click', function(){ selectAccount(block.name); });
  el.addEventListener('keydown', function(ev){
    if(ev.key === 'Enter' || ev.key === ' '){ ev.preventDefault(); selectAccount(block.name); return; }
    const track = el.closest ? el.closest('.sc-track') : null;
    if(!track) return;
    let bday = Number(track.dataset.day);
    let bhour = Number(el.dataset.start || 0);
    if(ev.key === 'ArrowLeft') bhour = Math.max(0, bhour - 1);
    else if(ev.key === 'ArrowRight') bhour = Math.min(23, bhour + 1);
    else if(ev.key === 'ArrowUp') bday = Math.max(0, bday - 1);
    else if(ev.key === 'ArrowDown') bday = Math.min(6, bday + 1);
    else return;
    ev.preventDefault();
    const target = gridEl.querySelector('.sc-cell[data-day="' + bday + '"][data-hour="' + bhour + '"]');
    if(target){
      gridEl.querySelectorAll('.sc-cell').forEach(function(c){ c.tabIndex = -1; });
      target.tabIndex = 0;
      target.focus({preventScroll: true});
    }
  });
  const hours = document.createElement('span');
  hours.className = 'sc-block-hours';
  hours.textContent = (block.end - block.start) + 'h';
  if(showName){
    const name = document.createElement('span');
    name.className = 'sc-block-name';
    name.textContent = block.name;
    el.append(name, hours);
  } else {
    el.append(hours);
  }
  return el;
}

function renderBlocks(day, track, layer){
  const result = collectBlocks(day);
  track.style.height = (Math.max(1, result.lanes) * LANE_H + 4) + 'px';
  layer.textContent = '';
  const labeled = {};
  result.blocks.forEach(function(block){
    const showName = !labeled[block.name];
    labeled[block.name] = true;
    layer.appendChild(buildBlock(block, showName));
  });
  updateNowLine();
}

function renderDayBlocks(day){
  const track = gridEl.querySelector('.sc-track[data-day="' + day + '"]');
  const layer = document.getElementById('sc-blocks-' + day);
  if(track && layer) renderBlocks(day, track, layer);
}

function renderDaySub(day, el){
  const week = selected ? weekOf(selected) : null;
  if(!week){ el.textContent = ''; return; }
  let count = 0;
  for(let hour = 0; hour < 24; hour += 1){
    if(week.hours[day][hour]) count += 1;
  }
  if(!week.days[day]){ el.textContent = count > 0 ? (count + 'h stored') : 'day off'; return; }
  el.textContent = count > 0 ? (count + 'h on') : 'no hours set';
}

function updateNowLine(){
  const current = nowParts();
  const layer = document.getElementById('sc-blocks-' + current.day);
  nowLine = null;
  if(!layer) return;
  const oldLine = layer.querySelector('.sc-nowline');
  if(oldLine) oldLine.remove();
  const line = document.createElement('div');
  line.className = 'sc-nowline';
  line.style.left = (((current.hour * 60 + current.minute) / 1440) * 100) + '%';
  layer.appendChild(line);
  nowLine = line;
}

function renderRail(){
  const railActive = document.activeElement && els.accounts.contains(document.activeElement) ? document.activeElement : null;
  const railRow = railActive && railActive.closest ? railActive.closest('.sc-account') : null;
  const railIndex = railRow ? Array.prototype.indexOf.call(els.accounts.children, railRow) : -1;
  const railKind = railActive && railActive.tagName === 'INPUT' ? 'input' : null;
  if(railIndex >= 0){
    requestAnimationFrame(function(){ restoreRailFocus(railIndex, railKind); });
  }
  els.accounts.textContent = '';
  const noAccounts = !data || !Array.isArray(data.accounts) || !data.accounts.length;
  const railEl = document.querySelector('.sc-rail');
  if(railEl) railEl.style.display = noAccounts ? 'none' : '';
  if(railEl && railEl.parentElement) railEl.parentElement.style.gridTemplateColumns = noAccounts ? '1fr' : '';
  const undoEl = document.getElementById('sc-undo');
  if(undoEl) undoEl.style.display = noAccounts ? 'none' : '';
  if(els.clear) els.clear.style.display = noAccounts ? 'none' : '';
  const planHead = document.getElementById('sc-plan-head');
  if(planHead) planHead.style.display = noAccounts ? 'none' : '';
  const hintEl = document.querySelector('.sc-swipe-hint');
  if(hintEl) hintEl.style.display = noAccounts ? 'none' : '';
  if(noAccounts){
    return;
  }
  data.accounts.forEach(function(acc){
    const week = weekOf(acc.name);
    if(!week) return;
    const row = document.createElement('div');
    row.className = 'sc-account' + (acc.name === selected ? ' active' : '');

    const swatch = document.createElement('span');
    swatch.className = 'sc-swatch';
    swatch.style.background = week.color || acc.color || '#5E6AD2';

    const main = document.createElement('button');
    main.type = 'button';
    main.className = 'sc-account-main';
    const name = document.createElement('span');
    name.className = 'sc-name';
    name.textContent = acc.name;
    const sub = document.createElement('span');
    sub.className = 'sc-sub';
    sub.textContent = storedHours(week) + 'h \u00b7 ' + accountStatus(acc, week);
    main.append(name, sub);
    main.addEventListener('click', function(){ selectAccount(acc.name); });

    const run = document.createElement('span');
    run.className = 'sc-run';
    if(acc.running){
      run.classList.add('on');
      run.title = 'running';
    }else if(acc.exit_code != null && acc.exit_code !== 0){
      run.classList.add('err');
      run.title = 'stopped with an error';
    }else{
      run.title = 'off';
    }

    const toggleLabel = document.createElement('label');
    toggleLabel.className = 'sc-account-toggle';
    toggleLabel.title = 'Schedule ' + acc.name;
    const toggleBox = document.createElement('span');
    toggleBox.className = 'sc-switch';
    const toggle = document.createElement('input');
    toggle.type = 'checkbox';
    toggle.checked = !!week.enabled;
    toggle.setAttribute('aria-label', 'Schedule ' + acc.name);
    toggle.addEventListener('change', function(){
      toggleAccount(acc.name, toggle.checked);
    });
    const toggleKnob = document.createElement('span');
    toggleKnob.className = 'sc-knob';
    toggleBox.append(toggle, toggleKnob);
    toggleLabel.appendChild(toggleBox);

    row.append(swatch, main, run, toggleLabel);
    els.accounts.appendChild(row);
  });
}

function restoreRailFocus(index, kind){
  if(index < 0) return;
  const row = els.accounts.children[index];
  if(!row) return;
  const target = kind === 'input' ? row.querySelector('input') : row.querySelector('button');
  if(target) target.focus({preventScroll: true});
}

function accountStatus(acc, week){
  const causes = [];
  if(!acc.account_enabled) causes.push('account disabled on the Accounts page');
  if(!week.enabled) causes.push('this account is off');
  if(causes.length) return causes.join(' \u00b7 ');
  const elapsed = Math.max(0, (Date.now() - fetchedAt) / 1000);
  const left = acc.next_in == null ? null : Math.max(0, Number(acc.next_in) - elapsed);
  const startLeft = acc.next_start_in == null ? null : Math.max(0, Number(acc.next_start_in) - elapsed);
  if(acc.active_now){
    return left == null ? 'on now' : 'on now \u00b7 stops in ' + fmtAge(left);
  }
  if(!data.enabled){
    return startLeft == null ? 'off' : 'off \u00b7 next start in ' + fmtAge(startLeft);
  }
  return startLeft == null ? 'off now' : 'off now \u00b7 starts in ' + fmtAge(startLeft);
}

function tick(){
  if(!data) return;
  const current = nowParts();
  els.clock.textContent = DAY_SHORT[current.day] + ' ' + pad(current.hour) + ':' + pad(current.minute) + (data.timezone_label ? ' \u00b7 ' + data.timezone_label : '');
  if(current.day !== data.weekday){
    refresh();
    return;
  }
  if(nowLine && nowLine.isConnected){
    nowLine.style.left = (((current.hour * 60 + current.minute) / 1440) * 100) + '%';
  }
}

/* -- state changes ------------------------------------------------------- */

function selectAccount(name){
  if(!weeks.has(name)) return;
  selected = name;
  try{ localStorage.setItem('sc-account', name); }catch(e){}
  renderGrid();
  renderRail();
  renderToolbar();
}

function pushHistory(name){
  const week = weekOf(name);
  if(!week) return;
  history.push({name: name, week: cloneWeek(week)});
  if(history.length > 40) history.shift();
}

function markDirty(name){
  revision += 1;
  versions.set(name, revision);
  dirty.add(name);
  failedAccounts.delete(name);
  refreshSaveIndicator();
  if(saveTimers.has(name)) clearTimeout(saveTimers.get(name));
  const timer = setTimeout(function(){
    saveTimers.delete(name);
    saveWeek(name);
  }, 450);
  saveTimers.set(name, timer);
}

async function saveWeek(name){
  const week = weekOf(name);
  if(!week) return;
  const version = versions.get(name) || 0;
  pending.add(name);
  try{
    const result = await api('/api/schedule/week', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({
        account: name,
        enabled: week.enabled,
        color: week.color,
        days: week.days,
        hours: week.hours
      })
    });
    if((versions.get(name) || 0) === version){
      dirty.delete(name);
      failedAccounts.delete(name);
      if(result && result.week){
        const local = weekOf(name);
        if(local){
          local.enabled = !!result.week.enabled;
          local.color = result.week.color || local.color;
          local.days = result.week.days;
          local.hours = result.week.hours;
        }
      }
      refreshSaveIndicator();
      const pendingToast = toggleToasts.get(name);
      if(pendingToast){
        toggleToasts.delete(name);
        if(pendingToast.checked && pendingToast.disabled){
          toast(name + ' is disabled on the Accounts page', 'warn');
        }else{
          toast(name + ' schedule ' + (pendingToast.checked ? 'on' : 'off'), pendingToast.checked ? 'ok' : 'info');
        }
      }
      renderRail();
      renderSummary();
      renderToolbar();
    }
  }catch(e){
    dirty.add(name);
    toggleToasts.delete(name);
    const wasFailed = failedAccounts.has(name);
    failedAccounts.add(name);
    refreshSaveIndicator();
    if(!wasFailed){
      toast(e.message, 'error');
    }
  }finally{
    pending.delete(name);
    refreshSaveIndicator();
    if(dirty.has(name) && !saveTimers.has(name)){
      const timer = setTimeout(function(){
        saveTimers.delete(name);
        saveWeek(name);
      }, 8000);
      saveTimers.set(name, timer);
    }
  }
}

function toggleAccount(name, checked){
  const week = weekOf(name);
  if(!week) return;
  pushHistory(name);
  week.enabled = !!checked;
  markDirty(name);
  renderGrid();
  renderRail();
  renderToolbar();
  const acc = (data && data.accounts ? data.accounts : []).find(function(item){
    return item.name === name;
  });
  toggleToasts.set(name, {
    checked: !!checked,
    disabled: !!(acc && !acc.account_enabled)
  });
}

function toggleDay(day, checked){
  const week = weekOf(selected);
  if(!week) return;
  pushHistory(selected);
  week.days[day] = !!checked;
  markDirty(selected);
  renderAll();
}

function clearDay(day){
  const week = weekOf(selected);
  if(!week) return;
  let any = false;
  for(let hour = 0; hour < 24; hour += 1){
    if(week.hours[day][hour]) any = true;
  }
  if(!any){
    toast('Nothing to clear on ' + DAY_NAMES[day], 'info');
    return;
  }
  pushHistory(selected);
  week.hours[day] = new Array(24).fill(false);
  markDirty(selected);
  renderAll();
  toast(DAY_NAMES[day] + ' cleared', 'info');
}

async function clearWeek(){
  const week = weekOf(selected);
  if(!week) return;
  let any = false;
  for(let day = 0; day < 7; day += 1){
    for(let hour = 0; hour < 24; hour += 1){
      if(week.hours[day][hour]) any = true;
    }
  }
  if(!any){
    toast('Nothing to clear', 'info');
    return;
  }
  if(!(await window.confirmDialog('Clear every active hour for ' + selected + '?','Clear week'))) return;
  pushHistory(selected);
  const rows = [];
  for(let day = 0; day < 7; day += 1) rows.push(new Array(24).fill(false));
  week.hours = rows;
  markDirty(selected);
  renderAll();
  toast('Week cleared', 'info');
}

function undo(){
  const entry = history.pop();
  if(!entry) return;
  if(!weeks.has(entry.name)) return;
  weeks.set(entry.name, entry.week);
  selected = entry.name;
  markDirty(entry.name);
  renderAll();
  toast('Undone', 'info');
}

/* -- painting ------------------------------------------------------------ */

function cellHit(event){
  const stack = document.elementsFromPoint ? document.elementsFromPoint(event.clientX, event.clientY) : [];
  const topEl = stack[0];
  const topBlock = topEl && topEl.closest ? topEl.closest('.sc-block') : null;
  if(topBlock && topBlock.dataset.account !== selected) return null;
  for(const el of stack){
    const cell = el && el.closest ? el.closest('.sc-cell') : null;
    if(cell) return {day: Number(cell.dataset.day), hour: Number(cell.dataset.hour)};
  }
  const target = event.target;
  const block = target && target.closest ? target.closest('.sc-block') : null;
  if(block && block.dataset.account === selected){
    const track = block.closest('.sc-track');
    if(track && event.clientX !== undefined){
      const rect = track.getBoundingClientRect();
      const hour = Math.min(23, Math.max(0, Math.floor((event.clientX - rect.left) / rect.width * 24)));
      return {day: Number(track.dataset.day), hour: hour};
    }
  }
  return null;
}

function applyPaint(day, hour){
  const week = weekOf(selected);
  if(!week || !paint) return;
  if(!!week.hours[day][hour] === paint.value) return;
  week.hours[day][hour] = paint.value;
  markDirty(selected);
  const cell = gridEl.querySelector(
    '.sc-cell[data-day="' + day + '"][data-hour="' + hour + '"]'
  );
  if(cell){
    cell.classList.toggle('on', paint.value);
    cell.setAttribute('aria-pressed', paint.value ? 'true' : 'false');
  }
  renderDayBlocks(day);
  const sub = document.getElementById('sc-sub-' + day);
  if(sub) renderDaySub(day, sub);
}

function endPaint(){
  if(!paint) return;
  paint = null;
  document.body.classList.remove('sc-painting');
  renderRail();
  renderToolbar();
  renderSummary();
}

/* -- data ---------------------------------------------------------------- */

async function refresh(){
  if(document.hidden) return;
  try{
    const next = await api('/api/schedule?t=' + Date.now());
    const previous = weeks;
    const merged = new Map();
    (next.accounts || []).forEach(function(acc){
      const local = previous.get(acc.name);
      if((dirty.has(acc.name) || pending.has(acc.name)) && local){
        merged.set(acc.name, local);
        return;
      }
      merged.set(acc.name, {
        enabled: !!acc.week_enabled,
        color: acc.color,
        days: acc.days.slice(),
        hours: acc.hours.map(function(row){ return row.slice(); })
      });
    });
    weeks = merged;
    data = next;
    fetchedAt = Date.now();
    readFailed = false;
    if(!selected || !weeks.has(selected)){
      let stored = null;
      try{ stored = localStorage.getItem('sc-account'); }catch(e){}
      selected = stored && weeks.has(stored)
        ? stored
        : (weeks.keys().next().value || null);
    }
    if(paint){
      renderRail();
    }else{
      renderAll();
    }
    refreshSaveIndicator();
    if(els.updated){
      els.updated.textContent = 'updated ' + new Date().toLocaleTimeString([], {hour12: false});
    }
  }catch(e){
    if(!readFailed){
      readFailed = true;
      setSave('read failed', 'err');
      toast(e.message, 'error');
    }
  }
}

/* -- boot ---------------------------------------------------------------- */

function boot(){
  const scroller = document.querySelector('.sc-scroll');
  if(scroller){
    const fadeScroll = function(){
      const max = scroller.scrollWidth - scroller.clientWidth;
      if(max <= 4){ scroller.dataset.fade = 'none'; return; }
      const l = scroller.scrollLeft > 4;
      const r = scroller.scrollLeft < max - 4;
      scroller.dataset.fade = l && r ? 'both' : (l ? 'left' : 'right');
    };
    fadeScroll();
    scroller.addEventListener('scroll', fadeScroll, {passive: true});
    window.addEventListener('resize', fadeScroll);
  }
  els.undo.addEventListener('click', undo);
  els.clear.addEventListener('click', clearWeek);

  let pendingPaint = null;
  let lastPointerPaint = null;
  gridEl.addEventListener('pointerdown', function(event){
    if(event.button !== 0 || !selected) return;
    const hit = cellHit(event);
    if(!hit) return;
    const week = weekOf(selected);
    if(!week) return;
    pendingPaint = {day: hit.day, hour: hit.hour, x: event.clientX, y: event.clientY, value: !week.hours[hit.day][hit.hour]};
    if(event.target && event.target.releasePointerCapture){
      try{ event.target.releasePointerCapture(event.pointerId); }catch(e){}
    }
  });
  gridEl.addEventListener('pointermove', function(event){
    if(!pendingPaint || paint) return;
    const moved = Math.abs(event.clientX - pendingPaint.x) + Math.abs(event.clientY - pendingPaint.y);
    if(event.pointerType === 'touch'){
      if(moved <= 8) return;
    }else if(moved < 10){
      return;
    }
    const week = weekOf(selected);
    if(!week){ pendingPaint = null; return; }
    event.preventDefault();
    pushHistory(selected);
    paint = {value: pendingPaint.value};
    document.body.classList.add('sc-painting');
    applyPaint(pendingPaint.day, pendingPaint.hour);
    pendingPaint = null;
    const hit = cellHit(event);
    if(hit) applyPaint(hit.day, hit.hour);
  });
  gridEl.addEventListener('pointerover', function(event){
    if(!paint) return;
    const hit = cellHit(event);
    if(hit) applyPaint(hit.day, hit.hour);
  });
  gridEl.addEventListener('click', function(event){
    if(event.detail !== 0) return;
    const quickHit = cellHit(event);
    if(quickHit && lastPointerPaint && quickHit.day === lastPointerPaint.day && quickHit.hour === lastPointerPaint.hour && Date.now() - lastPointerPaint.at < 600) return;
    const hit = cellHit(event);
    if(!hit || !selected) return;
    const week = weekOf(selected);
    if(!week) return;
    pushHistory(selected);
    paint = {value: !week.hours[hit.day][hit.hour]};
    applyPaint(hit.day, hit.hour);
    endPaint();
  });
  document.addEventListener('pointerup', function(event){
    if(pendingPaint){
      const week = weekOf(selected);
      if(week){
        const tapHit = cellHit(event);
        if(tapHit){
          pushHistory(selected);
          paint = {value: pendingPaint.value};
          document.body.classList.add('sc-painting');
          applyPaint(pendingPaint.day, pendingPaint.hour);
          lastPointerPaint = {day: pendingPaint.day, hour: pendingPaint.hour, at: Date.now()};
        }
      }
      pendingPaint = null;
    }
    endPaint();
  });
  document.addEventListener('pointercancel', function(){
    pendingPaint = null;
    endPaint();
  });
  gridEl.addEventListener('keydown', function(event){
    const cell = event.target && event.target.closest ? event.target.closest('.sc-cell') : null;
    if(!cell) return;
    let day = Number(cell.dataset.day);
    let hour = Number(cell.dataset.hour);
    if(event.key === 'ArrowLeft') hour = Math.max(0, hour - 1);
    else if(event.key === 'ArrowRight') hour = Math.min(23, hour + 1);
    else if(event.key === 'ArrowUp') day = Math.max(0, day - 1);
    else if(event.key === 'ArrowDown') day = Math.min(6, day + 1);
    else if(event.key === 'Home') hour = 0;
    else if(event.key === 'End') hour = 23;
    else return;
    event.preventDefault();
    const target = gridEl.querySelector('.sc-cell[data-day="' + day + '"][data-hour="' + hour + '"]');
    if(target){
      cell.tabIndex = -1;
      target.tabIndex = 0;
      target.focus({preventScroll: true});
    }
  });

  document.addEventListener('keydown', function(event){
    const target = document.activeElement;
    const tag = target ? target.tagName : '';
    const isCheckbox = tag === 'INPUT' && target.type === 'checkbox';
    if((event.ctrlKey || event.metaKey) && !event.shiftKey
       && String(event.key).toLowerCase() === 'z'
       && (isCheckbox || !['INPUT','SELECT','TEXTAREA'].includes(tag))){
      event.preventDefault();
      undo();
    }
  });
  document.addEventListener('visibilitychange', function(){
    if(!document.hidden) refresh();
  });

  setInterval(refresh, REFRESH_MS);
  setInterval(tick, 1000);
  refresh();
}

boot();

})();
"""


def register(app, dashboard) -> None:
    """Register the Schedule page and its guarded routes."""
    webui.register(webui.Page(
        slug="schedule",
        title="Schedule",
        nav="Schedule",
        body=_BODY,
        script=_SCRIPT,
        order=86,
        admin=True,
    ))

    async def state(request):
        return await handle_state(request, dashboard)

    async def week(request):
        return await handle_week(request, dashboard)

    app.router.add_get("/api/schedule", dashboard.guard(state))
    app.router.add_post("/api/schedule/week", dashboard.guard(week))
