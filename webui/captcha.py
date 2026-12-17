"""webui/captcha.py — the Captcha page and its API.

The page shows one pending captcha. The page shows the YesCaptcha balance.
The page shows captcha history from the local SQLite store.
A secret value never reaches this page. The page sees set or unset only.
"""

from __future__ import annotations

import asyncio
import copy
import inspect
import logging
import os
import time
from pathlib import Path

from aiohttp import web

import webui
from cogs import analytics, secrets
from core import config, shared_state

log = logging.getLogger(__name__)

secret_store = secrets

_SECRET_STATUS_CACHE = {"at": 0.0, "fn": None, "values": None}

_REPO_ROOT = Path(__file__).resolve().parent.parent

_DEFAULT_HOURS = 168
_MIN_HOURS = 1
_MAX_HOURS = 720

_EMPTY_TOTALS = {"total": 0, "solved": 0, "by_kind": [], "by_solver": []}

_BODY = """\
<style>
#cap-img{max-width:100%;height:auto;display:block}
.cap-period.is-active{outline:2px solid var(--accent)}
#cap-pending-grid{display:grid;grid-template-columns:1.2fr .8fr;gap:18px;align-items:start}
@media(max-width:760px){#cap-pending-grid{grid-template-columns:1fr}}
</style>
<div class="page-head">
  <div>
    <h1 class="page-title">Captcha</h1>
    <p class="page-sub">Solve a pending captcha here. Check the balance and the history.</p>
  </div>
  <div class="page-actions">
    <div style="display:contents">
    <button class="btn btn-ghost btn-sm cap-period" type="button" aria-pressed="false" data-hours="24">24h</button>
    <button class="btn btn-ghost btn-sm cap-period is-active" type="button" aria-pressed="true" data-hours="168">7d</button>
    <button class="btn btn-ghost btn-sm cap-period" type="button" aria-pressed="false" data-hours="720">30d</button>
    </div>
    <span class="status-pill waiting" id="cap-pill">idle</span>
    <span class="as-of" id="cap-updated">not read yet</span>
  </div>
</div>

<p class="settings-link-line col-12">Values for this page live in <a href="/config?section=Captcha">Settings &gt; Captcha</a>.</p>

<div class="app">
  <section class="card col-12" id="captcha-pending-card" hidden>
    <div class="card-head">
      <div>
        <div class="card-label">pending captcha</div>
        <div class="card-sub" id="cap-status">No captcha is pending.</div>
      </div>
      <div class="card-actions">
        <button class="btn btn-ghost" id="cap-resume" type="button" hidden>Resume bot</button>
      </div>
    </div>
    <div class="form-actions">
      <span class="form-note" id="cap-note"></span>
    </div>
    <div id="cap-pending-grid" hidden>
        <div>
          <div id="cap-letter-block" hidden>
            <img id="cap-img" alt="Captcha image">
            <label class="field">
              <span>Letterword answer</span>
              <input id="cap-answer" class="input" type="text" autocomplete="off" spellcheck="false" placeholder="answer">
            </label>
            <button class="btn btn-primary" id="cap-answer-send" type="button">Send answer</button>
          </div>
          <div id="cap-hcaptcha-block" hidden>
            <div id="hcaptcha-widget" style="min-height:84px">Loading hCaptcha…</div>
            <details>
              <summary>Paste a token instead</summary>
              <label class="field">
                <span>hCaptcha token</span>
                <input id="cap-token" class="input" type="text" autocomplete="off" spellcheck="false" placeholder="token">
              </label>
              <button class="btn btn-primary" id="cap-token-send" type="button">Submit token</button>
            </details>
          </div>
        </div>
        <div>
          <div class="kv-list">
            <div class="kv"><span>Kind</span><strong id="cap-pending-kind">&mdash;</strong></div>
            <div class="kv"><span>Detected</span><strong id="cap-pending-detected">&mdash;</strong></div>
            <div class="kv"><span>Letter count</span><strong id="cap-pending-letter-count">&mdash;</strong></div>
            <div class="kv" id="cap-pending-answers-tried-row"><span>Answers tried</span><strong id="cap-pending-answers-tried">&mdash;</strong></div>
            <div class="kv" id="cap-pending-wrong-answers-row"><span>Wrong answers</span><strong id="cap-pending-wrong-answers">&mdash;</strong></div>
            <div class="kv" id="cap-pending-panel-expires" hidden><span>Panel expires</span><strong id="cap-pending-panel-expires-value">&mdash;</strong></div>
            <div class="kv"><span>Solver</span><strong id="cap-pending-solver">&mdash;</strong></div>
            <div class="kv"><span>Last reminder</span><strong id="cap-pending-last-reminder">&mdash;</strong></div>
            <div class="kv" id="cap-solver-status-row" hidden><span>Solver status</span><strong id="cap-solver-status">&mdash;</strong></div>
          </div>
          <p class="form-note" id="cap-passthrough-note" hidden>Manual passthrough is off. Turn it on in Settings > Captcha.</p>
        </div>
    </div>
    <div id="topgg-pending" hidden>
      <div class="kv-list">
        <div class="kv"><span>Provider</span><strong id="topgg-provider">&mdash;</strong></div>
        <div class="kv"><span>Detected</span><strong id="topgg-time">&mdash;</strong></div>
      </div>
      <p>The top.gg vote waits for a captcha. YesCaptcha autosolve runs when a key is set.</p>
    </div>
  </section>
</div>

<div class="stat-grid">
  <div class="stat"><span>Total captchas</span><b id="cap-total">&mdash;</b><small>in this period</small></div>
  <div class="stat"><span>Solved</span><b id="cap-solved">&mdash;</b><small>in this period</small></div>
  <div class="stat"><span>Solve rate</span><b id="cap-rate">&mdash;</b><small>solved divided by total</small></div>
  <div class="stat"><span>Busiest account</span><b id="cap-busiest">&mdash;</b><small>most captchas in this period</small></div>
</div>

<div class="app">
  <section class="card col-8">
    <div class="card-head">
      <div>
        <div class="card-label">Captchas per hour</div>
        <div class="card-sub">Count per hour bucket. Times in your local time.</div>
      </div>
    </div>
    <div class="chart" id="cap-hourly-chart" style="height:230px"></div>
  </section>

  <section class="card col-4">
    <div class="card-head">
      <div>
        <div class="card-label">By kind</div>
        <div class="card-sub">Count per kind.</div>
      </div>
    </div>
    <div id="cap-kind-chart" style="display:flex;justify-content:center"></div>
    <div class="chart-legend" id="cap-kind-legend"></div>
  </section>

  <section class="card col-8">
    <div class="card-head">
      <div>
        <div class="card-label">Per account</div>
        <div class="card-sub">Green solved. Red unsolved.</div>
      </div>
    </div>
    <div class="chart" id="cap-account-chart" style="height:210px"></div>
    <div class="chart-legend" id="cap-account-legend"></div>
  </section>

  <section class="card col-4">
    <div class="card-head">
      <div>
        <div class="card-label">YesCaptcha balance</div>
        <div class="card-sub">Points and solves left. Set the API key on the <a href="/p/accounts">Secrets</a> page.</div>
      </div>
    </div>
    <div class="kv-list">
      <div class="kv"><span>Points</span><strong id="cap-balance-points">&mdash;</strong></div>
      <div class="kv"><span>Solves left</span><strong id="cap-balance-solves">&mdash;</strong></div>
      <div class="kv"><span>Checked</span><strong id="cap-balance-checked">&mdash;</strong></div>
      <div class="kv"><span>API key</span><strong id="cap-balance-key">&mdash;</strong></div>
    </div>
    <div class="form-actions">
      <button class="btn btn-ghost" id="cap-balance-refresh" type="button">Refresh balance</button>
      <span class="form-note" id="cap-balance-note"></span>
    </div>
  </section>

  <section class="card col-7">
    <div class="card-head">
      <div>
        <div class="card-label">Recent captchas</div>
        <div class="card-sub">The 20 newest captcha rows.</div>
      </div>
    </div>
    <table class="table">
      <thead><tr><th>Time</th><th>Kind</th><th>Solver</th><th>Result</th><th class="num">Confidence</th><th>Account</th></tr></thead>
      <tbody id="cap-recent"></tbody>
    </table>
  </section>

  <section class="card col-5">
    <div class="card-head">
      <div>
        <div class="card-label">Kind and solver</div>
        <div class="card-sub">Count and solved count per kind and solver.</div>
      </div>
    </div>
    <table class="table">
      <thead><tr><th>Kind</th><th>Solver</th><th class="num">Count</th><th class="num">Solved</th><th class="num">Avg confidence</th></tr></thead>
      <tbody id="cap-kind-solver"></tbody>
    </table>
  </section>
</div>
"""


