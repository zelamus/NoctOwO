"""webui/gambling.py — the Gambling page and its API.

The page shows the session ledger, the next bet and the active stop rule.
Gambling settings live in Settings at ``/config?section=Gambling``.  Dry
run is the default.
"""

from __future__ import annotations

import logging

from aiohttp import web

import webui
from cogs.gambling import (
    Gambling,
    get_instance,
    next_bet,
    read_settings,
    stop_reason,
)
from core import config

log = logging.getLogger(__name__)

_EMPTY_LEDGER = {
    "bets": 0,
    "wins": 0,
    "losses": 0,
    "pushes": 0,
    "net": 0,
    "best_streak": 0,
    "worst_streak": 0,
    "day_net": 0,
    "session_net": 0,
}

_BODY = """\
<div class="page-head">
  <div>
    <h1 class="page-title">Gambling</h1>
    <p class="page-sub">The bot bets cowoncy on coinflip, slots or blackjack. Dry run logs the bet and sends nothing.</p>
  </div>
  <div class="page-actions">
    <span class="status-pill waiting" id="gb-pill">idle</span>
    <span class="badge" id="gb-mode">dry run</span>
    <span class="as-of" id="gb-updated">not read yet</span>
  </div>
</div>

<div class="stat-grid">
  <div class="stat"><span>Next bet</span><b id="gb-next">&mdash;</b><small>cowoncy on the next round</small></div>
  <div class="stat"><span>Streak</span><b id="gb-streak">&mdash;</b><small>wins over losses</small></div>
  <div class="stat"><span>Session net</span><b id="gb-session">&mdash;</b><small>since the last reset</small></div>
</div>

<div class="app">
  <p class="settings-link-line col-12">Values for this page live in <a href="/config?section=Gambling">Settings &gt; Gambling</a>.</p>

  <section class="card col-12">
    <div class="card-head">
      <div>
        <div class="card-label">risk</div>
        <div class="card-sub">This page spends cowoncy. Gambling loses money over time.</div>
      </div>
      <div class="card-actions">
        <span class="badge warn">dry run is the default</span>
      </div>
    </div>
    <p class="page-sub">Turn dry run off only when you accept the loss. A stop rule sends nothing when a limit is reached.</p>
  </section>

  <section class="card col-6">
    <div class="card-head">
      <div>
        <div class="card-label">stop rule</div>
        <div class="card-sub">The bot sends no bet while a limit is reached.</div>
      </div>
      <div class="card-actions">
        <span class="badge ok" id="gb-stop-state">clear</span>
      </div>
    </div>
    <div class="kv-list">
      <div class="kv"><span>state</span><strong id="gb-stop">No stop rule is active.</strong></div>
      <div class="kv"><span>game</span><strong id="gb-active-game">&mdash;</strong></div>
      <div class="kv"><span>strategy</span><strong id="gb-active-strategy">&mdash;</strong></div>
    </div>
  </section>

  <section class="card col-7">
    <div class="card-head">
      <div>
        <div class="card-label">ledger</div>
        <div class="card-sub">Session and day counters from the cog.</div>
      </div>
    </div>
    <table class="table">
      <thead><tr><th>Counter</th><th class="num">Value</th></tr></thead>
      <tbody id="gb-ledger"></tbody>
    </table>
  </section>

  <section class="card col-5">
    <div class="card-head">
      <div>
        <div class="card-label">outcomes</div>
        <div class="card-sub">Bets by result in this session.</div>
      </div>
    </div>
    <div id="gb-outcomes" style="display:flex;justify-content:center;align-items:center;min-height:200px"></div>
  </section>

  <div class="card col-12 form-actions" style="margin-top:0">
    <button class="btn btn-primary" id="gb-run" type="button">Run one round</button>
    <button class="btn btn-ghost" id="gb-reset" type="button">Reset session</button>
    <span class="form-note" id="gb-result"></span>
  </div>
</div>
"""

