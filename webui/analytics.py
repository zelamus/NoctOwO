"""webui/analytics.py — the Analytics page and its JSON API.

The page reads the history that ``analytics.py`` writes to SQLite: commands,
cash snapshots, captcha results, quest results and gamble results.  Every
query is a blocking read, so one handler builds the whole payload in a worker
thread and never stalls the bot loop.

A history fault never becomes a 500.  The summary route answers 200 with
``{"degraded": true, "error": "..."}`` so the page can show a warning line.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
from typing import Any

from aiohttp import web

import webui
from cogs import analytics
from core import account

log = logging.getLogger(__name__)

DEFAULT_HOURS = 24
MIN_HOURS = 1
MAX_HOURS = 720
DAILY_DAYS = 30
MAX_ERROR_CHARS = 200


def clamp_hours(value: Any) -> int:
    """Return an hour count in 1..720, or 24 when the value is not a number."""
    try:
        hours = int(value)
    except (TypeError, ValueError):
        return DEFAULT_HOURS
    return max(MIN_HOURS, min(MAX_HOURS, hours))


ACCOUNT_RE = re.compile(r"^[a-z0-9_-]{1,64}$")


def clamp_account(value: Any) -> str | None:
    """Return one safe account slug, or None for all accounts."""
    text = str(value or "").strip().lower()
    if text in ("", "all"):
        return None
    return text if ACCOUNT_RE.fullmatch(text) else None


def _account_names() -> list[str]:
    """Return profile slugs plus history slugs plus this process slug."""
    names: set[str] = set()
    with contextlib.suppress(Exception):
        for profile in account.load():
            if ACCOUNT_RE.fullmatch(profile.name):
                names.add(profile.name)
    with contextlib.suppress(Exception):
        names.update(analytics.known_accounts())
    me = str(os.getenv("OWO_ACCOUNT_NAME", "") or "").strip().lower()
    if ACCOUNT_RE.fullmatch(me):
        names.add(me)
    if not names:
        names.add("main")
    return sorted(names)


def _short(text: Any) -> str:
    """Flatten and cut an error message for the page."""
    flat = " ".join(str(text or "").split())
    if not flat:
        flat = "analytics unavailable"
    if len(flat) <= MAX_ERROR_CHARS:
        return flat
    return flat[: MAX_ERROR_CHARS - 3].rstrip() + "..."


def _degraded(exc: BaseException) -> dict:
    """Build the degraded payload for one failure."""
    return {"degraded": True, "error": _short(exc)}


def _summary(hours: int, account: str | None = None) -> dict:
    """Build the summary payload.  Blocking; call it through ``to_thread``."""
    try:
        version = analytics.schema_version()
    except Exception as exc:
        log.warning("analytics page: schema check failed", exc_info=True)
        return _degraded(exc)

    try:
        payload = {
            "totals": analytics.totals(account),
            "cash": analytics.cash_series(hours, account=account),
            "commands": analytics.command_stats(hours, account),
            "buckets": analytics.command_buckets(hours, account),
            "captcha": analytics.captcha_stats(hours, account),
            "quests": analytics.quest_stats(hours, account),
            "gambling": analytics.gamble_stats(hours, account),
            "daily": analytics.daily_totals(DAILY_DAYS, account),
            "by_account": analytics.account_stats(hours),
            "accounts": _account_names(),
            "account": account or "all",
        }
    except Exception as exc:
        log.warning("analytics page: query failed", exc_info=True)
        return _degraded(exc)

    payload["degraded"] = not version
    return payload


async def handle_summary(request, dashboard=None) -> web.Response:
    """GET /api/analytics/summary?hours=24&account=all — history for the page."""
    hours = clamp_hours(request.query.get("hours", DEFAULT_HOURS))
    selected = clamp_account(request.query.get("account", "all"))
    try:
        payload = await asyncio.to_thread(_summary, hours, selected)
    except Exception as exc:
        log.warning("analytics page: summary failed", exc_info=True)
        payload = _degraded(exc)
    return web.json_response(payload)


async def handle_flush(request, dashboard=None) -> web.Response:
    """POST /api/analytics/flush — commit the buffered rows now."""
    try:
        await asyncio.to_thread(analytics.flush)
    except Exception as exc:
        log.warning("analytics page: flush failed", exc_info=True)
        return web.json_response({"ok": False, "error": _short(exc)})
    return web.json_response({"ok": True})


_BODY = """\
<style>
.ov-main .stat-grid{grid-template-columns:repeat(3,minmax(0,1fr))}
@media(max-width:760px){.ov-main .stat-grid{grid-template-columns:1fr}}
</style>
<div class="page-head">
  <div>
    <h1 class="page-title">Analytics</h1>
    <p class="page-sub">History from the local SQLite database. Combined cash sums the latest recorded balance per account, including accounts offline now. Writes are buffered, so the newest rows can be one batch behind. The page reads again every 15 seconds while this tab is visible.</p>
  </div>
  <div class="page-actions">
    <select class="select" id="an-hours" aria-label="Time window">
      <option value="1">Last hour</option>
      <option value="6">Last 6 hours</option>
      <option value="24" selected>Last 24 hours</option>
      <option value="168">Last 7 days</option>
      <option value="720">Last 30 days</option>
    </select>
    <button class="btn btn-ghost btn-sm" id="an-flush" type="button">Flush buffer</button>
    <span class="as-of" id="an-meta">not read yet</span>
  </div>
