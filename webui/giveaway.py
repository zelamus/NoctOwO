"""webui/giveaway.py — the Giveaway page and its API.

The page shows the watched channels and the join counters. Settings live
in Settings at /config?section=Giveaway. There is no run button. The cog
joins giveaways from its own message listener.
"""

from __future__ import annotations

import logging

from aiohttp import web

import webui
from cogs.giveaway import (
    DEFAULT_CHANNEL_IDS,
    Giveaway,
    clean_channel_ids,
    click_delay_bounds,
)
from core import config

log = logging.getLogger(__name__)

_BODY = """\
<div class="page-head">
  <div>
    <h1 class="page-title">Giveaways</h1>
    <p class="page-sub">The bot watches each channel and joins a new giveaway after a random delay. Joined message ids are stored in giveaway_db.json, so a restart does not join twice.</p>
  </div>
  <div class="page-actions">
    <span class="status-pill waiting" id="gw-pill">off</span>
    <span class="as-of" id="gw-updated">not read yet</span>
  </div>
</div>

<p class="settings-link-line col-12">Values for this page live in <a href="/config?section=Giveaway">Settings &gt; Giveaway</a>.</p>

<div class="stat-grid">
  <div class="stat"><span>Watched</span><b id="gw-watched">&mdash;</b><small>channels</small></div>
  <div class="stat"><span>Joined</span><b id="gw-joined">&mdash;</b><small>stored ids</small></div>
  <div class="stat"><span>Last joined</span><b id="gw-last">&mdash;</b><small>embed title</small></div>
  <div class="stat"><span>Click delay</span><b id="gw-delay-value">&mdash;</b><small>ms</small></div>
</div>

<p class="form-note err" id="gw-poll-error"></p>

<div class="app">
  <section class="card col-12">
    <div class="card-head">
      <div>
        <div class="card-label">channels</div>
        <div class="card-sub">Resolve the watched channel names through the bot.</div>
      </div>
      <div class="card-actions">
        <button class="btn btn-ghost btn-sm" id="gw-check" type="button">Check channels</button>
      </div>
    </div>
    <p class="card-sub" id="gw-channel-note" style="margin-top:10px">Channels not checked yet. Select Check channels to resolve the names.</p>
  </section>
</div>
"""

_SCRIPT = r"""
(function(){
'use strict';

const watchedEl = document.getElementById('gw-watched');
if(!watchedEl) return;

const joinedEl = document.getElementById('gw-joined');
const lastEl = document.getElementById('gw-last');
const pill = document.getElementById('gw-pill');
const updatedLine = document.getElementById('gw-updated');
const channelNote = document.getElementById('gw-channel-note');
const delayEl = document.getElementById('gw-delay-value');
const pollErrorEl = document.getElementById('gw-poll-error');
const checkBtn = document.getElementById('gw-check');
let busy = false;
let pollToastShown = false;

function setText(el, value){
  if(!el) return;
  el.textContent = (value == null || value === '') ? '\u2014' : String(value);
}

function render(data){
  if(pollErrorEl) pollErrorEl.textContent = '';
  pollToastShown = false;
  const enabled = !!data.enabled;
  const watched = Array.isArray(data.watched_channels) ? data.watched_channels : [];
  setText(watchedEl, watched.length);
  const delay = Array.isArray(data.click_delay_ms) ? data.click_delay_ms : [];
  setText(delayEl, delay.length ? delay.join(' - ') + ' ms' : null);
  setText(joinedEl, data.joined_count);
  setText(lastEl, data.last_joined_title);
  if(pill){
    pill.textContent = enabled ? 'enabled' : 'off';
    pill.className = 'status-pill ' + (enabled ? 'running' : 'waiting');
  }
}

async function refresh(){
  if(document.hidden) return;
  try{
    render(await api('/api/giveaway'));
    if(updatedLine) updatedLine.textContent = 'updated ' + new Date().toLocaleTimeString([], {hour12: false});
  }catch(e){
    if(pollErrorEl) pollErrorEl.textContent = 'Could not read state: ' + e.message;
    if(pill){ pill.textContent = 'Unread'; pill.className = 'status-pill waiting'; }
    if(!pollToastShown){
      pollToastShown = true;
      toast('Could not read state: ' + e.message, 'error');
    }
    if(updatedLine) updatedLine.textContent = 'read failed';
  }
}

async function checkChannels(){
  if(busy) return;
  busy = true;
  if(checkBtn) checkBtn.disabled = true;
  channelNote.textContent = 'Checking\u2026';
  try{
    const data = await api('/api/giveaway/verify', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({})
    });
    const resolved = (data && data.resolved) || [];
    const missing = (data && Array.isArray(data.missing)) ? data.missing : [];
    const total = Number(data && data.total) || (resolved.length + missing.length);
    const names = resolved.map(function(row){
      return '#' + row.name;
    });
    channelNote.textContent = resolved.length + ' of ' + total
      + ' channel(s) resolved: ' + names.join(', ')
      + (missing.length ? '. Missing: ' + missing.join(', ') : '') + '.';
    if(missing.length){
      toast(resolved.length + ' of ' + total + ' channels resolved', 'warn');
    }else{
      toast('Giveaway channels resolved', 'ok');
    }
  }catch(e){
    channelNote.textContent = e.message;
    toast(e.message, 'error');
  }finally{
    busy = false;
    if(checkBtn) checkBtn.disabled = false;
  }
}

document.getElementById('gw-check').addEventListener('click', checkChannels);
document.addEventListener('visibilitychange', function(){
  if(!document.hidden) refresh();
});

window.pollEvery(refresh, __REFRESH_MS__)
refresh();

})();
"""