_SCRIPT = r"""
(function(){
'use strict';

const ledgerHost = document.getElementById('gb-ledger');
if(!ledgerHost) return;

const nextEl = document.getElementById('gb-next');
const streakEl = document.getElementById('gb-streak');
const sessionEl = document.getElementById('gb-session');
const stopEl = document.getElementById('gb-stop');
const stopBadge = document.getElementById('gb-stop-state');
const resultLine = document.getElementById('gb-result');
const pill = document.getElementById('gb-pill');
const modeBadge = document.getElementById('gb-mode');
const updatedEl = document.getElementById('gb-updated');
const runBtn = document.getElementById('gb-run');
const resetBtn = document.getElementById('gb-reset');
const gameEl = document.getElementById('gb-active-game');
const strategyEl = document.getElementById('gb-active-strategy');
let busy = false;
let currentEnabled = false;
let currentDry = true;
let pollErrorShown = false;
let pollToastShown = false;

const ROWS = [
  ['Bets', 'bets'],
  ['Wins', 'wins'],
  ['Losses', 'losses'],
  ['Pushes', 'pushes'],
  ['Net', 'net'],
  ['Session net', 'session_net'],
  ['Day net', 'day_net'],
  ['Best streak', 'best_streak'],
  ['Worst streak', 'worst_streak']
];

function setText(el, value){
  if(!el) return;
  el.textContent = (value == null || value === '') ? '\u2014' : String(value);
}

function setResult(message, bad){
  if(!resultLine) return;
  resultLine.textContent = message || '';
  resultLine.className = 'form-note' + (bad ? ' err' : (message ? ' ok' : ''));
}

function signed(value){
  const n = Number(value);
  if(!Number.isFinite(n)) return '\u2014';
  return (n > 0 ? '+' : '') + fmtNum(n);
}

function renderLedger(ledger){
  ledgerHost.textContent = '';
  const data = (ledger && typeof ledger === 'object') ? ledger : {};
  ROWS.forEach(function(row){
    const tr = document.createElement('tr');
    const label = document.createElement('td');
    label.textContent = row[0];
    const value = document.createElement('td');
    value.className = 'num';
    const number = Number(data[row[1]] || 0);
    const isNet = row[1] === 'net' || row[1] === 'session_net'
      || row[1] === 'day_net';
    if(isNet){
      const chip = document.createElement('span');
      chip.className = 'badge ' + (number > 0 ? 'ok' : (number < 0 ? 'err' : ''));
      chip.textContent = signed(number);
      value.appendChild(chip);
    }else{
      value.textContent = fmtNum(number);
    }
    tr.append(label, value);
    ledgerHost.appendChild(tr);
  });
}

function renderOutcomes(ledger){
  const host = document.getElementById('gb-outcomes');
  if(!host || typeof chart === 'undefined') return;
  const data = (ledger && typeof ledger === 'object') ? ledger : {};
  chart.donut(host, [
    {label: 'wins', value: Number(data.wins) || 0, color: 'var(--green)'},
    {label: 'losses', value: Number(data.losses) || 0, color: 'var(--red)'},
    {label: 'pushes', value: Number(data.pushes) || 0, color: 'var(--ink-muted)'}
  ], {
    size: 150,
    center: fmtNum(data.bets || 0),
    centerLabel: 'bets',
    empty: 'No bets yet.'
  });
}

function renderStop(reason){
  if(stopEl){
    stopEl.textContent = reason
      ? 'Stop rule active: ' + reason + '. No bet will be sent.'
      : 'No stop rule is active.';
  }
  if(stopBadge){
    stopBadge.textContent = reason ? 'armed' : 'clear';
    stopBadge.className = 'badge ' + (reason ? 'err' : 'ok');
  }
}

function render(data){
  currentEnabled = !!data.enabled;
  currentDry = !!data.dry_run;
  if(pollErrorShown){ setResult('', false); pollErrorShown = false; }
  pollToastShown = false;
  setText(gameEl, data.game);
  setText(strategyEl, data.strategy);
  if(runBtn){
    runBtn.disabled = busy || !currentEnabled;
    runBtn.title = currentEnabled ? '' : 'Gambling is off';
    runBtn.textContent = currentEnabled ? 'Run one round' : 'Run one round (off)';
  }
  if(resetBtn) resetBtn.disabled = busy;
  setText(nextEl, fmtNum(data.next_bet));
  setText(streakEl, signed(data.streak || 0));
  const ledger = data.ledger || {};
  setText(sessionEl, signed(ledger.session_net || 0));
  if(pill){
    pill.textContent = data.enabled ? 'enabled' : 'paused';
    pill.className = 'status-pill ' + (data.enabled ? 'running' : 'waiting');
  }
  if(modeBadge){
    modeBadge.textContent = data.dry_run ? 'dry run' : 'live';
    modeBadge.className = 'badge ' + (data.dry_run ? 'accent' : 'err');
  }
  renderLedger(ledger);
  renderOutcomes(ledger);
  renderStop(data.stop_reason);
  if(updatedEl) updatedEl.textContent = 'updated ' + new Date().toLocaleTimeString([], {hour12: false});
}

async function refresh(){
  if(document.hidden) return;
  try{
    const data = await api('/api/gambling');
    render(data);
  }catch(e){
    pollErrorShown = true;
    setResult('Could not read state: ' + e.message, true);
    if(pill){ pill.textContent = 'Unread'; pill.className = 'status-pill waiting'; }
    if(!pollToastShown){
      pollToastShown = true;
      toast('Could not read state: ' + e.message, 'error');
    }
  }
}

async function run(){
  if(busy || !currentEnabled) return;
  if(!currentDry && !(await window.confirmDialog('Run one gambling round now?', 'Run one round'))) return;
  busy = true;
  if(runBtn) runBtn.disabled = true;
  if(resetBtn) resetBtn.disabled = true;
  setResult('Running\u2026', false);
  try{
    const data = await api('/api/gambling/run', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({})
    });
    const result = (data && data.result) || {};
    if(result.busy){
      const why = result.stop_reason || 'Busy: a gambling run is already active';
      setResult(why, true);
      toast(why, 'warn');
    }else if(result.stop_reason){
      setResult('Stopped: ' + result.stop_reason, true);
      toast('Stop rule active', 'warn');
    }else if(result.command){
      const sent = !!result.sent;
      const mode = result.dry_run ? 'dry run' : (sent ? 'sent' : 'send failed');
      setResult(result.command + ' (' + mode + ')', !result.dry_run && !sent);
      toast(result.dry_run ? 'Bet logged'
        : (sent ? 'Bet sent' : 'Send failed'),
        result.dry_run ? 'ok' : (sent ? 'ok' : 'error'));
    }else{
      setResult('No bet was built.', true);
      toast('No bet was built', 'warn');
    }
    await refresh();
  }catch(e){
    setResult(e.message, true);
    toast(e.message, 'error');
  }finally{
    busy = false;
    if(runBtn) runBtn.disabled = !currentEnabled;
    if(resetBtn) resetBtn.disabled = false;
  }
}

async function reset(){
  if(busy) return;
  if(!(await window.confirmDialog('Reset the gambling session counters?', 'Reset session'))) return;
  busy = true;
  if(runBtn) runBtn.disabled = true;
  if(resetBtn) resetBtn.disabled = true;
  try{
    await api('/api/gambling/reset', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({})
    });
    setResult('Session counters cleared.', false);
    toast('Session reset', 'ok');
    await refresh();
  }catch(e){
    setResult(e.message, true);
    toast(e.message, 'error');
  }finally{
    busy = false;
    if(runBtn) runBtn.disabled = !currentEnabled;
    if(resetBtn) resetBtn.disabled = false;
  }
}

document.getElementById('gb-run').addEventListener('click', run);
document.getElementById('gb-reset').addEventListener('click', reset);
document.addEventListener('visibilitychange', function(){
  if(!document.hidden) refresh();
});

window.pollEvery(refresh, __REFRESH_MS__)
refresh();

})();
"""