_SCRIPT = r"""
(function(){
'use strict';

const pill = document.getElementById('cap-pill');
const updatedLine = document.getElementById('cap-updated');
const statusEl = document.getElementById('cap-status');
const card = document.getElementById('captcha-pending-card');
const pendingGrid = document.getElementById('cap-pending-grid');
const noteLine = document.getElementById('cap-note');
const letterBlock = document.getElementById('cap-letter-block');
const hcaptchaBlock = document.getElementById('cap-hcaptcha-block');
const imgEl = document.getElementById('cap-img');
const answerEl = document.getElementById('cap-answer');
const answerBtn = document.getElementById('cap-answer-send');
const tokenEl = document.getElementById('cap-token');
const tokenBtn = document.getElementById('cap-token-send');
const resumeBtn = document.getElementById('cap-resume');
const balanceNote = document.getElementById('cap-balance-note');
const balanceBtn = document.getElementById('cap-balance-refresh');
if(!pill || !statusEl) return;

const DASH = '\u2014';
let hours = 168;
let pendingData = {};
let hcaptchaLoaded = false;
let hcaptchaRendered = false;
let hcaptchaSitekey = '';
let widgetId = null;
let hcaptchaTimerSet = false;
let hcaptchaErrorShown = false;

function setText(el, value){
  if(!el) return;
  el.textContent = (value == null || value === '') ? DASH : String(value);
}
function setNote(el, message, bad){
  if(!el) return;
  el.textContent = message || '';
  el.className = 'form-note' + (bad ? ' err' : (message ? ' ok' : ''));
}
function node(tag, cls, text){
  const item = document.createElement(tag);
  if(cls) item.className = cls;
  if(text != null) item.textContent = String(text);
  return item;
}
function numText(value){
  const n = Number(value);
  return Number.isFinite(n) ? String(Math.round(n)) : DASH;
}
function confText(value){
  if(value == null || value === '') return DASH;
  const n = Number(value);
  return Number.isFinite(n) ? n.toFixed(2) : DASH;
}
function agoText(ts){
  const n = Number(ts);
  if(!n) return 'never';
  const secs = Math.max(0, Math.floor(Date.now() / 1000 - n));
  let text = window.fmtAge ? String(window.fmtAge(secs)) : secs + 's';
  if(text.slice(-4) === ' ago') text = text.slice(0, -4);
  return text;
}
function agoSuffix(value){
  const text = String(value == null ? '' : value);
  if(text === 'never') return 'never';
  const clean = text.slice(-4) === ' ago' ? text.slice(0, -4) : text;
  return clean + ' ago';
}
function setRowHidden(el, hide){
  if(!el || !el.parentElement) return;
  el.parentElement.style.display = hide ? 'none' : '';
}
function timeTextSec(ts){
  const n = Number(ts);
  if(!n) return DASH;
  return new Date(n * 1000).toLocaleString();
}
function timeTextMs(ts){
  if(ts == null || ts === '') return DASH;
  if(typeof ts === 'string'){
    const parsed = Date.parse(ts);
    if(!Number.isNaN(parsed)) return new Date(parsed).toLocaleString();
    return ts;
  }
  const n = Number(ts);
  if(!Number.isFinite(n) || !n) return DASH;
  const ms = n > 100000000000 ? n : n * 1000;
  return new Date(ms).toLocaleString();
}
function emptyRow(tbody, span, message){
  tbody.textContent = '';
  const tr = node('tr');
  const td = node('td', 'card-null', message);
  td.colSpan = span;
  tr.appendChild(td);
  tbody.appendChild(tr);
}
function renderRows(tbodyId, rows, cols, span, emptyText){
  const tbody = document.getElementById(tbodyId);
  if(!tbody) return;
  const list = Array.isArray(rows) ? rows : [];
  if(!list.length){ emptyRow(tbody, span, emptyText); return; }
  tbody.textContent = '';
  list.forEach(function(row){
    const tr = node('tr');
    cols.forEach(function(col){
      const td = node('td', col.cls || '');
      td.textContent = String(col.get(row));
      tr.appendChild(td);
    });
    tbody.appendChild(tr);
  });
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

window.hcaptchaOnLoad = function(){ tryRenderHcaptcha(); };

function widgetErrorText(){
  return 'hCaptcha failed to load. Use the token box below.';
}
function showWidgetError(){
  const host = document.getElementById('hcaptcha-widget');
  if(host) host.textContent = widgetErrorText();
  if(hcaptchaErrorShown) return;
  hcaptchaErrorShown = true;
  setNote(noteLine, widgetErrorText(), true);
  toast(widgetErrorText(), 'error');
}
function scheduleWidgetTimeout(){
  if(hcaptchaTimerSet) return;
  hcaptchaTimerSet = true;
  setTimeout(function(){
    if(window.hcaptcha) return;
    const pending = pendingData || {};
    if(pending.detected && pending.kind === 'hcaptcha') showWidgetError();
  }, 10000);
}
function ensureHcaptchaScript(){
  if(window.hcaptcha) return;
  if(hcaptchaLoaded) return;
  scheduleWidgetTimeout();
  if(document.querySelector('script[src*="hcaptcha.com/1/api.js"]')){ hcaptchaLoaded = true; return; }
  const script = document.createElement('script');
  script.src = 'https://js.hcaptcha.com/1/api.js?render=explicit&onload=hcaptchaOnLoad';
  script.async = true;
  script.defer = true;
  script.onload = function(){ tryRenderHcaptcha(); };
  script.onerror = function(){ hcaptchaLoaded = false; showWidgetError(); };
  document.head.appendChild(script);
  hcaptchaLoaded = true;
}
function tryRenderHcaptcha(){
  const pending = pendingData || {};
  if(!pending.detected || pending.kind !== 'hcaptcha') return;
  const sitekey = pending.hcaptcha_sitekey || '';
  if(!sitekey) return;
  if(!window.hcaptcha || typeof window.hcaptcha.render !== 'function'){ ensureHcaptchaScript(); return; }
  if(hcaptchaRendered && hcaptchaSitekey === sitekey) return;
  const host = document.getElementById('hcaptcha-widget');
  if(!host) return;
  host.textContent = '';
  const box = document.createElement('div');
  box.id = 'hcaptcha-widget-box';
  host.appendChild(box);
  try{
    widgetId = window.hcaptcha.render("hcaptcha-widget-box",{sitekey:pending.hcaptcha_sitekey,callback:submitToken,'expired-callback':function(){ resetWidget(); },theme:'dark'});
    hcaptchaRendered = true;
    hcaptchaSitekey = sitekey;
    if(noteLine && noteLine.textContent === widgetErrorText()) setNote(noteLine, '');
    hcaptchaErrorShown = false;
  }catch(e){
    host.textContent = widgetErrorText();
  }
}
function resetWidget(){
  if(window.hcaptcha && widgetId != null && typeof window.hcaptcha.reset === 'function'){
    try{ window.hcaptcha.reset(widgetId); }catch(e){}
  }
}
function resetHcaptcha(){
  hcaptchaRendered = false;
  hcaptchaSitekey = '';
  widgetId = null;
  const host = document.getElementById('hcaptcha-widget');
  if(host) host.textContent = 'Loading hCaptcha\u2026';
}

function render(data){
  const pending = (data && data.pending) || {};
  pendingData = pending;
  const detected = !!pending.detected;
  const topggPending = !!((data && data.topgg_captcha_pending) || pending.topgg_captcha_pending);
  const pendingAny = detected || topggPending;
  const kind = String(pending.kind || '');
  if(pill){
    pill.textContent = detected ? (kind === 'hcaptcha' ? 'hCaptcha' : (kind || 'captcha')) : (topggPending ? 'top.gg' : 'idle');
    pill.className = 'status-pill ' + (pendingAny ? 'waiting' : 'running');
  }
  statusEl.textContent = pendingAny ? 'Captcha pending.' : 'No captcha is pending.';
  if(card) card.hidden = !pendingAny;
  if(pendingGrid) pendingGrid.hidden = !detected;
  if(resumeBtn) resumeBtn.hidden = !detected;
  const topggBlock = document.getElementById('topgg-pending');
  if(topggBlock) topggBlock.hidden = !topggPending;
  setText(document.getElementById('topgg-provider'), topggPending ? String((data && data.topgg_captcha_provider) || pending.topgg_captcha_provider || '') : '');
  setText(document.getElementById('topgg-time'), topggPending ? timeTextSec((data && data.topgg_captcha_detected_at) || pending.topgg_captcha_detected_at) : '');
  const solvers = (data && data.solvers) || {};
  const passthroughOff = solvers.passthrough_enabled === false;
  const detectedAgo = detected ? agoText(pending.detected_at) : '';
  const detectedText = detected ? ((detectedAgo && detectedAgo !== 'never' ? agoSuffix(detectedAgo) + ' \u00b7 ' : '') + timeTextSec(pending.detected_at)) : '';
  setText(document.getElementById('cap-pending-kind'), detected ? kind : '');
  setText(document.getElementById('cap-pending-detected'), detectedText);
  const letterCountEl = document.getElementById('cap-pending-letter-count');
  setText(letterCountEl, detected ? numText(pending.letter_count) : '');
  setRowHidden(letterCountEl, !(detected && kind === 'letterword'));
  setText(document.getElementById('cap-pending-answers-tried'), detected ? numText(pending.answers_tried) : '');
  setText(document.getElementById('cap-pending-wrong-answers'), detected ? numText(pending.wrong_answers) : '');
  const showAnswerRows = detected && kind === 'letterword';
  const triedRow = document.getElementById('cap-pending-answers-tried-row');
  const wrongRow = document.getElementById('cap-pending-wrong-answers-row');
  if(triedRow) triedRow.hidden = !showAnswerRows;
  if(wrongRow) wrongRow.hidden = !showAnswerRows;
  const panelOff = detected && pending.panel_enabled === false;
  const expiresEl = document.getElementById('cap-pending-panel-expires');
  const expiresValue = document.getElementById('cap-pending-panel-expires-value');
  const panelExpiresAt = Number(pending.panel_expires_at);
  const panelRemain = panelExpiresAt ? panelExpiresAt - Date.now() / 1000 : 0;
  const showPanelExpires = detected && panelExpiresAt > 0 && panelRemain > 0;
  if(expiresEl) expiresEl.hidden = !showPanelExpires;
  if(showPanelExpires && expiresValue){
    const remainText = window.fmtAge ? String(window.fmtAge(panelRemain)).replace(/ ago$/, '') : Math.ceil(panelRemain / 60) + 'm';
    expiresValue.textContent = 'in ' + remainText;
  }
  setText(document.getElementById('cap-pending-solver'), detected ? (pending.solver_used ? String(pending.solver_used) : 'none') : '');
  const reminderEl = document.getElementById('cap-pending-last-reminder');
  setText(reminderEl, detected && pending.last_reminder_at != null ? agoSuffix(agoText(pending.last_reminder_at)) : '');
  setRowHidden(reminderEl, !detected || pending.last_reminder_at == null);
  const solverStatusEl = document.getElementById('cap-solver-status');
  const solverRow = document.getElementById('cap-solver-status-row');
  if(solverRow){ solverRow.hidden = !detected; solverRow.style.display = detected ? '' : 'none'; }
  if(detected && solverStatusEl){
    const letterText = 'Letter solver: ' + (solvers.letterword_enabled ? 'on' : 'off') + ' \u00b7 ' + (solvers.model_present ? 'model present' : 'model missing');
    const hcText = 'hCaptcha solver: ' + (solvers.hcaptcha_enabled ? 'on' : 'off');
    const passText = 'Passthrough: ' + (passthroughOff ? 'off' : 'on');
    solverStatusEl.textContent = [letterText, hcText, passText].join(' \u00b7 ');
  }
  const passNote = document.getElementById('cap-passthrough-note');
  if(passNote){
    const showNote = panelOff || (detected && passthroughOff);
    passNote.hidden = !showNote;
    passNote.style.display = showNote ? '' : 'none';
    passNote.textContent = panelOff ? 'Manual panel is off. Turn it on in Settings > Captcha.' : 'Manual passthrough is off. Turn it on in Settings > Captcha.';
  }
  const showLetter = detected && kind === 'letterword' && !passthroughOff && !panelOff;
  const showHcaptcha = detected && kind === 'hcaptcha' && !passthroughOff && !panelOff;
  if(letterBlock) letterBlock.hidden = !showLetter;
  if(hcaptchaBlock) hcaptchaBlock.hidden = !showHcaptcha;
  if(imgEl){
    const url = pending.image_url ? String(pending.image_url) : '';
    if(url){
      if(imgEl.getAttribute('src') !== url) imgEl.setAttribute('src', url);
      imgEl.style.display = '';
    }else{
      imgEl.removeAttribute('src');
      imgEl.style.display = 'none';
    }
  }
  if(showHcaptcha){
    ensureHcaptchaScript();
    tryRenderHcaptcha();
  }else{
    resetHcaptcha();
  }

  const balance = (data && data.balance) || {};
  setText(document.getElementById('cap-balance-points'), balance.points == null ? '' : numText(balance.points));
  setText(document.getElementById('cap-balance-solves'), balance.solves_left == null ? '' : numText(balance.solves_left));
  setText(document.getElementById('cap-balance-checked'), balance.checked_at ? agoSuffix(agoText(balance.checked_at)) : '');
  const keyEl = document.getElementById('cap-balance-key');
  if(keyEl) keyEl.textContent = balance.key_set ? 'set' : 'unset';

  const totals = (data && data.totals) || {};
  const total = Number(totals.total) || 0;
  const solved = Number(totals.solved) || 0;
  setText(document.getElementById('cap-total'), numText(total));
  setText(document.getElementById('cap-solved'), numText(solved));
  setText(document.getElementById('cap-rate'), total ? Math.round(solved * 1000 / total) / 10 + '%' : DASH);
  const byAccount = Array.isArray(data && data.by_account) ? data.by_account : [];
  setText(document.getElementById('cap-busiest'), byAccount.length ? String(byAccount[0].account || '') : '');

  renderHourly(data && data.hourly);
  renderKind(totals);
  renderAccounts(byAccount);
  renderRows('cap-kind-solver', data && data.kind_solver, [
    {get: function(r){ return r.kind; }},
    {get: function(r){ return r.solver; }},
    {get: function(r){ return numText(r.count); }, cls: 'num'},
    {get: function(r){ return numText(r.solved); }, cls: 'num'},
    {get: function(r){ return confText(r.avg_confidence); }, cls: 'num'}
  ], 5, 'No kind and solver rows in this period.');
  const recent = Array.isArray(data && data.recent) ? data.recent.slice(0, 20) : [];
  renderRows('cap-recent', recent, [
    {get: function(r){ return timeTextMs(r.ts); }},
    {get: function(r){ return r.kind; }},
    {get: function(r){ return r.solver; }},
    {get: function(r){ return r.result; }},
    {get: function(r){ return confText(r.confidence); }, cls: 'num'},
    {get: function(r){ return r.account; }}
  ], 6, 'No recent captcha rows.');
}

function renderHourly(rows){
  const host = document.getElementById('cap-hourly-chart');
  if(!host || !window.chart) return;
  const points = (Array.isArray(rows) ? rows : []).map(function(row){
    const raw = row && (row.hour != null ? row.hour : (row.t != null ? row.t : row.ts));
    const ms = Number(raw);
    const date = Number.isFinite(ms) && ms ? new Date(ms) : (raw ? new Date(raw) : null);
    let label = date && !Number.isNaN(date.getTime()) ? date.toLocaleTimeString([], {hour:'2-digit',minute:'2-digit',hour12:false}) : String((row && row.label) || '');
    if(date && !Number.isNaN(date.getTime()) && hours > 72){
      label = date.toLocaleDateString([], {day:'2-digit',month:'2-digit'}) + ' ' + date.toLocaleTimeString([], {hour:'2-digit',minute:'2-digit',hour12:false});
    }
    return {label: label, value: Number(row && row.count) || 0};
  });
  const chartPoints = points.every(function(point){ return !point.value; }) ? [] : points;
  window.chart.bars(host, chartPoints, {
    height: 230,
    empty: 'No captchas in this period.'
  });
}

function renderKind(totals){
  const host = document.getElementById('cap-kind-chart');
  const legendHost = document.getElementById('cap-kind-legend');
  if(!host || !window.chart) return;
  const rows = Array.isArray(totals && totals.by_kind) ? totals.by_kind : [];
  const colors = ['var(--accent)', 'var(--amber)', 'var(--pink)', 'var(--cyan)'];
  const fixedColors = {letterword: 'var(--accent)', hcaptcha: 'var(--amber)', huntbot: 'var(--pink)'};
  function kindColor(name){
    if(fixedColors[name]) return fixedColors[name];
    let hash = 0;
    for(let i = 0; i < name.length; i++) hash += name.charCodeAt(i);
    return colors[hash % colors.length];
  }
  const slices = rows.map(function(row, index){
    const label = String((row && row.kind) || '');
    return {label: label, value: Number(row && row.count) || 0, color: kindColor(label)};
  });
  const total = Number(totals && totals.total) || slices.reduce(function(sum, slice){ return sum + slice.value; }, 0);
  window.chart.donut(host, slices, {
    size: 158,
    center: window.chart.fmtShort(total),
    centerLabel: 'captchas',
    empty: 'No captchas in this period.'
  });
  legend(legendHost, slices.map(function(slice){
    return {label: slice.label, value: window.chart.fmtShort(slice.value), color: slice.color};
  }));
}

function renderAccounts(rows){
  const host = document.getElementById('cap-account-chart');
  if(!host || !window.chart) return;
  const mapped = (Array.isArray(rows) ? rows : []).map(function(row){
    const count = Number(row && row.count) || 0;
    const solved = Number(row && row.solved) || 0;
    return {label: String((row && row.account) || ''), value: solved, value2: Math.max(0, count - solved)};
  });
  window.chart.bars(host, mapped, {
    height: 210,
    maxBar: 26,
    color: 'var(--green)',
    color2: 'var(--red)',
    empty: 'No per-account rows in this period.'
  });
  const solvedTotal = mapped.reduce(function(sum, row){ return sum + row.value; }, 0);
  const unsolvedTotal = mapped.reduce(function(sum, row){ return sum + row.value2; }, 0);
  legend(document.getElementById('cap-account-legend'), [
    {label: 'Solved', value: solvedTotal, color: 'var(--green)'},
    {label: 'Unsolved', value: unsolvedTotal, color: 'var(--red)'}
  ]);
}

async function refresh(){
  if(document.hidden) return;
  try{
    const data = await window.api('/api/captcha/state?hours=' + encodeURIComponent(hours));
    render(data);
    if(updatedLine) updatedLine.textContent = 'updated ' + new Date().toLocaleTimeString([], {hour12: false});
  }catch(e){
    setNote(noteLine, 'Could not read state: ' + e.message, true);
    if(updatedLine) updatedLine.textContent = 'read failed';
  }
}

async function sendAnswer(){
  const answer = answerEl ? answerEl.value.trim() : '';
  if(!answer){ setNote(noteLine, 'Type an answer first.', true); return; }
  if(answerBtn) answerBtn.disabled = true;
  setNote(noteLine, 'Sending answer\u2026');
  try{
    const data = await window.api('/api/captcha/answer', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({answer: answer})
    });
    if(data && data.ok === false){
      const msg = data.message || 'Answer failed.';
      setNote(noteLine, msg, true);
      toast(msg, 'error');
    }else{
      if(answerEl) answerEl.value = '';
      setNote(noteLine, 'Answer sent.');
      toast('Answer sent', 'ok');
    }
  }catch(e){
    setNote(noteLine, e.message, true);
    toast(e.message, 'error');
  }
  if(answerBtn) answerBtn.disabled = false;
  refresh();
}

async function submitToken(token){
  const value = String(token == null ? '' : token).trim();
  if(tokenEl && value) tokenEl.value = value;
  if(!value){ setNote(noteLine, 'Token is empty.', true); return; }
  if(tokenBtn) tokenBtn.disabled = true;
  setNote(noteLine, 'Submitting token\u2026');
  try{
    const data = await window.api('/api/captcha/hcaptcha-token', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({token: value})
    });
    if(data && data.ok === false){
      const msg = data.message || 'Token failed.';
      setNote(noteLine, msg, true);
      toast(msg, 'error');
      resetWidget();
    }else if(!data || data.ok !== true){
      const msg = 'Token failed.';
      setNote(noteLine, msg, true);
      toast(msg, 'error');
      resetWidget();
    }else{
      setNote(noteLine, (data && data.message) || 'Token submitted.');
      toast('Token submitted', 'ok');
      resetWidget();
    }
  }catch(e){
    setNote(noteLine, e.message, true);
    toast(e.message, 'error');
    resetWidget();
  }
  if(tokenBtn) tokenBtn.disabled = false;
  refresh();
}

async function resumeBot(){
  if(!(await window.confirmDialog('Resume only if OwO has verified you. Resuming too soon can fail again.', 'Resume'))) return;
  if(resumeBtn) resumeBtn.disabled = true;
  try{
    await window.api('/api/captcha/resume', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({force: true})
    });
    setNote(noteLine, 'Resume requested.');
    toast('Resume requested', 'ok');
  }catch(e){
    setNote(noteLine, e.message, true);
    toast(e.message, 'error');
  }
  if(resumeBtn) resumeBtn.disabled = false;
  refresh();
}

async function refreshBalance(){
  if(balanceBtn) balanceBtn.disabled = true;
  setNote(balanceNote, 'Refreshing balance\u2026');
  try{
    const data = await window.api('/api/captcha/balance-refresh', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({})
    });
    if(data && data.ok === false){
      const msg = data.message || 'Balance refresh failed.';
      setNote(balanceNote, msg, true);
      toast(msg, 'error');
    }else if(!data || data.ok !== true){
      const msg = 'Balance refresh failed.';
      setNote(balanceNote, msg, true);
      toast(msg, 'error');
    }else{
      setNote(balanceNote, 'Balance refreshed.');
      toast('Balance refreshed', 'ok');
    }
  }catch(e){
    setNote(balanceNote, e.message, true);
    toast(e.message, 'error');
  }
  if(balanceBtn) balanceBtn.disabled = false;
  refresh();
}

if(answerBtn) answerBtn.addEventListener('click', sendAnswer);
if(answerEl) answerEl.addEventListener('keydown', function(ev){ if(ev.key === 'Enter'){ ev.preventDefault(); sendAnswer(); } });
if(tokenBtn) tokenBtn.addEventListener('click', function(){ submitToken(tokenEl ? tokenEl.value : ''); });
if(tokenEl) tokenEl.addEventListener('keydown', function(ev){ if(ev.key === 'Enter'){ ev.preventDefault(); submitToken(tokenEl.value); } });
if(resumeBtn) resumeBtn.addEventListener('click', resumeBot);
if(balanceBtn) balanceBtn.addEventListener('click', refreshBalance);
document.querySelectorAll('.cap-period').forEach(function(btn){
  btn.addEventListener('click', function(){
    const next = parseInt(btn.dataset.hours || '168', 10);
    hours = Number.isFinite(next) && next > 0 ? next : 168;
    document.querySelectorAll('.cap-period').forEach(function(other){
      const active = other === btn;
      other.classList.toggle('is-active', active);
      other.setAttribute('aria-pressed', active ? 'true' : 'false');
    });
    refresh();
  });
});
document.addEventListener('visibilitychange', function(){
  if(!document.hidden) refresh();
});

setInterval(refresh, 5000);
refresh();

})();
"""