</div>

<p class="settings-link-line col-12">Values for this page live in <a href="/config?section=Analytics">Settings &gt; Analytics</a>.</p>

<div class="card" id="an-degraded" hidden>
  <div class="card-label">history warning</div>
  <p class="page-sub" id="an-degraded-text"></p>
</div>

<div class="ov-shell">
  <aside class="acct-rail" id="an-rail" aria-label="Accounts"></aside>
  <div class="ov-main">

<div class="stat-grid">
  <div class="stat"><span><i data-lucide="terminal"></i>Total commands</span><b id="an-kpi-commands">&mdash;</b><small id="an-kpi-commands-sub">all time</small></div>
  <div class="stat"><span><i data-lucide="circle-check"></i>Success rate</span><b id="an-kpi-rate">&mdash;</b><small id="an-kpi-rate-sub">this window</small></div>
  <div class="stat"><span><i data-lucide="banknote"></i>Cash now</span><b id="an-kpi-cash">&mdash;</b><small class="delta" id="an-kpi-cash-sub">this window</small></div>
  <div class="stat"><span><i data-lucide="shield-check"></i>Captcha solved</span><b id="an-kpi-captcha">&mdash;</b><small id="an-kpi-captcha-sub">this window</small></div>
  <div class="stat"><span><i data-lucide="scroll-text"></i>Quests done</span><b id="an-kpi-quests">&mdash;</b><small id="an-kpi-quests-sub">this window</small></div>
  <div class="stat"><span><i data-lucide="dices"></i>Gambling net</span><b id="an-kpi-gambling">&mdash;</b><small id="an-kpi-gambling-sub">this window</small></div>
</div>

<div class="app">
  <section class="card col-8">
    <div class="card-head">
      <div>
        <div class="card-label"><i data-lucide="chart-line"></i>cash flow</div>
        <div class="card-sub">Balance at the end of each sample. Times shown in your local time.</div>
      </div>
      <div class="card-actions">
        <span class="badge" id="an-cash-delta" hidden></span>
      </div>
    </div>
    <div class="chart" id="an-cash" style="height:240px"></div>
    <div class="chart-legend">
      <span class="lg"><span class="sw" style="background:var(--accent)"></span>balance <b class="val" id="an-cash-now">&mdash;</b></span>
      <span class="lg">low <b class="val" id="an-cash-low">&mdash;</b></span>
      <span class="lg">high <b class="val" id="an-cash-high">&mdash;</b></span>
    </div>
  </section>

  <section class="card col-4">
    <div class="card-head">
      <div>
        <div class="card-label">activity mix</div>
        <div class="card-sub">Commands sent, by name.</div>
      </div>
    </div>
    <div class="chart-grid" style="grid-template-columns:1fr">
      <div id="an-mix" style="display:flex;justify-content:center"></div>
    </div>
    <div class="chart-legend" id="an-mix-legend"></div>
  </section>

  <section class="card col-8">
    <div class="card-head">
      <div>
        <div class="card-label"><i data-lucide="crosshair"></i>automation rate</div>
        <div class="card-sub">Hunts and battles per time bucket. Times shown in your local time.</div>
      </div>
      <div class="card-actions">
        <span class="badge accent" id="an-hunt-total">0 hunts</span>
        <span class="badge" style="color:var(--amber);border-color:rgba(245,177,76,0.35)" id="an-battle-total">0 battles</span>
      </div>
    </div>
    <div class="chart" id="an-timeline" style="height:210px"></div>
    <div class="chart-legend">
      <span class="lg"><span class="sw" style="background:var(--accent)"></span>hunts <b class="val" id="an-hunts-val">0</b></span>
      <span class="lg"><span class="sw" style="background:var(--amber)"></span>battles <b class="val" id="an-battles-val">0</b></span>
    </div>
  </section>

  <section class="card col-4">
    <div class="card-head">
      <div>
        <div class="card-label">reliability</div>
        <div class="card-sub">Command results in this window.</div>
      </div>
    </div>
    <div id="an-health" style="display:flex;justify-content:center"></div>
    <div class="kv-list" style="margin-top:8px">
      <div class="kv"><span>captcha solve</span><strong id="an-health-captcha">&mdash;</strong></div>
      <div class="kv"><span>quests done</span><strong id="an-health-quests">&mdash;</strong></div>
      <div class="kv"><span>avg latency</span><strong id="an-health-latency">&mdash;</strong></div>
    </div>
  </section>

  <section class="card col-6">
    <div class="card-head">
      <div>
        <div class="card-label"><i data-lucide="crosshair"></i>autohunt — this account</div>
        <div class="card-sub">Live autohunt state for this account.</div>
      </div>
      <div class="card-actions">
        <span class="badge" id="an-autohunt-state">&mdash;</span>
      </div>
    </div>
    <div class="kv-list" style="margin-top:8px">
      <div class="kv"><span>remaining</span><strong id="an-autohunt-remaining">&mdash;</strong></div>
      <div class="kv"><span>captcha kind</span><strong id="an-autohunt-captcha">&mdash;</strong></div>
      <div class="kv"><span>cycle</span><strong id="an-autohunt-cycle">&mdash;</strong></div>
    </div>
  </section>

  <section class="card col-6">
    <div class="card-head">
      <div>
        <div class="card-label"><i data-lucide="gift"></i>giveaway — this account</div>
        <div class="card-sub">Live giveaway state for this account.</div>
      </div>
      <div class="card-actions">
        <span class="badge" id="an-giveaway-state">&mdash;</span>
      </div>
    </div>
    <div class="kv-list" style="margin-top:8px">
      <div class="kv"><span>watched channels</span><strong id="an-giveaway-watched">&mdash;</strong></div>
      <div class="kv"><span>joined</span><strong id="an-giveaway-joined">&mdash;</strong></div>
      <div class="kv"><span>click delay</span><strong id="an-giveaway-delay">&mdash;</strong></div>
      <div class="kv"><span>last joined</span><strong id="an-giveaway-last">&mdash;</strong></div>
    </div>
  </section>

  <section class="card col-12">
    <div class="card-head">
      <div>
        <div class="card-label">daily totals</div>
        <div class="card-sub">The last seven days of recorded history.</div>
      </div>
    </div>
    <table class="table">
      <thead><tr>
        <th>Day</th><th class="num">Commands</th><th class="num">Net cash</th>
        <th class="num">Gambles</th><th>Trend</th>
      </tr></thead>
      <tbody id="an-daily"></tbody>
    </table>
  </section>

  <section class="card col-7">
    <div class="card-head">
      <div>
        <div class="card-label">commands</div>
        <div class="card-sub">The ten most used commands in this window.</div>
      </div>
    </div>
    <table class="table">
      <thead><tr>
        <th>Command</th><th class="num">Count</th><th>Share</th>
        <th class="num">OK</th><th class="num">Avg ms</th>
      </tr></thead>
      <tbody id="an-commands"></tbody>
    </table>
  </section>

  <div class="col-5 stack">
  <section class="card">
    <div class="card-head">
      <div>
        <div class="card-label">quests</div>
        <div class="card-sub">Completion by quest kind.</div>
      </div>
    </div>
    <table class="table">
      <thead><tr>
        <th>Kind</th><th class="num">Count</th><th class="num">Done</th>
        <th class="num">Rerolls</th><th class="num">Rate</th>
      </tr></thead>
      <tbody id="an-quests"></tbody>
    </table>
  </section>
  <section class="card">
    <div class="card-head">
      <div>
        <div class="card-label">captcha</div>
        <div class="card-sub">Solver results by kind.</div>
      </div>
    </div>
    <table class="table">
      <thead><tr>
        <th>Kind</th><th>Solver</th><th class="num">Count</th>
        <th class="num">Solved</th><th class="num">Conf.</th>
      </tr></thead>
      <tbody id="an-captcha"></tbody>
    </table>
  </section>
  </div>
  </div>