def _bad(message: str) -> web.Response:
    return web.json_response({"error": message}, status=400)


def _as_dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _cog(dashboard) -> Gambling | None:
    """Return the live Gambling cog, or None for a stub bot."""
    cog = get_instance()
    if isinstance(cog, Gambling):
        return cog
    bot = getattr(dashboard, "bot", None)
    getter = getattr(bot, "get_cog", None)
    if not callable(getter):
        return None
    try:
        candidate = getter("Gambling")
    except Exception:
        return None
    return candidate if isinstance(candidate, Gambling) else None


def _channel(dashboard):
    """Return the automation channel, or None when it is not resolved."""
    bot = getattr(dashboard, "bot", None)
    getter = getattr(bot, "get_channel", None)
    if not callable(getter):
        return None
    try:
        import main

        channel_id = int(getattr(main, "CHANNEL_ID", 0) or 0)
    except Exception:
        return None
    if not channel_id:
        return None
    try:
        return getter(channel_id)
    except Exception:
        return None


def _busy_reason() -> str:
    """Return why a live send must wait, or an empty string."""
    try:
        import main
    except Exception:
        return ""
    if getattr(main, "CAPTCHA_HOLD", False):
        return "the bot is holding for a captcha"
    if getattr(main, "RUN_PAUSED", False):
        return "the bot is paused"
    return ""