def _cfg(path, default=None):
    """Read one config value. Return the default on a fault."""
    try:
        return config.get(path, default)
    except Exception:
        return default


def _as_bool(value, default=False) -> bool:
    """Coerce a config value to a bool."""
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def _as_int(value, default=0) -> int:
    """Coerce a config value to an int."""
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _clamp_hours(value) -> int:
    """Return an hour count in 1..720. Return 168 on a bad value."""
    try:
        hours = int(value)
    except (TypeError, ValueError):
        return _DEFAULT_HOURS
    return max(_MIN_HOURS, min(_MAX_HOURS, hours))


def _secret_status_values() -> dict:
    """Return the cached secret status dict. Cache lasts 30 seconds."""
    fn = getattr(secrets, "status", None)
    if not callable(fn):
        return {}
    now = time.monotonic()
    cached = _SECRET_STATUS_CACHE
    if (
        cached.get("fn") is fn
        and cached.get("values") is not None
        and now - float(cached.get("at") or 0) < 30
    ):
        return cached["values"]
    try:
        result = fn()
    except Exception:
        return {}
    if not isinstance(result, dict):
        return {}
    cached.update({"at": now, "fn": fn, "values": result})
    return result


def _secret_set(name: str) -> bool:
    """Return True when one secret key has a value.

    ``cogs.secrets.status`` takes no argument. It returns a dict.
    A stub may take the key name. This helper accepts both forms.
    It never returns a secret value. It never raises.
    """
    try:
        values = _secret_status_values()
        if values:
            return values.get(name) == "set"
        fn = getattr(secrets, "status", None)
        if not callable(fn):
            return False
        try:
            result = fn(name)
        except Exception:
            return False
        if isinstance(result, dict):
            return str(result.get(name) or "") == "set"
        return str(result or "") == "set"
    except Exception:
        return False


