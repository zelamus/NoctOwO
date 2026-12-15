"""webui/updater.py — the Maintenance page and its API.

The page shows the installed version, the branch, the distance behind the
remote and the working-tree state.  It can fetch from the remote, run a
fast-forward pull, and ask the bot to restart.  Every write goes through the
admin gate in ``dashboard.guard``.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import os

from aiohttp import web

import webui
from cogs import updater
from core import config

log = logging.getLogger(__name__)

MAX_ERROR_CHARS = 300

_BODY = """\
<div class="page-head">
  <div>
    <h1 class="page-title">Maintenance</h1>
    <p class="page-sub">Read the installed version, the branch and the distance behind the remote. Check fetches from the remote. Update runs git pull --ff-only.</p>
  </div>
  <div class="page-actions">
    <span class="status-pill waiting" id="up-pill">not read</span>
    <span class="as-of" id="up-updated">not read yet</span>
  </div>
</div>

<div class="stat-grid">
  <div class="stat"><span>Version</span><b id="up-version">&mdash;</b><small>installed commit</small></div>
  <div class="stat"><span>Branch</span><b id="up-branch">&mdash;</b><small>current branch</small></div>
  <div class="stat"><span>Behind</span><b id="up-behind">&mdash;</b><small>commits</small></div>
  <div class="stat"><span>Working tree</span><b id="up-dirty">&mdash;</b><small>uncommitted changes</small></div>
  <div class="stat"><span>Remote</span><b id="up-remote">&mdash;</b><small>upstream</small></div>
</div>

<div class="app">
  <section class="card col-7">
    <div class="card-head">
      <div>
        <div class="card-label">updates</div>
        <div class="card-sub">Check fetches from the remote. Update runs a fast-forward pull only.</div>
      </div>
    </div>
    <div class="toolbar">
      <button class="btn btn-primary" id="up-check" type="button">Check for updates</button>
      <button class="btn" id="up-apply" type="button" disabled>Update now</button>
    </div>
    <p class="form-note" id="up-checked">Not read yet.</p>
    <p class="form-note" id="up-reason"></p>
    <p class="form-note">A dirty working tree is never reset. Commit or stash your changes first.</p>
  </section>

  <section class="card col-5">
    <div class="card-head">
      <div>
        <div class="card-label">restart</div>
        <div class="card-sub">Load a new secret or a pulled commit.</div>
      </div>
    </div>
    <div class="toolbar">
      <button class="btn" id="up-restart" type="button">Send w restart</button>
      <button class="btn btn-sm" id="up-process" type="button">Restart process</button>
    </div>
    <p class="form-note">A secret saved on the Secrets page takes effect after a process restart. In Docker the container restarts. On the host the process replaces itself.</p>
  </section>

  <section class="card col-12">
    <div class="card-head">
      <div>
        <div class="card-label">docker healthcheck</div>
        <div class="card-sub">The image healthcheck opens a TCP connection to 127.0.0.1:8080, the dashboard port.</div>
      </div>
    </div>
    <p class="form-note">A login password does not block a TCP check. Read the result with <code>docker inspect --format '{{.State.Health.Status}}' owoselfbot</code>. An unhealthy container restarts while the policy is <code>restart: unless-stopped</code>.</p>
  </section>