</div>

<section class="card col-12" id="an-compare-card" hidden>
  <div class="card-head">
    <div>
      <div class="card-label">accounts compared</div>
      <div class="card-sub">Window counters per account, except cash now, which is the lifetime latest balance. Select a row name to open that account.</div>
    </div>
    <span class="badge" id="an-compare-badge">all accounts</span>
  </div>
  <table class="table">
    <thead><tr>
      <th>Account</th><th class="num">Commands</th><th class="num">Hunts</th>
      <th class="num">Cash now</th><th class="num">Cash delta</th>
      <th class="num">Captcha</th><th class="num">Quests done</th><th class="num">Gamble net</th>
    </tr></thead>
    <tbody id="an-compare"></tbody>
  </table>
</section>
"""

_SCRIPT = r"""
(function(){
'use strict';

const hoursSel = document.getElementById('an-hours');
const railEl = document.getElementById('an-rail');
const compareCard = document.getElementById('an-compare-card');
const compareBody = document.getElementById('an-compare');
const flushBtn = document.getElementById('an-flush');
const metaEl = document.getElementById('an-meta');
const degradedEl = document.getElementById('an-degraded');
const degradedText = document.getElementById('an-degraded-text');

if(!hoursSel || !flushBtn) return;

const DASH = '\u2014';
let busy = false;
let selectedAccount = 'all';
try{ selectedAccount = window.localStorage.getItem('an-account') || 'all'; }catch(e){}
let accountsList = [];
let byAccountRows = [];
let liveNames = {};
let liveOrder = [];
let liveCash = {};
let liveTotalCash = null;
let statusData = null;
let giveawayData = null;

function storeSet(key, value){ try{ window.localStorage.setItem(key, value); }catch(e){} }
function accountHue(label){
  let total = 0;
  const text = String(label || '');
  for(let i = 0; i < text.length; i++) total += text.charCodeAt(i);
  return total % 360;
}
function initialsOf(label){
  const parts = String(label || '?').split(/[\s_-]+/).filter(Boolean);
  return (parts.slice(0, 2).map(w => w.charAt(0)).join('') || '?').toUpperCase();
}
function compactCash(n){
  const v = Number(n) || 0;
  const abs = Math.abs(v);
  if(abs >= 1e6) return (v / 1e6).toFixed(2) + 'M';
  if(abs >= 1e3) return (v / 1e3).toFixed(1) + 'k';
  return String(v);
}
function renderRail(){
  if(!railEl) return;
  const focusedAccount = document.activeElement && railEl.contains(document.activeElement)
    ? document.activeElement.dataset.account : null;
  railEl.textContent = '';
  const head = node('div', 'acct-rail-head', 'Accounts');
  railEl.appendChild(head);
  const find = name => byAccountRows.find(r => r.account === name) || {};
  const totalCash = byAccountRows.reduce((s, r) => s + (Number(r.cash_now) || 0), 0);
  const allBtn = document.createElement('button');
  allBtn.type = 'button';
  allBtn.className = 'acct-row' + (selectedAccount === 'all' ? ' is-active' : '');
  const allAva = node('span', 'acct-ava all-ava');
  const svgNs = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(svgNs, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('width', '18');
  svg.setAttribute('height', '18');
  svg.setAttribute('fill', 'none');
  svg.setAttribute('stroke', 'currentColor');
  svg.setAttribute('stroke-width', '1.6');
  ['M12 3 21 8l-9 5-9-5 9-5Z', 'm3 13 9 5 9-5'].forEach(d => {
    const path = document.createElementNS(svgNs, 'path');
    path.setAttribute('d', d);
    svg.appendChild(path);
  });
  allAva.appendChild(svg);
  const allMeta = node('span', 'acct-meta');
  allMeta.appendChild(node('span', 'acct-name', 'All accounts'));
  const allSub = node('span', 'acct-sub', accountsList.length + ' accounts');
  allSub.style.display = 'block';
  allMeta.appendChild(allSub);
  const allCash = node('span', 'acct-cash');
  const allCashVal = node('b', null, compactCash(liveTotalCash != null ? liveTotalCash : totalCash));
  allCash.appendChild(allCashVal);
  allCash.appendChild(document.createTextNode(liveTotalCash != null ? 'live' : 'combined'));
  allBtn.append(allAva, allMeta, allCash);
  allBtn.dataset.account = 'all';
  railEl.appendChild(allBtn);
  const ordered = liveOrder.filter(n => accountsList.indexOf(n) >= 0)
    .concat(accountsList.filter(n => liveOrder.indexOf(n) < 0));
  ordered.forEach(name => {
    const row = find(name);
    const label = liveNames[name] || name;
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'acct-row' + (selectedAccount === name ? ' is-active' : '');
    const ava = node('span', 'acct-ava', initialsOf(label));
    ava.style.background = 'hsl(' + accountHue(name) + ' 42% 30%)';
    const dot = node('span', 'acct-dot' + (Number(row.commands) ? ' on' : ''));
    ava.appendChild(dot);
    const meta = node('span', 'acct-meta');
    const nameEl = node('span', 'acct-name', label);
    nameEl.title = label;
    meta.appendChild(nameEl);
    const cmd = Number(row.commands) || 0;
    const sub = node('span', 'acct-sub', cmd ? fmtNum(cmd) + ' cmds' : 'no rows');
    sub.style.display = 'block';
    meta.appendChild(sub);
    const cash = node('span', 'acct-cash');
    const liveRow = liveCash[name];
    if(liveRow && liveRow.online){
      cash.appendChild(node('b', null, compactCash(liveRow.cash)));
      cash.appendChild(document.createTextNode(fmtNum(liveRow.share) + '% cash'));
    }else if(liveRow){
      cash.appendChild(node('b', null, 'offline'));
      cash.appendChild(document.createTextNode('history ' + compactCash(row.cash_now)));
    }else{
      cash.appendChild(node('b', null, row.cash_now == null ? DASH : compactCash(row.cash_now)));
      cash.appendChild(document.createTextNode('cash'));
    }
    btn.append(ava, meta, cash);
    btn.dataset.account = name;
    railEl.appendChild(btn);
  });
  const foot = node('div', 'acct-rail-foot', 'History totals use the latest balance per account, including accounts offline now. Rows before tracking read as main.');
  railEl.appendChild(foot);
  if(focusedAccount != null){
    requestAnimationFrame(function(){
      const rows = railEl.querySelectorAll('[data-account]');
      for(let i = 0; i < rows.length; i++){
        if(rows[i].dataset.account === focusedAccount){
          rows[i].focus({preventScroll: true});
          break;
        }
      }
    });
  }
}
function renderCompare(data){
  if(!compareCard || !compareBody) return;
  byAccountRows = Array.isArray(data && data.by_account) ? data.by_account : [];
  const isAll = selectedAccount === 'all';
  compareCard.hidden = !isAll;
  const badge = document.getElementById('an-compare-badge');
  if(badge) badge.textContent = isAll ? 'all accounts' : selectedAccount;
  if(!isAll){ compareBody.textContent = ''; return; }
  compareBody.textContent = '';
  if(!byAccountRows.length){
    const tr = node('tr');
    const td = node('td', 'card-null', 'No per-account rows in this window.');
    td.colSpan = 8;
    tr.appendChild(td);
    compareBody.appendChild(tr);
    return;
  }
  byAccountRows.forEach(item => {
    const tr = document.createElement('tr');
    const nameCell = node('td');
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'btn btn-ghost btn-sm';
    btn.textContent = String(liveNames[item.account] || item.account || '');
    btn.title = String(item.account || '');
    btn.dataset.account = String(item.account || '');
    nameCell.appendChild(btn);
    tr.appendChild(nameCell);
    const cells = [
      {text: fmtNum(item.commands), cls: 'num'},
      {text: fmtNum(item.hunts), cls: 'num'},
      {text: fmtNum(item.cash_now), cls: 'num'},
      {text: signed(item.cash_delta), cls: 'num'},
      {text: fmtNum(item.captcha_solved) + ' / ' + fmtNum(item.captchas), cls: 'num'},
      {text: fmtNum(item.quests_done) + ' / ' + fmtNum(item.quests), cls: 'num'},
      {text: signed(item.gamble_net), cls: 'num'}
    ];
    cells.forEach(cell => {
      const td = node('td', cell.cls || '');
      td.textContent = cell.text;
      tr.appendChild(td);
    });
    compareBody.appendChild(tr);
  });
}

function node(tag, cls, text){
  const item = document.createElement(tag);
  if(cls) item.className = cls;
  if(text != null) item.textContent = String(text);
  return item;
}

function setText(id, value){
  const el = document.getElementById(id);
  if(!el) return;
  el.textContent = (value == null || value === '') ? DASH : String(value);
}

function rate(ok, total){
  const count = Number(total) || 0;
  if(!count) return DASH;
  return (Math.round((Number(ok) || 0) * 1000 / count) / 10) + '%';
}

function signed(value){
  const n = Number(value) || 0;
  return (n > 0 ? '+' : '') + fmtNum(n);
}

function sum(rows, key){
  return (Array.isArray(rows) ? rows : []).reduce(function(total, row){
    return total + (Number(row && row[key]) || 0);
  }, 0);
}

function emptyRow(tbody, span, message){
  tbody.textContent = '';
  const tr = node('tr');
  const td = node('td', 'card-null', message || 'No rows in this window.');
  td.colSpan = span;
  tr.appendChild(td);
  tbody.appendChild(tr);
}

function row(tbody, cells){
  const tr = node('tr');
  cells.forEach(function(cell){
    const td = node('td', cell.cls || '');
    if(cell.node) td.appendChild(cell.node);
    else td.textContent = String(cell.text == null ? DASH : cell.text);
    tr.appendChild(td);
  });
  tbody.appendChild(tr);
}

function bar(value, max, color){
  const wrap = node('div', 'mini-bar');
  const fill = node('span');
  const share = max > 0 ? Math.max(2, Math.round((Number(value) || 0) / max * 100)) : 0;
  fill.style.width = share + '%';
  if(color) fill.style.background = color;
  wrap.appendChild(fill);
  return wrap;
}

function bucketLabel(iso, hours){
  const when = new Date(String(iso || ''));
  if(Number.isNaN(when.getTime())) return DASH;
  return Number(hours) > 72
    ? when.toLocaleDateString([], {month: '2-digit', day: '2-digit'})
    : when.toLocaleTimeString([], {hour: '2-digit', minute: '2-digit', hour12: false});
}

function legend(host, items){
  if(!host) return;
  host.textContent = '';
  items.forEach(function(item){
    const wrap = node('span', 'lg');
    const sw = node('span', 'sw');
    sw.style.background = item.color;
    wrap.appendChild(sw);
    wrap.appendChild(node('span', null, item.label + ' '));
    wrap.appendChild(node('b', 'val', item.value));
    host.appendChild(wrap);
  });
}

function renderKpi(data, hours){
  const totals = (data && data.totals) || {};
  const buckets = (data && data.buckets) || [];
  const commands = sum(buckets, 'commands');
  const ok = sum(buckets, 'ok');
  const cash = (data && data.cash) || [];
  const captcha = (data && data.captcha) || [];
  const quests = (data && data.quests) || [];
  const gambling = (data && data.gambling) || [];

  setText('an-kpi-commands', fmtNum(commands));
  setText('an-kpi-commands-sub', fmtNum(totals.commands) + ' all time');
  setText('an-kpi-rate', rate(ok, commands));
  setText('an-kpi-rate-sub', fmtNum(ok) + ' of ' + fmtNum(commands) + ' commands');

  const first = cash.length ? Number(cash[0] && cash[0].balance) || 0 : 0;
  const last = cash.length ? Number(cash[cash.length - 1] && cash[cash.length - 1].balance) || 0 : null;
  const hasCashNow = cash.length > 0 || (totals.cash_now != null && Number(totals.cash_now) !== 0);
  setText('an-kpi-cash', hasCashNow ? fmtNum(totals.cash_now) : DASH);
  const delta = cash.length > 1 ? last - first : 0;
  const cashSub = document.getElementById('an-kpi-cash-sub');
  if(cashSub){
    cashSub.textContent = cash.length > 1
      ? signed(delta) + ' this window' + (selectedAccount === 'all' ? ' · summed' : '')
      : 'waiting for a second sample';
    cashSub.className = 'delta' + (delta > 0 ? ' up' : (delta < 0 ? ' down' : ''));
  }

  const solved = sum(captcha, 'solved');
  const attempts = sum(captcha, 'count');
  setText('an-kpi-captcha', fmtNum(solved));
  setText('an-kpi-captcha-sub', fmtNum(attempts) + ' attempts');

  const done = sum(quests, 'done');
  const total = sum(quests, 'count');
  setText('an-kpi-quests', fmtNum(done));
  setText('an-kpi-quests-sub', fmtNum(total) + ' quests seen');

  const net = sum(gambling, 'net');
  setText('an-kpi-gambling', signed(net));
  setText('an-kpi-gambling-sub', fmtNum(sum(gambling, 'count')) + ' bets');

  const badge = document.getElementById('an-cash-delta');
  if(badge){
    badge.hidden = true;
    badge.textContent = '';
    badge.className = 'badge';
  }
  if(badge && cash.length > 1){
    badge.hidden = false;
    badge.textContent = signed(delta);
    badge.className = 'badge ' + (delta > 0 ? 'ok' : (delta < 0 ? 'err' : ''));
  }
  setText('an-cash-now', last == null ? DASH : fmtNum(last));
  if(cash.length){
    const values = cash.map(function(point){ return Number(point && point.balance) || 0; });
    setText('an-cash-low', fmtNum(Math.min.apply(null, values)));
    setText('an-cash-high', fmtNum(Math.max.apply(null, values)));
  }else{
    setText('an-cash-low', DASH);
    setText('an-cash-high', DASH);
  }
  return {commands: commands, ok: ok, cash: cash, captcha: captcha, quests: quests};
}

function renderCash(cash, hours){
  const host = document.getElementById('an-cash');
  if(!host) return;
  chart.line(host, cash, {
    height: 240,
    yFormat: function(value){ return chart.fmtShort(value, 2); },
    xFormat: function(point){ return bucketLabel(point && point.t, hours); },
    empty: 'No cash samples in this window.'
  });
}

function renderMix(commands){
  const host = document.getElementById('an-mix');
  const legendHost = document.getElementById('an-mix-legend');
  if(!host) return;
  const rows = (Array.isArray(commands) ? commands : []).slice(0, 5);
  const colors = ['var(--accent)', 'var(--green)', 'var(--amber)', 'var(--pink)', 'var(--cyan)'];
  const colorFor = function(row, index){
    const name = String(row.name || '').toLowerCase();
    if(name === 'wh') return 'var(--accent)';
    if(name === 'wb') return 'var(--amber)';
    return colors[index % colors.length];
  };
  const slices = rows.map(function(row, index){
    return {label: String(row.name || ''), value: Number(row.count) || 0, color: colorFor(row, index)};
  });
  const shown = slices.reduce(function(total, slice){ return total + slice.value; }, 0);
  const all = (Array.isArray(commands) ? commands : []).reduce(function(total, row){
    return total + (Number(row.count) || 0);
  }, 0);
  if(all > shown) slices.push({label: 'other', value: all - shown, color: 'var(--ink-muted)'});
  chart.donut(host, slices, {
    size: 158,
    center: chart.fmtShort(all),
    centerLabel: 'commands',
    empty: 'No commands yet.'
  });
  legend(legendHost, slices.map(function(slice){
    return {label: slice.label, value: chart.fmtShort(slice.value), color: slice.color};
  }));
}

function renderTimeline(buckets, hours){
  const host = document.getElementById('an-timeline');
  if(!host) return;
  const rows = (Array.isArray(buckets) ? buckets : []).map(function(bucket){
    return {
      label: bucketLabel(bucket.t, hours),
      value: Number(bucket.hunts) || 0,
      value2: Number(bucket.battles) || 0
    };
  });
  chart.bars(host, rows, {
    height: 210,
    maxBar: 18,
    color2: 'var(--amber)',
    empty: 'No commands in this window.'
  });
  setText('an-hunts-val', fmtNum(sum(buckets, 'hunts')));
  setText('an-battles-val', fmtNum(sum(buckets, 'battles')));
  setText('an-hunt-total', fmtNum(sum(buckets, 'hunts')) + ' hunts');
  setText('an-battle-total', fmtNum(sum(buckets, 'battles')) + ' battles');
}

function renderHealth(stats, captcha, quests){
  const host = document.getElementById('an-health');
  if(!host) return;
  const failed = Math.max(0, (stats.commands || 0) - (stats.ok || 0));
  chart.donut(host, [
    {label: 'ok', value: stats.ok || 0, color: 'var(--green)'},
    {label: 'failed', value: failed, color: 'var(--red)'}
  ], {
    size: 132,
    center: rate(stats.ok, stats.commands),
    centerLabel: 'success',
    empty: 'No commands yet.'
  });
  setText('an-health-captcha', rate(sum(captcha, 'solved'), sum(captcha, 'count')));
  setText('an-health-quests', rate(sum(quests, 'done'), sum(quests, 'count')));
  const latency = (Array.isArray(stats.rows) ? stats.rows : []);
  let weighted = 0, weight = 0;
  latency.forEach(function(row){
    const count = Number(row && row.count) || 0;
    weighted += (Number(row && row.avg_latency_ms) || 0) * count;
    weight += count;
  });
  setText('an-health-latency', weight ? Math.round(weighted / weight) + ' ms' : DASH);
}

function renderDaily(days){
  const tbody = document.getElementById('an-daily');
  if(!tbody) return;
  const rows = (Array.isArray(days) ? days : []).slice(-7).reverse();
  if(!rows.length){
    emptyRow(tbody, 5, 'No daily totals yet.');
    return;
  }
  tbody.textContent = '';
  const peak = rows.reduce(function(max, row){
    return Math.max(max, Math.abs(Number(row && row.cash_delta) || 0));
  }, 1);
  rows.forEach(function(day){
    const delta = Number(day && day.cash_delta) || 0;
    row(tbody, [
      {text: String(day && day.day || '').slice(5)},
      {text: fmtNum(day && day.commands), cls: 'num'},
      {text: signed(delta), cls: 'num'},
      {text: fmtNum(day && day.gambles), cls: 'num'},
      {node: bar(Math.abs(delta), peak, delta < 0 ? 'var(--red)' : 'var(--green)')}
    ]);
  });
}

function renderQuests(quests){
  const tbody = document.getElementById('an-quests');
  if(!tbody) return;
  const rows = Array.isArray(quests) ? quests : [];
  if(!rows.length){
    emptyRow(tbody, 5, 'No quest rows yet.');
    return;
  }
  tbody.textContent = '';
  rows.forEach(function(quest){
    row(tbody, [
      {text: String(quest && quest.kind || '')},
      {text: fmtNum(quest && quest.count), cls: 'num'},
      {text: fmtNum(quest && quest.done), cls: 'num'},
      {text: fmtNum(quest && quest.rerolls), cls: 'num'},
      {text: rate(quest && quest.done, quest && quest.count), cls: 'num'}
    ]);
  });
}

function renderCommands(commands){
  const tbody = document.getElementById('an-commands');
  if(!tbody) return;
  const rows = Array.isArray(commands) ? commands : [];
  if(!rows.length){
    emptyRow(tbody, 5, 'No commands in this window.');
    return;
  }
  tbody.textContent = '';
  const peak = rows.reduce(function(max, row){
    return Math.max(max, Number(row && row.count) || 0);
  }, 1);
  rows.slice(0, 10).forEach(function(command){
    row(tbody, [
      {text: String(command && command.name || '')},
      {text: fmtNum(command && command.count), cls: 'num'},
      {node: bar(command && command.count, peak)},
      {text: rate(command && command.ok, command && command.count), cls: 'num'},
      {text: (Number(command && command.avg_latency_ms) || 0).toFixed(0), cls: 'num'}
    ]);
  });
}

function renderCaptcha(captcha){
  const tbody = document.getElementById('an-captcha');
  if(!tbody) return;
  const rows = Array.isArray(captcha) ? captcha : [];
  if(!rows.length){
    emptyRow(tbody, 5, 'No captcha rows yet.');
    return;
  }
  tbody.textContent = '';
  rows.forEach(function(item){
    const confidence = item && item.avg_confidence;
    row(tbody, [
      {text: String(item && item.kind || '')},
      {text: String(item && item.solver || '')},
      {text: fmtNum(item && item.count), cls: 'num'},
      {text: fmtNum(item && item.solved), cls: 'num'},
      {text: confidence == null ? DASH : (Number(confidence) || 0).toFixed(2), cls: 'num'}
    ]);
  });
}

function renderAutohunt(data){
  const snap = data || {};
  const badge = document.getElementById('an-autohunt-state');
  if(!data){
    setText('an-autohunt-state', DASH);
    setText('an-autohunt-remaining', DASH);
    setText('an-autohunt-captcha', DASH);
    setText('an-autohunt-cycle', DASH);
    if(badge) badge.className = 'badge';
    return;
  }
  const running = !!snap.autohunt_running;
  setText('an-autohunt-state', running ? 'running' : 'waiting');
  if(badge) badge.className = 'badge' + (running ? ' accent' : '');
  const remaining = Number(snap.autohunt_remaining);
  setText('an-autohunt-remaining',
    snap.autohunt_remaining == null || !Number.isFinite(remaining)
      ? DASH : Math.ceil(remaining) + ' s');
  setText('an-autohunt-captcha', snap.captcha_kind || DASH);
  setText('an-autohunt-cycle', snap.cycle == null ? DASH : fmtNum(snap.cycle));
}

function renderGiveaway(data){
  const badge = document.getElementById('an-giveaway-state');
  if(!data){
    setText('an-giveaway-state', DASH);
    setText('an-giveaway-watched', DASH);
    setText('an-giveaway-joined', DASH);
    setText('an-giveaway-delay', DASH);
    setText('an-giveaway-last', DASH);
    if(badge) badge.className = 'badge';
    return;
  }
  const enabled = !!data.enabled;
  setText('an-giveaway-state', data.enabled == null ? DASH : (enabled ? 'enabled' : 'off'));
  if(badge) badge.className = 'badge' + (enabled ? ' accent' : '');
  const watched = Array.isArray(data.watched_channels)
    ? data.watched_channels
    : (Array.isArray(data.channel_ids) ? data.channel_ids : []);
  setText('an-giveaway-watched', fmtNum(watched.length));
  setText('an-giveaway-joined', data.joined_count == null ? DASH : fmtNum(data.joined_count));
  const delay = Array.isArray(data.click_delay_ms) ? data.click_delay_ms : [];
  setText('an-giveaway-delay', delay.length ? delay.join(' - ') + ' ms' : DASH);
  setText('an-giveaway-last', data.last_joined_title || DASH);
}

function render(data){
  if(data && Array.isArray(data.by_account)) byAccountRows = data.by_account;
  if(data && Array.isArray(data.accounts) && data.accounts.length){
    accountsList = data.accounts.slice();
    if(selectedAccount !== 'all' && accountsList.indexOf(selectedAccount) < 0) selectedAccount = 'all';
  }
  renderRail();
  renderCompare(data);
  const hours = clampHours(hoursSel.value);
  const stats = renderKpi(data, hours);
  stats.rows = (data && data.commands) || [];
  renderCash(stats.cash, hours);
  renderMix((data && data.commands) || []);
  renderTimeline((data && data.buckets) || [], hours);
  renderHealth(stats, stats.captcha, stats.quests);
  renderDaily(data && data.daily);
  renderQuests(data && data.quests);
  renderCommands(data && data.commands);
  renderCaptcha(data && data.captcha);
  renderAutohunt(statusData);
  renderGiveaway(giveawayData);

  if(data && data.degraded){
    degradedEl.hidden = false;
    degradedText.textContent = data.error
      ? 'The history database is not ready: ' + String(data.error)
      : 'The history database is not ready. No schema has been written yet.';
  }else{
    degradedEl.hidden = true;
    degradedText.textContent = '';
  }
  metaEl.textContent = 'updated ' + new Date().toLocaleTimeString([], {hour12: false});
}

async function refresh(){
  if(busy || document.hidden) return;
  busy = true;
  try{
    const hours = clampHours(hoursSel.value);
    const data = await api('/api/analytics/summary?hours='
      + encodeURIComponent(hours) + '&account='
      + encodeURIComponent(selectedAccount || 'all'));
    try{
      const live = await api('/api/overview/accounts');
      liveOrder = ((live && live.accounts) || []).map(r => r && r.name).filter(Boolean);
      const cashMap = {};
      ((live && live.accounts) || []).forEach(row => {
        if(row && row.name){
          cashMap[String(row.name)] = {
            cash: row.online ? Number((row.lean || {}).cash_balance) || 0 : null,
            share: Number(row.cash_share) || 0,
            online: !!row.online
          };
        }
      });
      if(Object.keys(cashMap).length) liveCash = cashMap;
      liveTotalCash = live && live.summary ? Number(live.summary.total_cash) || 0 : null;
      const map = {};
      ((live && live.accounts) || []).forEach(row => {
        if(row && row.name) map[String(row.name)] = String((row.lean && row.lean.discord_name) || row.name);
      });
      if(Object.keys(map).length) liveNames = map;
    }catch(e){}
    try{
      statusData = await api('/api/status');
    }catch(e){}
    try{
      giveawayData = await api('/api/giveaway');
    }catch(e){}
    render(data);
  }catch(e){
    metaEl.textContent = 'could not read analytics: ' + e.message;
    toast(e.message, 'error');
  }finally{
    busy = false;
  }
}

function clampHours(raw){
  const value = parseInt(raw, 10);
  if(!Number.isFinite(value)) return 24;
  return Math.max(1, Math.min(720, value));
}

async function flush(){
  flushBtn.disabled = true;
  try{
    const data = await api('/api/analytics/flush', {method: 'POST'});
    if(data && data.ok){
      toast('Buffer flushed', 'ok');
      refresh();
    }else{
      toast((data && data.error) || 'Flush failed', 'error');
    }
  }catch(e){
    toast(e.message, 'error');
  }finally{
    flushBtn.disabled = false;
  }
}

function selectAccount(name){
  selectedAccount = name || 'all';
  storeSet('an-account', selectedAccount);
  renderRail();
  refresh();
}
if(railEl) railEl.addEventListener('click', function(ev){
  const btn = ev.target && ev.target.closest ? ev.target.closest('.acct-row') : null;
  if(btn) selectAccount(btn.dataset.account || 'all');
});
if(compareBody) compareBody.addEventListener('click', function(ev){
  const btn = ev.target && ev.target.closest ? ev.target.closest('button[data-account]') : null;
  if(btn) selectAccount(btn.dataset.account || 'all');
});
hoursSel.addEventListener('change', refresh);
flushBtn.addEventListener('click', flush);
document.addEventListener('visibilitychange', function(){
  if(!document.hidden) refresh();
});

setInterval(function(){
  if(!document.hidden) refresh();
}, 15000);

refresh();

})();
"""


def register(app, dashboard) -> None:
    """Register the Analytics page and its guarded routes."""
    webui.register(webui.Page(
        slug="analytics",
        title="Analytics",
        nav="Analytics",
        body=_BODY,
        script=_SCRIPT,
        order=20,
        admin=True,
        group="top",
        desc="History, charts and totals",
    ))

    async def summary(request):
        return await handle_summary(request, dashboard)

    async def flush_route(request):
        return await handle_flush(request, dashboard)

    app.router.add_get(
        "/api/analytics/summary", dashboard.guard(summary)
    )
    app.router.add_post(
        "/api/analytics/flush", dashboard.guard(flush_route)
    )