def _model_present(model_path) -> bool:
    """Return True when the letter model file exists."""
    text = str(model_path or "").strip()
    if not text:
        return False
    candidate = Path(text).expanduser()
    if not candidate.is_absolute():
        candidate = _REPO_ROOT / candidate
    return os.path.isfile(candidate)


def _settings_values() -> dict:
    """Return the captcha settings with short keys."""
    return {
        "letterword_enabled": _as_bool(
            _cfg("captcha.letterword_enabled", False), False
        ),
        "hcaptcha_enabled": _as_bool(
            _cfg("captcha.hcaptcha_enabled", False), False
        ),
        "hcaptcha_retries": _as_int(_cfg("captcha.hcaptcha_retries", 3), 3),
        "hcaptcha_min_balance": _as_int(
            _cfg("captcha.hcaptcha_min_balance", 30), 30
        ),
        "passthrough_enabled": _as_bool(
            _cfg("captcha.passthrough_enabled", True), True
        ),
        "alerts_enabled": _as_bool(_cfg("captcha.alerts_enabled", True), True),
        "desktop_alerts": _as_bool(_cfg("captcha.desktop_alerts", True), True),
        "alert_ping_user_id": str(_cfg("captcha.alert_ping_user_id", "") or ""),
        "kill_after_secs": _as_int(_cfg("captcha.kill_after_secs", 590), 590),
        "remind_secs": _as_int(_cfg("captcha.remind_secs", 600), 600),
        "panel_enabled": _as_bool(_cfg("captcha.panel_enabled", True), True),
        "model_path": str(_cfg("captcha.model_path", "models/best.onnx") or ""),
    }