</div>
"""

_SCRIPT = r"""
(function(){
'use strict';

const versionEl = document.getElementById('up-version');
if(!versionEl) return;

const branchEl = document.getElementById('up-branch');
const behindEl = document.getElementById('up-behind');
const dirtyEl = document.getElementById('up-dirty');
const remoteEl = document.getElementById('up-remote');
const checkedEl = document.getElementById('up-checked');
const reasonEl = document.getElementById('up-reason');
const pillEl = document.getElementById('up-pill');
const updatedEl = document.getElementById('up-updated');
const checkBtn = document.getElementById('up-check');
const applyBtn = document.getElementById('up-apply');
const restartBtn = document.getElementById('up-restart');

let busy = false;

function clip(value){
  const text = String(value == null ? '' : value);
  return text.length > 300 ? text.slice(0, 297) + '\u2026' : text;
}

function setText(el, value){
  if(!el) return;
  el.textContent = (value == null || value === '') ? '\u2014' : String(value);
}

function setLine(el, text, kind){
  if(!el) return;
  el.textContent = text || '';
  el.className = 'form-note' + (kind === 'bad' ? ' err' : '');
}

function setUpdated(){
  if(updatedEl) updatedEl.textContent = 'updated ' + new Date().toLocaleTimeString([], {hour12: false});
}

function readLine(data){
  const stamp = Number(data.last_check || 0);
  const fetched = Number(data.fetched_at || 0);
  if(!stamp && !fetched) return 'Not read yet.';
  const local = stamp ? new Date(stamp * 1000).toLocaleString() : 'never';
  const remote = fetched ? new Date(fetched * 1000).toLocaleString() : 'never';
  return 'Local read: ' + local + ' \u00b7 Remote read: ' + remote;
}

function render(data){
  const plan = (data && data.plan) || {};
  setText(versionEl, data.version);
  setText(branchEl, data.branch);
  setText(behindEl, Number(data.behind || 0));
  setText(dirtyEl, data.dirty ? 'dirty' : 'clean');
  setText(remoteEl, data.remote);
  if(pillEl){
    const ok = data.available !== false;
    pillEl.textContent = ok ? (data.dirty ? 'dirty tree' : 'clean tree') : 'git missing';
    pillEl.className = 'status-pill ' + (ok && !data.dirty ? 'running' : 'waiting');
  }
  if(data.last_error){
    setLine(checkedEl, 'Last error: ' + clip(data.last_error), 'bad');
  }else{
    setLine(checkedEl, readLine(data), '');
  }
  const ready = !!plan.can_update;
  applyBtn.disabled = busy || !ready;
  if(ready){
    setLine(reasonEl, clip(plan.reason || 'Ready to update.'), '');
  }else{
    setLine(reasonEl, clip(plan.reason || 'No update available.'), 'warn');
  }
  setUpdated();
}

async function refresh(){
  try{
    const data = await api('/api/updater');
    render(data);
  }catch(e){
    setLine(reasonEl, 'Could not read status: ' + clip(e.message), 'bad');
  }
}

async function checkNow(){
  if(busy) return;
  busy = true;
  checkBtn.disabled = true;
  applyBtn.disabled = true;
  setLine(reasonEl, 'Checking the remote\u2026', '');
  try{
    const data = await api('/api/updater/check', {method: 'POST'});
    render(data);
    if(data.last_error){
      toast(clip(data.last_error), 'error');
    }else if(Number(data.behind || 0) > 0){
      toast(Number(data.behind) + ' update(s) available', 'ok');
    }else{
      toast('Already up to date', 'ok');
    }
  }catch(e){
    setLine(reasonEl, clip(e.message), 'bad');
    toast(clip(e.message), 'error');
  }finally{
    busy = false;
    checkBtn.disabled = false;
    await refresh();
  }
}

async function applyNow(){
  if(busy) return;
  busy = true;
  let applied = false;
  applyBtn.disabled = true;
  checkBtn.disabled = true;
  setLine(reasonEl, 'Updating\u2026', '');
  try{
    const data = await api('/api/updater/apply', {method: 'POST'});
    applied = true;
    const before = String(data.before || '').slice(0, 7);
    const after = String(data.after || '').slice(0, 7);
    const line = after
      ? 'Updated ' + (before || '?') + ' \u2192 ' + after
      : 'Update applied.';
    setLine(reasonEl, line, '');
    toast('Updated. Restart the bot to load it.', 'ok');
  }catch(e){
    setLine(reasonEl, clip(e.message), 'bad');
    toast(clip(e.message), 'error');
  }finally{
    busy = false;
    checkBtn.disabled = false;
    if(applied) await refresh();
  }
}

async function restartBot(){
  if(busy) return;
  busy = true;
  restartBtn.disabled = true;
  try{
    const data = await api('/api/updater/restart', {method: 'POST'});
    const detail = (data && data.detail) || 'restart requested';
    if(detail === 'no channel'){
      setLine(reasonEl, 'No channel is resolved. Restart the bot by hand.', 'warn');
      toast('No channel to send w restart', 'warn');
    }else{
      setLine(reasonEl, 'Restart requested.', '');
      toast('Restart requested', 'ok');
    }
  }catch(e){
    setLine(reasonEl, clip(e.message), 'bad');
    toast(clip(e.message), 'error');
  }finally{
    busy = false;
    restartBtn.disabled = false;
  }
}

async function restartProcess(){
  if(busy) return;
  if(!(await window.confirmDialog('Restart the bot process now? The dashboard drops for a moment.', 'Restart bot'))) return;
  busy = true;
  try{
    await api('/api/admin/process-restart', {method: 'POST'});
    setLine(reasonEl, 'Restarting the process\u2026', '');
    toast('Restarting the process', 'ok');
  }catch(e){
    setLine(reasonEl, clip(e.message), 'bad');
    toast(clip(e.message), 'error');
  }finally{
    busy = false;
  }
}

checkBtn.addEventListener('click', checkNow);
applyBtn.addEventListener('click', applyNow);
restartBtn.addEventListener('click', restartBot);
const processBtn = document.getElementById('up-process');
if(processBtn) processBtn.addEventListener('click', restartProcess);
document.addEventListener('visibilitychange', function(){
  if(!document.hidden) refresh();
});

setInterval(function(){
  if(!document.hidden) refresh();
}, 15000);
refresh();

})();
"""


def _clip(text: object) -> str:
    """Flatten and cut a message to the page limit."""
    flat = " ".join(str(text or "").split())
    if len(flat) <= MAX_ERROR_CHARS:
        return flat
    return flat[: MAX_ERROR_CHARS - 3].rstrip() + "..."


def _read_state() -> updater.UpdateState:
    """Return a status reading. A failure becomes an error state."""
    try:
        return updater.status()
    except Exception:
        log.exception("updater: status failed")
        return updater.UpdateState(last_error="status failed")


def _read_version() -> str:
    """Return the version string. A failure becomes ``unknown``."""
    try:
        return updater.version()
    except Exception:
        log.exception("updater: version failed")
        return "unknown"


def _read_plan(state: updater.UpdateState) -> dict:
    """Return the update plan for a reading. A failure refuses the update."""
    try:
        return updater.plan(state)
    except Exception:
        log.exception("updater: plan failed")
        return {
            "can_update": False,
            "reason": "could not read the update plan",
            "behind": int(getattr(state, "behind", 0) or 0),
            "dirty": bool(getattr(state, "dirty", False)),
        }


def _payload(state: updater.UpdateState) -> dict:
    """Build the JSON payload for one reading."""
    data = state.as_dict()
    data["last_error"] = _clip(data.get("last_error", ""))
    data["version"] = _read_version()
    data["plan"] = _read_plan(state)
    return data


def _status_payload() -> dict:
    """Build the payload for GET /api/updater."""
    return _payload(_read_state())


def _check_payload() -> dict:
    """Build the payload for POST /api/updater/check."""
    try:
        state = updater.check_remote()
    except Exception:
        log.exception("updater: check failed")
        state = updater.UpdateState(last_error="check failed")
    return _payload(state)


def _channel(dashboard):
    """Return the automation channel, or None when it is not resolved."""
    channel = getattr(dashboard, "_channel", None)
    if channel is not None:
        return channel
    bot = getattr(dashboard, "bot", None)
    getter = getattr(bot, "get_channel", None)
    if not callable(getter):
        return None
    try:
        channel_id = int(config.get("general.channel_id", 0) or 0)
    except (TypeError, ValueError):
        channel_id = 0
    if not channel_id:
        try:
            channel_id = int(os.getenv("CHANNEL_ID", "0") or 0)
        except ValueError:
            channel_id = 0
    if not channel_id:
        return None
    try:
        return getter(channel_id)
    except Exception:
        return None


async def handle_status(request, dashboard=None) -> web.Response:
    """GET /api/updater — the status dict plus version and plan."""
    return web.json_response(await asyncio.to_thread(_status_payload))


async def handle_check(request, dashboard=None) -> web.Response:
    """POST /api/updater/check — fetch from the remote, then report."""
    return web.json_response(await asyncio.to_thread(_check_payload))


async def handle_apply(request, dashboard=None) -> web.Response:
    """POST /api/updater/apply — fast-forward pull, or 409 on refusal."""
    try:
        result = await asyncio.to_thread(updater.apply)
    except Exception:
        log.exception("updater: apply failed")
        return web.json_response(
            {"ok": False, "error": "update failed"}, status=500
        )
    if not isinstance(result, dict):
        return web.json_response(
            {"ok": False, "error": "update failed"}, status=500
        )
    data = dict(result)
    data["reason"] = _clip(data.get("reason") or "update refused")
    if not data.get("ok"):
        data.setdefault("error", data["reason"])
        status = 409 if data.get("refused") else 500
        return web.json_response(data, status=status)
    return web.json_response(data)


async def handle_restart(request, dashboard=None) -> web.Response:
    """POST /api/updater/restart — send ``w restart`` when a channel exists."""
    channel = _channel(dashboard)
    send = getattr(channel, "send", None) if channel is not None else None
    if not callable(send):
        return web.json_response({"ok": True, "detail": "no channel"})
    try:
        result = send("w restart")
        if inspect.isawaitable(result):
            await result
    except Exception:
        log.exception("updater: restart send failed")
        return web.json_response(
            {"ok": False, "error": "send failed"}, status=502
        )
    return web.json_response({"ok": True, "detail": "restart sent"})


def register(app, dashboard) -> None:
    """Register the Maintenance page and its guarded routes."""
    webui.register(webui.Page(
        slug="maintenance",
        title="Maintenance",
        nav="Maintenance",
        body=_BODY,
        script=_SCRIPT,
        order=80,
        admin=True,
    ))

    async def status_route(request):
        return await handle_status(request, dashboard)

    async def check_route(request):
        return await handle_check(request, dashboard)

    async def apply_route(request):
        return await handle_apply(request, dashboard)

    async def restart_route(request):
        return await handle_restart(request, dashboard)

    app.router.add_get("/api/updater", dashboard.guard(status_route))
    app.router.add_post(
        "/api/updater/check", dashboard.guard(check_route)
    )
    app.router.add_post(
        "/api/updater/apply", dashboard.guard(apply_route)
    )
    app.router.add_post(
        "/api/updater/restart", dashboard.guard(restart_route)
    )