async def handle_state(request, dashboard=None) -> web.Response:
    """GET /api/gambling — settings, ledger, next bet and stop reason."""
    settings = read_settings()
    cog = _cog(dashboard)
    try:
        if cog is not None:
            ledger = cog.ledger()
            state = cog.state(settings)
        else:
            ledger = dict(_EMPTY_LEDGER)
            state = {
                "base_bet": settings["base_bet"],
                "streak": 0,
                "session_net": 0,
                "day_net": 0,
            }
        next_bet_value = next_bet(state, settings)
        stop_reason_value = stop_reason(state, settings)
        streak_value = int(state.get("streak", 0))
    except Exception:
        log.exception("gambling: could not read the cog state")
        return web.json_response(
            {"error": "state read failed"}, status=503
        )
    return web.json_response({
        "enabled": bool(config.get("gambling.enabled", False)),
        "dry_run": bool(config.get("gambling.dry_run", True)),
        "game": settings["game"],
        "strategy": settings["strategy"],
        "ledger": ledger,
        "next_bet": next_bet_value,
        "stop_reason": stop_reason_value,
        "streak": streak_value,
    })


async def handle_run(request, dashboard=None) -> web.Response:
    """POST /api/gambling/run — run one round, dry or live."""
    try:
        data = await request.json()
    except Exception:
        data = {}
    if not isinstance(data, dict):
        return _bad("body must be a JSON object")
    configured = bool(config.get("gambling.dry_run", True))
    requested = data.get("dry_run")
    if requested is not None and not isinstance(requested, bool):
        return _bad("dry_run must be true or false")
    dry_run = configured or bool(requested)
    cog = _cog(dashboard)
    if cog is None:
        return web.json_response(
            {"ok": False, "error": "the gambling cog is not loaded"}, status=503
        )
    if not bool(config.get("gambling.enabled", False)):
        return web.json_response(
            {"ok": False, "error": "gambling is disabled"}, status=409
        )
    channel = _channel(dashboard)
    if channel is None and not dry_run:
        return web.json_response(
            {"ok": False, "error": "channel not resolved"}, status=503
        )
    if not dry_run:
        reason = _busy_reason()
        if reason:
            return web.json_response({"ok": False, "error": reason}, status=409)
    try:
        result = await cog.run_once(channel, dry_run=dry_run)
    except Exception:
        log.exception("gambling: run failed")
        return web.json_response(
            {"ok": False, "error": "run failed"}, status=500
        )
    return web.json_response({"ok": True, "result": _as_dict(result)})


async def handle_reset(request, dashboard=None) -> web.Response:
    """POST /api/gambling/reset — clear the session counters."""
    cog = _cog(dashboard)
    if cog is None:
        return web.json_response(
            {"ok": False, "error": "the gambling cog is not loaded"}, status=503
        )
    try:
        ledger = cog.reset_session()
    except Exception:
        log.exception("gambling: reset failed")
        return web.json_response(
            {"ok": False, "error": "reset failed"}, status=500
        )
    return web.json_response({"ok": True, "ledger": ledger})


def register(app, dashboard) -> None:
    """Register the Gambling page and its guarded routes."""
    webui.register(webui.Page(
        slug="gambling",
        title="Gambling",
        nav="Gambling",
        body=_BODY,
        script=_SCRIPT,
        order=55,
        admin=True,
    ))

    async def state(request):
        return await handle_state(request, dashboard)

    async def run(request):
        return await handle_run(request, dashboard)

    async def reset(request):
        return await handle_reset(request, dashboard)

    app.router.add_get("/api/gambling", dashboard.guard(state))
    app.router.add_post("/api/gambling/run", dashboard.guard(run))
    app.router.add_post("/api/gambling/reset", dashboard.guard(reset))