def _bot_method(dashboard, name: str):
    """Resolve one captcha method from the bot. Return None when missing.

    The dashboard resolver is ``_captcha_handler`` on the dashboard. That
    resolver reads the bot first. It then reads ``main`` lazily.
    """
    resolver = getattr(dashboard, "_captcha_handler", None) if dashboard else None
    if callable(resolver):
        try:
            found = resolver(name)
        except Exception:
            found = None
        if callable(found):
            return found
    bot = getattr(dashboard, "bot", None) if dashboard else None
    handler = getattr(bot, name, None) if bot is not None else None
    if callable(handler):
        return handler
    try:
        import main
    except Exception:
        return None
    fallback = getattr(main, name, None)
    return fallback if callable(fallback) else None


def _admin_denied(request, dashboard):
    """Return a denial response, or None when access is open.

    The core gate is ``_require_admin`` on the dashboard. That gate calls
    ``access_open`` on the dashboard.
    """
    if dashboard is None:
        return None
    fn = getattr(dashboard, "_require_admin", None)
    if callable(fn):
        try:
            denied = fn(request)
        except Exception:
            return web.json_response({"error": "not allowed"}, status=403)
        if denied is None or denied is False:
            return None
        return denied
    fn = getattr(dashboard, "access_open", None)
    if callable(fn):
        try:
            allowed = bool(fn(request))
        except Exception:
            return None
        if allowed:
            return None
        return web.json_response({"error": "not allowed"}, status=403)
    return None