def _as_int(value):
    """Return a whole number, or None for a bad value."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _cog(dashboard) -> Giveaway | None:
    """Return the live Giveaway cog, or None for a stub bot."""
    bot = getattr(dashboard, "bot", None)
    getter = getattr(bot, "get_cog", None)
    if not callable(getter):
        return None
    try:
        candidate = getter("Giveaway")
    except Exception:
        return None
    return candidate if isinstance(candidate, Giveaway) else None


def _watched_channels() -> list[int]:
    """Return the watched channel ids from config."""
    return clean_channel_ids(
        config.get("giveaway.channel_ids", list(DEFAULT_CHANNEL_IDS))
    )


def _resolve_channel(dashboard, channel_id: int):
    """Return the channel object, or None when the bot cannot resolve it."""
    bot = getattr(dashboard, "bot", None)
    getter = getattr(bot, "get_channel", None)
    if not callable(getter) or not channel_id:
        return None
    try:
        return getter(int(channel_id))
    except Exception:
        return None


async def handle_state(request, dashboard=None) -> web.Response:
    """GET /api/giveaway — settings and the live join state."""
    cog = _cog(dashboard)
    snap = {
        "watched_channels": _watched_channels(),
        "joined_count": 0,
        "last_joined_title": "",
    }
    if cog is not None:
        try:
            snap = cog.snapshot()
        except Exception:
            log.exception("giveaway: could not read the cog state")
            return web.json_response(
                {"error": "state read failed"}, status=503
            )
    low, high = click_delay_bounds()
    return web.json_response({
        "enabled": bool(config.get("giveaway.enabled", True)),
        "channel_ids": [str(channel_id) for channel_id in _watched_channels()],
        "click_delay_ms": [low, high],
        "watched_channels": snap.get("watched_channels", []),
        "joined_count": _as_int(snap.get("joined_count")) or 0,
        "last_joined_title": str(snap.get("last_joined_title") or ""),
    })


async def handle_verify(request, dashboard=None) -> web.Response:
    """POST /api/giveaway/verify — resolve the watched channels."""
    channels = _watched_channels()
    if not channels:
        return web.json_response(
            {"error": "no giveaway channel is configured"}, status=503
        )
    resolved = []
    missing = []
    for channel_id in channels:
        channel = _resolve_channel(dashboard, channel_id)
        if channel is None:
            missing.append(channel_id)
        else:
            resolved.append({
                "channel_id": channel_id,
                "name": str(getattr(channel, "name", "") or ""),
            })
    if not resolved:
        return web.json_response(
            {"error": "no giveaway channel is resolved"}, status=503
        )
    return web.json_response({
        "ok": True,
        "resolved": resolved,
        "missing": missing,
    })


def register(app, dashboard) -> None:
    """Register the Giveaway page and its guarded routes."""
    webui.register(webui.Page(
        slug="giveaway",
        title="Giveaways",
        nav="Giveaway",
        body=_BODY,
        script=_SCRIPT,
        order=65,
    ))

    async def state(request):
        return await handle_state(request, dashboard)

    async def verify(request):
        return await handle_verify(request, dashboard)

    app.router.add_get("/api/giveaway", dashboard.guard(state))
    app.router.add_post("/api/giveaway/verify", dashboard.guard(verify))