def _image_allowed(request, dashboard) -> bool:
    """Return True when the pending image URL may be sent.

    The status route strips the image when
    ``access_open`` on the dashboard returns False. This page
    uses the same helper. A route guard also runs before this handler.
    """
    if dashboard is None:
        return False
    fn = getattr(dashboard, "access_open", None)
    if callable(fn):
        try:
            return bool(fn(request))
        except Exception:
            return False
    fn = getattr(dashboard, "_require_admin", None)
    if callable(fn):
        try:
            denied = fn(request)
        except Exception:
            return False
        return denied is None or denied is False
    fn = getattr(dashboard, "_is_local", None)
    if callable(fn):
        try:
            return bool(fn(request))
        except Exception:
            return False
    return False


async def _analytics_call(name: str, default, *args, **kwargs):
    """Call one analytics function. Return a copy of the default on a fault."""
    fn = getattr(analytics, name, None)
    if not callable(fn):
        return copy.deepcopy(default)
    try:
        result = await asyncio.to_thread(fn, *args, **kwargs)
    except Exception:
        log.warning("captcha page: analytics call %s failed", name, exc_info=True)
        return copy.deepcopy(default)
    if result is None:
        return copy.deepcopy(default)
    if not isinstance(result, (dict, list)):
        return copy.deepcopy(default)
    return result


async def _json_object(request) -> dict:
    """Read a JSON object body. Return an empty dict on a fault."""
    try:
        data = await request.json()
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


async def _call_bot(handler, *args):
    """Call one bot method. Await the result when it is awaitable."""
    result = handler(*args)
    if inspect.isawaitable(result):
        result = await result
    return result


def _result_response(result) -> web.Response:
    """Return a bot result dict, or a plain ok response."""
    if isinstance(result, dict):
        payload = dict(result)
        payload.setdefault("ok", True)
        return web.json_response(payload)
    return web.json_response({"ok": True})


def _state_field(state, name, default=None):
    """Read one field from the sync shared state."""
    if state is None:
        return default
    try:
        value = getattr(state, name, default)
    except Exception:
        return default
    return default if value is None and default is not None else value


async def handle_state(request, dashboard=None) -> web.Response:
    """GET /api/captcha/state — pending captcha, balance, and history.

    A history fault never becomes a 500. Each analytics call falls back
    to an empty default. The route guard runs before this handler.
    """
    try:
        raw_hours = request.query.get("hours", _DEFAULT_HOURS)
    except Exception:
        raw_hours = _DEFAULT_HOURS
    hours = _clamp_hours(raw_hours)

    account_name = ""
    detected = False
    kind = ""
    letter_count = 0
    answers_tried = 0
    wrong_answers = 0
    detected_at = None
    last_reminder_at = None
    solver_used = ""
    raw_image_url = ""
    hcaptcha_sitekey = ""
    topgg_captcha_pending = False
    topgg_captcha_provider = ""
    topgg_captcha_detected_at = None
    topgg_captcha_sitekey = ""
    balance_points = None
    solves_left = None
    balance_checked_at = None
    panel_enabled = True
    panel_expires_at = None

    try:
        state = shared_state.get_state_sync()
        account_name = str(_state_field(state, "account_name", "") or "")
        detected = bool(_state_field(state, "captcha_detected", False))
        kind = str(_state_field(state, "captcha_kind", "") or "")
        letter_count = _as_int(_state_field(state, "captcha_letter_count", 0), 0)
        answers_tried = _as_int(
            _state_field(state, "captcha_answers_tried", 0), 0
        )
        wrong_answers = _as_int(
            _state_field(state, "captcha_wrong_answers", 0), 0
        )
        detected_at = _state_field(state, "captcha_detected_at", None)
        last_reminder_at = _state_field(state, "captcha_last_reminder_at", None)
        solver_used = str(_state_field(state, "captcha_solver_used", "") or "")
        raw_image_url = str(_state_field(state, "captcha_image_url", "") or "")
        hcaptcha_sitekey = str(
            _state_field(state, "captcha_hcaptcha_sitekey", "") or ""
        )
        topgg_captcha_pending = bool(
            _state_field(state, "topgg_captcha_pending", False)
        )
        topgg_captcha_provider = str(
            _state_field(state, "topgg_captcha_provider", "") or ""
        )
        topgg_captcha_detected_at = _state_field(
            state, "topgg_captcha_detected_at", None
        )
        topgg_captcha_sitekey = str(
            _state_field(state, "topgg_captcha_sitekey", "") or ""
        )
        balance_points = _state_field(state, "captcha_balance", None)
        solves_left = _state_field(state, "captcha_solves_left", None)
        balance_checked_at = _state_field(state, "captcha_balance_checked_at", None)
        panel_enabled = _as_bool(
            _state_field(state, "captcha_panel_enabled", True), True
        )
        panel_expires_at = _state_field(state, "captcha_resume_at", None)
    except Exception:
        log.warning("captcha page: could not read the shared state", exc_info=True)

    if not account_name:
        account_name = str(os.getenv("OWO_ACCOUNT_NAME", "") or "main")

    settings = _settings_values()
    model_path = settings["model_path"]
    key_set = _secret_set("YESCAPTCHA_API_KEY")
    webhook_set = _secret_set("CAPTCHA_WEBHOOK_URL")
    image_url = raw_image_url if _image_allowed(request, dashboard) else ""

    totals = await _analytics_call("captcha_totals", _EMPTY_TOTALS, hours)
    if not isinstance(totals, dict):
        totals = copy.deepcopy(_EMPTY_TOTALS)
    totals.setdefault("total", 0)
    totals.setdefault("solved", 0)
    totals.setdefault("by_kind", [])
    totals.setdefault("by_solver", [])
    by_account = await _analytics_call("captcha_account_stats", [], hours)
    recent = await _analytics_call("captcha_recent", [], 20, hours=hours)
    hourly = await _analytics_call("captcha_hourly", [], hours)
    kind_solver = await _analytics_call("captcha_stats", [], hours)

    payload = {
        "ok": True,
        "account_name": account_name,
        "hours": hours,
        "topgg_captcha_pending": topgg_captcha_pending,
        "topgg_captcha_provider": topgg_captcha_provider,
        "topgg_captcha_detected_at": topgg_captcha_detected_at,
        "topgg_captcha_sitekey": topgg_captcha_sitekey,
        "pending_any": bool(detected or topgg_captcha_pending),
        "pending": {
            "detected": detected,
            "kind": kind,
            "letter_count": letter_count,
            "answers_tried": answers_tried,
            "wrong_answers": wrong_answers,
            "detected_at": detected_at,
            "last_reminder_at": last_reminder_at,
            "solver_used": solver_used,
            "image_url": image_url,
            "hcaptcha_sitekey": hcaptcha_sitekey,
            "panel_enabled": panel_enabled,
            "panel_expires_at": panel_expires_at,
        },
        "balance": {
            "points": balance_points,
            "solves_left": solves_left,
            "checked_at": balance_checked_at,
            "key_set": key_set,
        },
        "solvers": {
            "letterword_enabled": settings["letterword_enabled"],
            "model_path": model_path,
            "model_present": _model_present(model_path),
            "hcaptcha_enabled": settings["hcaptcha_enabled"],
            "hcaptcha_retries": settings["hcaptcha_retries"],
            "hcaptcha_min_balance": settings["hcaptcha_min_balance"],
            "passthrough_enabled": settings["passthrough_enabled"],
        },
        "alerts": {
            "enabled": settings["alerts_enabled"],
            "webhook_set": webhook_set,
            "ping_user_id": settings["alert_ping_user_id"],
            "desktop_alerts": settings["desktop_alerts"],
            "remind_secs": settings["remind_secs"],
            "kill_after_secs": settings["kill_after_secs"],
        },
        "totals": totals,
        "by_account": by_account,
        "recent": recent,
        "hourly": hourly,
        "kind_solver": kind_solver,
        "settings": settings,
    }
    return web.json_response(payload)


async def handle_hcaptcha_token(request, dashboard=None) -> web.Response:
    """POST /api/captcha/hcaptcha-token — submit one manual token."""
    denied = _admin_denied(request, dashboard)
    if denied is not None:
        return denied
    data = await _json_object(request)
    token = str(data.get("token") or "").strip()
    if not token:
        return web.json_response({"error": "token required"}, status=400)
    handler = _bot_method(dashboard, "submit_captcha_hcaptcha_token")
    if handler is None:
        return web.json_response(
            {"error": "captcha control unavailable"}, status=503
        )
    try:
        result = await _call_bot(handler, token)
    except Exception:
        log.warning("captcha page: hcaptcha token failed", exc_info=True)
        return web.json_response({"error": "captcha token failed"}, status=500)
    return _result_response(result)


async def handle_balance_refresh(request, dashboard=None) -> web.Response:
    """POST /api/captcha/balance-refresh — read the balance now."""
    denied = _admin_denied(request, dashboard)
    if denied is not None:
        return denied
    handler = _bot_method(dashboard, "refresh_captcha_balance")
    if handler is None:
        return web.json_response(
            {"error": "captcha control unavailable"}, status=503
        )
    try:
        result = await _call_bot(handler)
    except Exception:
        log.warning("captcha page: balance refresh failed", exc_info=True)
        return web.json_response({"error": "balance refresh failed"}, status=500)
    return _result_response(result)


def register(app, dashboard) -> None:
    """Register the Captcha page and its guarded routes.

    The answer and resume routes already exist in the dashboard core.
    See ``_captcha_handler`` on the dashboard. This module does not add them again.
    """
    webui.register(webui.Page(
        slug="captcha",
        title="Captcha",
        nav="Captcha",
        body=_BODY,
        script=_SCRIPT,
        order=21,
        admin=True,
        group="top",
        needs_bot=True,
        desc="Captcha history, balance and solving",
    ))

    async def state(request):
        return await handle_state(request, dashboard)

    async def hcaptcha_token(request):
        return await handle_hcaptcha_token(request, dashboard)

    async def balance_refresh(request):
        return await handle_balance_refresh(request, dashboard)

    app.router.add_get("/api/captcha/state", dashboard.guard(state))
    app.router.add_post("/api/captcha/hcaptcha-token", dashboard.guard(hcaptcha_token))
    app.router.add_post("/api/captcha/balance-refresh", dashboard.guard(balance_refresh))
