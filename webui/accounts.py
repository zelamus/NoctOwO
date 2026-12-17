"""webui/accounts.py - the Accounts page and its JSON API.

The page lists the profiles from ``accounts.json``, starts and stops one
``main.py`` process per profile, and adds, edits or deletes a profile.

``main.py`` loads the supervisor cog from ``EXTRA_COG_MODULES``.  The start and
stop routes still attach ``cogs.accounts.Accounts`` on first use and answer 503
when the bot cannot accept the cog.

No route returns a token.  Every token field is ``set`` or ``unset``.  A save
keeps the stored ``pray_token`` unless the request sends a new one, and
``clear_pray_token`` removes it on purpose.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import os

from aiohttp import web

import webui
from cogs import secrets as secret_store
from core import account

log = logging.getLogger(__name__)

_ATTACH_LOCK = asyncio.Lock()
_MISSING = object()




def _bad(message: str) -> web.Response:
    """Return a 400 with one error line."""
    return web.json_response({"error": message}, status=400)


def _cog(dashboard):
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


async def _ensure_cog(dashboard):
    """Return the supervisor cog, attaching it on first use, or None."""
    cog = _cog(dashboard)
    if cog is not None:
        return cog
    bot = getattr(dashboard, "bot", None)
    getter = getattr(bot, "get_cog", None)
    adder = getattr(bot, "add_cog", None)
    if not callable(getter) or not callable(adder):
        return None
    async with _ATTACH_LOCK:
        cog = _cog(dashboard)
        if cog is not None:
            return cog
        try:
            from cogs.accounts import Accounts

            await adder(Accounts(bot))
        except Exception:
            log.exception("accounts: could not attach the supervisor")
            return None
        return _cog(dashboard)


def _idle_rows(profiles: list[account.Profile]) -> list[dict]:
    """Return status rows for a process that has no supervisor cog."""
    return [
        {
            "name": profile.name,
            "token": account.mask(profile.token),
            "running": False,
            "pid": None,
            "exit_code": None,
            "enabled": bool(profile.enabled),
            "dashboard_port": profile.dashboard_port,
        }
        for profile in profiles
    ]


def _as_int(value: object) -> int:
    """Return ``value`` as an int, or raise ValueError."""
    if isinstance(value, bool):
        raise ValueError("bool is not an int")
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and value.strip().lstrip("+-").isdigit():
        return int(value.strip())
    raise ValueError("not an int")


def _as_bool(value: object) -> bool:
    """Return ``value`` as a bool, or raise ValueError."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off"):
            return False
    raise ValueError("not a bool")




async def _merge_identity(dashboard, public_profiles) -> None:
    """Copy discord identity fields from the dashboard rows. Best effort only."""
    for profile in public_profiles:
        if isinstance(profile, dict):
            profile.setdefault("discord_name", "")
            profile.setdefault("avatar_url", "")
            profile.setdefault("channel_name", "")
    try:
        collector = getattr(dashboard, "_collect_accounts", None)
        if not callable(collector):
            return
        result = collector()
        if inspect.isawaitable(result):
            result = await asyncio.wait_for(result, timeout=0.8)
    except Exception:
        return
    try:
        if isinstance(result, dict):
            rows = result.get("accounts") or []
            self_name = str(result.get("self_name") or "").strip().lower()
        elif isinstance(result, (list, tuple)):
            rows = list(result)
            self_name = ""
        else:
            return
        if not isinstance(rows, (list, tuple)):
            return
        by_name = {}
        self_rows = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            name = str(row.get("name") or "")
            if name:
                by_name[name] = row
            if row.get("is_self"):
                self_rows.append(row)
        env_name = str(os.getenv("OWO_ACCOUNT_NAME", "") or "").strip().lower()
        for profile in public_profiles:
            if not isinstance(profile, dict):
                continue
            slug = str(profile.get("name") or "")
            row = by_name.get(slug)
            if row is None and len(self_rows) == 1:
                wanted = slug.strip().lower()
                if wanted and wanted in {self_name, env_name}:
                    row = self_rows[0]
            if row is None:
                continue
            lean = row.get("lean") if isinstance(row.get("lean"), dict) else {}
            for field in ("discord_name", "avatar_url", "channel_name"):
                profile[field] = str(lean.get(field) or row.get(field) or "")
    except Exception:
        return


async def handle_list(request, dashboard=None) -> web.Response:
    """GET /api/accounts - profiles, live status and the running count."""
    profiles = account.load()
    cog = _cog(dashboard)
    if cog is None:
        status = _idle_rows(profiles)
    else:
        try:
            status = cog.status()
        except Exception:
            log.exception("accounts: could not read the supervisor status")
            status = _idle_rows(profiles)
    public_profiles = [account.public(profile) for profile in profiles]
    await _merge_identity(dashboard, public_profiles)
    running = sum(1 for row in status if row.get("running"))
    return web.json_response({
        "profiles": public_profiles,
        "status": status,
        "running": running,
    })


async def handle_save(request, dashboard=None) -> web.Response:
    """POST /api/accounts - create or update one profile."""
    try:
        data = await request.json()
    except Exception:
        return _bad("body must be JSON")
    if not isinstance(data, dict):
        return _bad("body must be a JSON object")

    name = data.get("name")
    if not isinstance(name, str) or not name.strip():
        return _bad("name is required")
    name = name.strip()

    profiles = account.load()
    existing = next((item for item in profiles if item.name == name), None)

    token = data.get("token", _MISSING)
    if token is _MISSING or token is None or (isinstance(token, str) and not token.strip()):
        token = existing.token if existing is not None else ""
    elif not isinstance(token, str):
        return _bad("token must be a string")

    try:
        clear_pray_token = _as_bool(data.get("clear_pray_token", False))
    except ValueError:
        return _bad("clear_pray_token must be true or false")
    pray_token = data.get("pray_token", _MISSING)
    if pray_token is None or pray_token is _MISSING:
        pray_token = _MISSING
    elif not isinstance(pray_token, str):
        return _bad("pray_token must be a string")
    elif not pray_token.strip():
        pray_token = _MISSING
    else:
        pray_token = pray_token.strip()
    if clear_pray_token and pray_token is not _MISSING:
        return _bad("send pray_token or clear_pray_token, not both")
    if clear_pray_token:
        pray_token = ""
    elif pray_token is _MISSING:
        pray_token = existing.pray_token if existing is not None else ""

    try:
        if "channel_id" in data:
            channel_id = _as_int(data["channel_id"])
        else:
            channel_id = existing.channel_id if existing is not None else 0
        if "dashboard_port" in data:
            dashboard_port = _as_int(data["dashboard_port"])
        else:
            dashboard_port = (
                existing.dashboard_port if existing is not None else 0
            )
    except ValueError:
        return _bad("channel_id and dashboard_port must be integers")

    try:
        clear_proxy = _as_bool(data.get("clear_proxy", False))
    except ValueError:
        return _bad("clear_proxy must be true or false")
    proxy = data.get("proxy", _MISSING)
    if clear_proxy and isinstance(proxy, str) and proxy.strip():
        return _bad("send proxy or clear_proxy, not both")
    if clear_proxy:
        proxy = ""
    elif proxy is _MISSING or proxy is None:
        proxy = existing.proxy if existing is not None else ""
    elif not isinstance(proxy, str):
        return _bad("proxy must be a string")
    elif "***" in proxy:
        return _bad("proxy must not contain *** masked credentials")
    elif not proxy.strip() and existing is not None:
        proxy = existing.proxy
    else:
        proxy = proxy.strip()

    enabled = data.get("enabled", _MISSING)
    if enabled is _MISSING or enabled is None:
        enabled = existing.enabled if existing is not None else True
    else:
        try:
            enabled = _as_bool(enabled)
        except ValueError:
            return _bad("enabled must be true or false")

    note = data.get("note", _MISSING)
    if note is _MISSING or note is None:
        note = existing.note if existing is not None else ""
    elif not isinstance(note, str):
        return _bad("note must be a string")

    profile = account.Profile(
        name=name,
        token=token,
        pray_token=pray_token,
        channel_id=channel_id,
        dashboard_port=dashboard_port,
        proxy=proxy,
        enabled=enabled,
        note=note,
    )
    others = [item for item in profiles if item.name != name]
    errors = account.validate(profile, others)
    if errors:
        return web.json_response(
            {"error": "; ".join(errors), "errors": errors}, status=400
        )

    replaced = False
    for index, item in enumerate(profiles):
        if item.name == name:
            profiles[index] = profile
            replaced = True
            break
    if not replaced:
        profiles.append(profile)
    try:
        account.save(profiles)
    except OSError:
        log.exception("accounts: could not write the profile file")
        return web.json_response(
            {"ok": False, "error": "could not write accounts.json"}, status=500
        )
    return web.json_response({"ok": True, "profile": account.public(profile)})


async def handle_delete(request, dashboard=None) -> web.Response:
    """DELETE /api/accounts/{name} - remove one profile."""
    name = str(request.match_info.get("name", "") or "").strip()
    profiles = account.load()
    kept = [item for item in profiles if item.name != name]
    if len(kept) == len(profiles):
        return web.json_response(
            {"error": f"no account named {name!r}"}, status=404
        )
    cog = _cog(dashboard)
    if cog is not None:
        try:
            stop_result = await asyncio.to_thread(cog.stop, name)
        except Exception:
            log.debug(
                "accounts: delete could not stop %s", name, exc_info=True
            )
            stop_result = None
        if isinstance(stop_result, dict) and stop_result.get("ok") is False:
            error = str(
                stop_result.get("error") or "could not stop the account"
            )
            if "is not running" not in error:
                return web.json_response(
                    {"ok": False, "error": error}, status=400
                )
    try:
        account.save(kept)
    except OSError:
        log.exception("accounts: could not write the profile file")
        return web.json_response(
            {"ok": False, "error": "could not write accounts.json"}, status=500
        )
    return web.json_response({"ok": True, "removed": name})


async def handle_start(request, dashboard=None) -> web.Response:
    """POST /api/accounts/{name}/start - start one account process."""
    name = str(request.match_info.get("name", "") or "").strip()
    cog = await _ensure_cog(dashboard)
    if cog is None:
        return web.json_response(
            {"ok": False, "error": "accounts supervisor is not loaded"},
            status=503,
        )
    try:
        result = await asyncio.to_thread(cog.start, name)
    except Exception:
        log.exception("accounts: start failed")
        return web.json_response(
            {"ok": False, "error": "could not start the account"},
            status=500,
        )
    return web.json_response(result, status=200 if result.get("ok") else 400)


async def handle_stop(request, dashboard=None) -> web.Response:
    """POST /api/accounts/{name}/stop - stop one account process."""
    name = str(request.match_info.get("name", "") or "").strip()
    cog = await _ensure_cog(dashboard)
    if cog is None:
        return web.json_response(
            {"ok": False, "error": "accounts supervisor is not loaded"},
            status=503,
        )
    try:
        result = await asyncio.to_thread(cog.stop, name)
    except Exception:
        log.exception("accounts: stop failed")
        return web.json_response(
            {"ok": False, "error": "could not stop the account"},
            status=500,
        )
    return web.json_response(result, status=200 if result.get("ok") else 400)



_BODY = """\
<style>
.ac-actions{display:flex;flex-wrap:wrap;gap:6px}
.ac-error{min-height:1em;margin:0}
#sc-rows{grid-template-columns:repeat(auto-fill,minmax(260px,1fr))}
.ac-modal-overlay{
  position:fixed;inset:0;z-index:400;background:rgba(5,6,10,0.66);
  display:flex;align-items:flex-start;justify-content:center;
  padding:24px 16px;overflow-y:auto;
}
.ac-modal-overlay[hidden]{display:none}
.ac-modal{width:min(680px,100%);padding:20px}
.ac-modal-head{display:flex;justify-content:space-between;align-items:flex-start;gap:12px;margin-bottom:12px}
.ac-modal-title{margin:0}
.ac-close{min-width:40px;min-height:40px}
.ac-empty-actions{margin-top:12px}
.ac-modal .input[readonly]{opacity:0.65}
#toast{z-index:500}
.confirm-overlay{z-index:450}
</style>
<div class="page-head">
  <div>
    <h1 class="page-title">Accounts</h1>
    <p class="page-sub">Each profile starts one main.py process with its own token, channel and dashboard port.</p>
  </div>
  <div class="page-actions">
    <span class="status-pill waiting" id="ac-pill">idle</span>
    <span class="as-of" id="ac-meta">not read yet</span>
    <button class="btn btn-primary" id="ac-add" type="button">+ Add account</button>
  </div>
</div>

<p class="form-note err" id="ac-poll-error"></p>

<div class="stat-grid">
  <div class="stat"><span>Accounts</span><b id="ac-count">&mdash;</b><small>stored</small></div>
  <div class="stat"><span>Running</span><b id="ac-running">&mdash;</b><small>live processes</small></div>
  <div class="stat"><span>Enabled</span><b id="ac-enabled-count">&mdash;</b><small>may start</small></div>
  <div class="stat"><span>Exited</span><b id="ac-exited">&mdash;</b><small>with a code</small></div>
</div>

<div class="app">
  <section class="card col-12">
    <div class="card-head">
      <div>
        <div class="card-label">profiles</div>
        <div class="card-sub">The supervisor starts one process per account. A profile must be enabled before it can start.</div>
      </div>
    </div>
    <div style="overflow-x:auto">
    <table class="table">
      <thead><tr>
        <th>Account</th><th>Token</th><th>Channel</th>
        <th class="num">Port</th><th>State</th><th>Actions</th>
      </tr></thead>
      <tbody id="ac-rows"></tbody>
    </table></div>
  </section>

  <section class="card col-12">
    <div class="card-head">
      <div>
        <div class="card-label">server secrets</div>
        <div class="card-sub">TOKEN, PRAY_TOKEN and CHANNEL_ID belong to a profile. Use Add account or Edit for those values. Global keys stay in the server environment. Type a new value, then Save. Clear empties the key. A value is never sent back to this page. A restart may be needed before the bot reads a new value.</div>
      </div>
      <div class="page-actions">
        <span class="badge live" id="sc-live">polling</span>
        <span class="as-of" id="sc-updated">not read yet</span>
      </div>
    </div>
    <div class="stat-grid">
      <div class="stat"><span>Set</span><b id="sc-set-count">&mdash;</b><small>keys with a value</small></div>
      <div class="stat"><span>Unset</span><b id="sc-unset-count">&mdash;</b><small>keys with no value</small></div>
    </div>
    <div class="form-grid" id="sc-rows"></div>
    <p class="form-note" id="sc-error"></p>
  </section>
</div>

<div class="ac-modal-overlay" id="ac-modal" hidden>
  <div class="card ac-modal" role="dialog" aria-modal="true" aria-labelledby="ac-form-title" aria-describedby="ac-form-sub">
    <div class="ac-modal-head">
      <div>
        <h2 class="card-label ac-modal-title" id="ac-form-title">Add account</h2>
        <div class="card-sub" id="ac-form-sub">Fill in the token, channel and port. The page never shows a token again.</div>
      </div>
      <button class="btn btn-ghost btn-sm ac-close" id="ac-close" type="button" aria-label="Close dialog">&times;</button>
    </div>
    <form id="ac-form" autocomplete="off">
      <div class="form-grid">
        <div class="field">
          <label class="field-label" for="ac-name">Name</label>
          <input class="input" id="ac-name" name="name" type="text" maxlength="32"
                 placeholder="e.g. main" required aria-describedby="ac-name-hint">
          <small id="ac-name-hint">Lowercase, no spaces.</small>
        </div>
        <div class="field">
          <label class="field-label" for="ac-token">Token</label>
          <input class="input" id="ac-token" name="token" type="password"
                 placeholder="paste the account token" aria-describedby="ac-token-hint">
          <small id="ac-token-hint">Stored in accounts.json.</small>
        </div>
        <div class="field">
          <label class="field-label" for="ac-pray">Pray token</label>
          <input class="input" id="ac-pray" name="pray_token" type="password"
                 placeholder="optional" aria-describedby="ac-pray-hint">
          <small id="ac-pray-hint">Starts praybot.py with the account.</small>
        </div>
        <label class="field switch-field" id="ac-pray-clear-field" hidden>
          <span class="field-label">Clear pray token</span>
          <input id="ac-pray-clear" type="checkbox" aria-describedby="ac-pray-clear-hint">
          <small id="ac-pray-clear-hint">Remove the stored pray token on save. It discards a typed pray token.</small>
        </label>
        <div class="field">
          <label class="field-label" for="ac-channel">Channel ID</label>
          <input class="input" id="ac-channel" name="channel_id" type="number"
                 min="1" step="1" placeholder="e.g. 123456789012345678" aria-describedby="ac-channel-hint">
          <small id="ac-channel-hint">Main automation channel.</small>
        </div>
        <div class="field">
          <label class="field-label" for="ac-port">Dashboard port</label>
          <input class="input" id="ac-port" name="dashboard_port" type="number"
                 min="1024" max="65535" step="1" placeholder="e.g. 8081" aria-describedby="ac-port-hint">
          <small id="ac-port-hint">From 1024 to 65535. Each account needs its own.</small>
        </div>
        <div class="field">
          <label class="field-label" for="ac-proxy">Proxy</label>
          <input class="input" id="ac-proxy" name="proxy" type="text"
                 placeholder="e.g. socks5://127.0.0.1:9050" aria-describedby="ac-proxy-hint">
          <small id="ac-proxy-hint">Blank uses no proxy for a new account.</small>
        </div>
        <label class="field switch-field" id="ac-proxy-clear-field" hidden>
          <span class="field-label">Clear proxy</span>
          <input id="ac-proxy-clear" type="checkbox" aria-describedby="ac-proxy-clear-hint">
          <small id="ac-proxy-clear-hint">Remove the stored proxy on save. It discards a typed proxy.</small>
        </label>
        <div class="field">
          <label class="field-label" for="ac-note">Note</label>
          <input class="input" id="ac-note" name="note" type="text"
                 maxlength="200" placeholder="optional" aria-describedby="ac-note-hint">
          <small id="ac-note-hint">Shown in the Edit dialog only.</small>
        </div>
        <label class="field switch-field">
          <span class="field-label">Enabled</span>
          <input id="ac-enabled" type="checkbox" checked aria-describedby="ac-enabled-hint">
          <small id="ac-enabled-hint">A disabled profile cannot start.</small>
        </label>
      </div>
    </form>
    <div class="form-actions">
      <button class="btn btn-primary" id="ac-save" type="submit" form="ac-form">Save account</button>
      <button class="btn btn-ghost" id="ac-cancel" type="button">Cancel</button>
      <span class="form-note err ac-error" id="ac-error" role="alert"></span>
    </div>
  </div>
</div>
"""

_SCRIPT = r"""
(function(){
'use strict';

const rowsBody = document.getElementById('ac-rows');
const form = document.getElementById('ac-form');
if(!rowsBody || !form) return;

const formTitle = document.getElementById('ac-form-title');
const nameEl = document.getElementById('ac-name');
const tokenEl = document.getElementById('ac-token');
const prayEl = document.getElementById('ac-pray');
const prayClearEl = document.getElementById('ac-pray-clear');
const channelEl = document.getElementById('ac-channel');
const portEl = document.getElementById('ac-port');
const proxyEl = document.getElementById('ac-proxy');
const proxyClearEl = document.getElementById('ac-proxy-clear');
const noteEl = document.getElementById('ac-note');
const enabledEl = document.getElementById('ac-enabled');
const saveBtn = document.getElementById('ac-save');
const cancelBtn = document.getElementById('ac-cancel');
const addBtn = document.getElementById('ac-add');
const closeBtn = document.getElementById('ac-close');
const modal = document.getElementById('ac-modal');
const errorEl = document.getElementById('ac-error');
const metaEl = document.getElementById('ac-meta');
const pill = document.getElementById('ac-pill');
const countEl = document.getElementById('ac-count');
const runningCountEl = document.getElementById('ac-running');
const enabledCountEl = document.getElementById('ac-enabled-count');
const exitedEl = document.getElementById('ac-exited');
const pollErrorEl = document.getElementById('ac-poll-error');
const proxyHintEl = document.getElementById('ac-proxy-hint');
const formSubEl = document.getElementById('ac-form-sub');
const nameHintEl = document.getElementById('ac-name-hint');
const prayHintEl = document.getElementById('ac-pray-hint');
const prayClearField = document.getElementById('ac-pray-clear-field');
const proxyClearField = document.getElementById('ac-proxy-clear-field');

const DASH = '\u2014';
const REFRESH_MS = __REFRESH_MS__;
let profiles = [];
let editing = null;
let busy = false;
let actionBusy = false;
let formDirty = false;
let pollToastShown = false;
let lastOpener = null;
let submitting = false;

function setText(el, value){
  if(el) el.textContent = (value == null || value === '') ? DASH : String(value);
}

function restoreOpenerFocus(){
  let target = lastOpener;
  if(target && target.dataset && target.dataset.action && target.dataset.name){
    const fresh = Array.from(rowsBody.querySelectorAll('button[data-action]')).find(
      function(el){
        return el.dataset.action === target.dataset.action
          && el.dataset.name === target.dataset.name;
      }
    );
    if(fresh) target = fresh;
  }
  if(!target || !target.isConnected) target = addBtn;
  if(target && target.focus) target.focus({preventScroll: true});
}

function setBackgroundInert(on){
  const page = document.getElementById('page');
  const regions = [];
  const header = document.getElementById('header');
  const foot = document.getElementById('page-foot');
  if(header) regions.push(header);
  if(foot) regions.push(foot);
  if(page){
    Array.from(page.children).forEach(function(el){
      if(el.id !== 'ac-modal') regions.push(el);
    });
  }
  regions.forEach(function(el){ el.inert = on; });
}

function hideModal(restoreFocus){
  if(!modal) return;
  modal.hidden = true;
  document.body.style.overflow = '';
  setBackgroundInert(false);
  if(restoreFocus !== false) restoreOpenerFocus();
}

function openModal(opener){
  if(!modal || submitting) return;
  lastOpener = opener || document.activeElement;
  modal.hidden = false;
  document.body.style.overflow = 'hidden';
  setBackgroundInert(true);
  (editing ? tokenEl : nameEl).focus();
}

let closingModal = false;
async function closeModal(){
  if(!modal || modal.hidden || submitting || closingModal) return;
  if(formDirty){
    closingModal = true;
    try{
      if(!(await window.confirmDialog('Discard your changes?', 'Discard'))) return;
    }finally{
      closingModal = false;
    }
    if(submitting) return;
  }
  resetForm();
  hideModal();
}

function cell(value){
  const td = document.createElement('td');
  td.textContent = (value == null || value === '') ? DASH : String(value);
  return td;
}

function actionButton(label, action, name, disabled, danger){
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'btn btn-sm' + (danger ? ' btn-danger' : '');
  btn.textContent = label;
  btn.dataset.action = action;
  btn.dataset.name = name;
  btn.disabled = !!disabled;
  return btn;
}

function stateBadge(profile, state){
  const span = document.createElement('span');
  span.className = 'badge';
  if(!profile.enabled){
    span.classList.add('warn');
    span.textContent = 'disabled';
  }else if(state.running){
    span.classList.add('ok');
    span.textContent = 'running';
  }else if(state.exit_code != null){
    span.classList.add('err');
    span.textContent = 'exited ' + state.exit_code;
  }else{
    span.textContent = 'stopped';
  }
  return span;
}

function accountCell(profile){
  const td = document.createElement('td');
  const wrap = document.createElement('span');
  wrap.style.display = 'flex';
  wrap.style.alignItems = 'center';
  wrap.style.gap = '8px';
  if(profile.avatar_url){
    const img = document.createElement('img');
    img.setAttribute('src', String(profile.avatar_url));
    img.alt = '';
    img.loading = 'lazy';
    img.style.width = '28px';
    img.style.height = '28px';
    img.style.borderRadius = '50%';
    img.addEventListener('error', function(){ img.style.display = 'none'; });
    wrap.appendChild(img);
  }
  const text = document.createElement('span');
  text.style.display = 'block';
  const slug = String(profile.name || '');
  const strong = document.createElement('strong');
  strong.textContent = profile.discord_name ? String(profile.discord_name) : (slug || DASH);
  text.appendChild(strong);
  if(profile.discord_name && String(profile.discord_name) !== slug){
    const sub = document.createElement('small');
    sub.textContent = slug;
    sub.style.display = 'block';
    sub.style.color = 'var(--ink-muted)';
    text.appendChild(sub);
  }
  wrap.appendChild(text);
  td.appendChild(wrap);
  return td;
}

function buildRow(profile, state){
  const tr = document.createElement('tr');
  tr.appendChild(accountCell(profile));
  tr.appendChild(cell(profile.token || 'unset'));
  const channelCell = cell(
    profile.channel_name || (profile.channel_id ? '#' + profile.channel_id : '')
  );
  if(profile.channel_id) channelCell.title = String(profile.channel_id);
  tr.appendChild(channelCell);
  const portCell = cell(profile.dashboard_port);
  portCell.className = 'num';
  tr.appendChild(portCell);

  const stateCell = document.createElement('td');
  stateCell.appendChild(stateBadge(profile, state));
  tr.appendChild(stateCell);

  const actions = document.createElement('td');
  actions.className = 'ac-actions';
  const running = !!state.running;
  actions.appendChild(actionButton(
    'Start', 'start', profile.name, running || !profile.enabled
  ));
  actions.appendChild(actionButton('Stop', 'stop', profile.name, !running));
  actions.appendChild(actionButton('Edit', 'edit', profile.name, false));
  actions.appendChild(actionButton('Delete', 'delete', profile.name, false, true));
  tr.appendChild(actions);
  return tr;
}

function render(data, forceRows){
  profiles = Array.isArray(data && data.profiles) ? data.profiles : [];
  const status = Array.isArray(data && data.status) ? data.status : [];
  const byName = new Map();
  status.forEach(function(row){
    if(row && row.name != null) byName.set(String(row.name), row);
  });

  if(pollErrorEl) pollErrorEl.textContent = '';
  pollToastShown = false;
  let deletedFocusRestore = false;
  if(editing && !profiles.some(function(item){ return item.name === editing; })){
    const wasDirty = formDirty;
    const goneName = editing;
    resetForm();
    hideModal(false);
    forceRows = true;
    deletedFocusRestore = true;
    if(wasDirty) toast('Account ' + goneName + ' was removed. Your edits were closed.', 'warn');
  }
  const focusInsideRows = rowsBody.contains(document.activeElement);
  const modalOpen = modal && !modal.hidden;
  if(!modalOpen && (!focusInsideRows || forceRows)){
  rowsBody.textContent = '';
  if(!profiles.length){
    const tr = document.createElement('tr');
    const td = document.createElement('td');
    td.colSpan = 6;
    const empty = document.createElement('div');
    empty.className = 'empty';
    const title = document.createElement('div');
    title.className = 'empty-title';
    title.textContent = 'No accounts yet';
    empty.append(title, document.createTextNode('Add your first account to get started.'));
    const emptyActions = document.createElement('div');
    emptyActions.className = 'ac-actions ac-empty-actions';
    const addFirst = document.createElement('button');
    addFirst.type = 'button';
    addFirst.className = 'btn btn-primary btn-sm';
    addFirst.textContent = 'Add account';
    addFirst.addEventListener('click', function(){
      resetForm();
      openModal(addFirst);
    });
    emptyActions.appendChild(addFirst);
    empty.appendChild(emptyActions);
    td.appendChild(empty);
    tr.appendChild(td);
    rowsBody.appendChild(tr);
  }else{
    profiles.forEach(function(profile){
      const state = byName.get(String(profile.name)) || {};
      rowsBody.appendChild(buildRow(profile, state));
    });
  }
  }
  if(deletedFocusRestore) restoreOpenerFocus();

  const running = Number(data && data.running) || 0;
  const enabled = profiles.filter(function(item){
    return !!item.enabled;
  }).length;
  const exited = status.filter(function(row){
    return row && row.exit_code != null && !row.running;
  }).length;
  setText(countEl, profiles.length);
  setText(runningCountEl, running);
  setText(enabledCountEl, enabled);
  setText(exitedEl, exited);
  if(pill){
    pill.textContent = running ? running + ' running' : 'idle';
    pill.className = 'status-pill ' + (running ? 'running' : 'waiting');
  }
  setText(metaEl, 'updated ' + new Date().toLocaleTimeString([], {hour12: false}));
}

let queuedForceRefresh = false;
let forceWaiters = [];
async function refresh(forceRows){
  if(busy){
    if(forceRows){
      queuedForceRefresh = true;
      return new Promise(function(resolve){ forceWaiters.push(resolve); });
    }
    return;
  }
  if(document.hidden) return;
  busy = true;
  try{
    render(await api('/api/accounts'), forceRows);
  }catch(e){
    if(pollErrorEl) pollErrorEl.textContent = 'Could not read accounts: ' + e.message;
    if(!pollToastShown){
      pollToastShown = true;
      toast('Could not read accounts: ' + e.message, 'error');
    }
  }finally{
    busy = false;
    const waiters = forceWaiters;
    forceWaiters = [];
    if(queuedForceRefresh){
      queuedForceRefresh = false;
      await refresh(true);
    }
    waiters.forEach(function(resolve){ resolve(); });
  }
}

async function act(name, action, label, btn){
  if(actionBusy) return;
  if(action === 'stop' && !(await window.confirmDialog('Stop the account ' + name + '?', 'Stop account'))) return;
  actionBusy = true;
  if(btn) btn.disabled = true;
  try{
    const data = await api(
      '/api/accounts/' + encodeURIComponent(name) + '/' + action,
      {method: 'POST'}
    );
    let text = label + ' ' + name;
    if(data && data.pid) text += ' (pid ' + data.pid + ')';
    toast(text, 'ok');
    await refresh();
  }catch(e){
    toast(e.message, 'error');
  }finally{
    actionBusy = false;
    if(btn) btn.disabled = false;
  }
}

async function removeAccount(name, btn){
  if(!(await window.confirmDialog('Delete the account ' + name + '?', 'Delete account'))) return;
  if(actionBusy) return;
  actionBusy = true;
  if(btn) btn.disabled = true;
  try{
    await api('/api/accounts/' + encodeURIComponent(name), {method: 'DELETE'});
    toast('Deleted ' + name, 'ok');
    if(editing === name){ resetForm(); hideModal(); }
    await refresh();
  }catch(e){
    toast(e.message, 'error');
  }finally{
    actionBusy = false;
    if(btn) btn.disabled = false;
  }
}

function startEdit(name, opener){
  const profile = profiles.find(function(item){ return item.name === name; });
  if(!profile) return;
  editing = profile.name;
  nameEl.value = profile.name;
  nameEl.readOnly = true;
  tokenEl.value = '';
  tokenEl.placeholder = 'leave blank to keep the stored token';
  tokenEl.required = false;
  prayEl.value = '';
  prayEl.placeholder = profile.pray_token === 'set'
    ? 'leave blank to keep the stored pray token'
    : 'optional, no stored pray token';
  if(prayHintEl) prayHintEl.textContent = profile.pray_token === 'set'
    ? 'A stored pray token exists. Blank keeps it. Starts praybot.py with the account.'
    : 'No stored pray token. Starts praybot.py with the account.';
  prayEl.disabled = false;
  prayClearEl.checked = false;
  if(prayClearField) prayClearField.hidden = false;
  proxyClearEl.checked = false;
  proxyEl.disabled = false;
  if(proxyClearField) proxyClearField.hidden = false;
  channelEl.value = profile.channel_id == null ? '' : String(profile.channel_id);
  channelEl.required = false;
  portEl.value = profile.dashboard_port == null
    ? '' : String(profile.dashboard_port);
  portEl.required = false;
  proxyEl.value = '';
  if(proxyHintEl) proxyHintEl.textContent = profile.proxy ? 'Leave blank to keep the stored proxy.' : 'Blank uses no proxy.';
  formDirty = false;
  noteEl.value = profile.note || '';
  enabledEl.checked = !!profile.enabled;
  formTitle.textContent = 'Edit ' + profile.name;
  if(nameHintEl) nameHintEl.textContent = 'The name cannot change after creation.';
  if(formSubEl) formSubEl.textContent = 'A blank token field keeps the stored token. The page never shows a token again.';
  saveBtn.textContent = 'Save changes';
  errorEl.textContent = '';
  openModal(opener);
}

function resetForm(){
  editing = null;
  formDirty = false;
  if(proxyHintEl) proxyHintEl.textContent = 'Blank uses no proxy for a new account.';
  form.reset();
  nameEl.readOnly = false;
  tokenEl.placeholder = 'paste the account token';
  tokenEl.required = true;
  prayEl.placeholder = 'optional';
  if(prayHintEl) prayHintEl.textContent = 'Starts praybot.py with the account.';
  prayEl.disabled = false;
  prayClearEl.checked = false;
  if(prayClearField) prayClearField.hidden = true;
  proxyClearEl.checked = false;
  proxyEl.disabled = false;
  if(proxyClearField) proxyClearField.hidden = true;
  channelEl.required = true;
  portEl.required = true;
  formTitle.textContent = 'Add account';
  if(nameHintEl) nameHintEl.textContent = 'Lowercase, no spaces.';
  if(formSubEl) formSubEl.textContent = 'Fill in the token, channel and port. The page never shows a token again.';
  saveBtn.textContent = 'Save account';
  errorEl.textContent = '';
}

rowsBody.addEventListener('click', function(ev){
  const target = ev.target;
  if(!target || typeof target.closest !== 'function') return;
  const btn = target.closest('button[data-action]');
  if(!btn || btn.disabled) return;
  const action = btn.dataset.action;
  const name = btn.dataset.name || '';
  if(action === 'start') act(name, 'start', 'Started', btn);
  else if(action === 'stop') act(name, 'stop', 'Stopped', btn);
  else if(action === 'edit') startEdit(name, btn);
  else if(action === 'delete') removeAccount(name, btn);
});

form.addEventListener('submit', async function(ev){
  ev.preventDefault();
  if(submitting) return;
  errorEl.textContent = '';
  const payload = {
    name: nameEl.value.trim(),
    token: tokenEl.value.trim(),
    pray_token: prayClearEl.checked ? '' : prayEl.value.trim(),
    clear_pray_token: !!prayClearEl.checked,
    channel_id: channelEl.value.trim() === '' ? 0 : channelEl.value.trim(),
    dashboard_port: portEl.value === '' ? 0 : Number(portEl.value),
    proxy: proxyClearEl.checked ? '' : proxyEl.value.trim(),
    clear_proxy: !!proxyClearEl.checked,
    enabled: !!enabledEl.checked,
    note: noteEl.value.trim()
  };
  submitting = true;
  saveBtn.disabled = true;
  cancelBtn.disabled = true;
  if(closeBtn) closeBtn.disabled = true;
  const liveInputs = Array.from(form.querySelectorAll('input, select, textarea')).filter(
    function(el){ return !el.disabled; }
  );
  liveInputs.forEach(function(el){ el.disabled = true; });
  let pendingFocus = null;
  try{
    const data = await api('/api/accounts', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(payload)
    });
    const saved = (data && data.profile && data.profile.name) || payload.name;
    toast('Saved ' + saved, 'ok');
    resetForm();
    hideModal(false);
    await refresh(true);
    restoreOpenerFocus();
  }catch(e){
    errorEl.textContent = e.message;
    toast(e.message, 'error');
    const msg = String(e.message || '').toLowerCase();
    pendingFocus = msg.indexOf('proxy') !== -1 ? proxyEl
      : msg.indexOf('pray') !== -1 ? prayEl
      : msg.indexOf('channel') !== -1 ? channelEl
      : msg.indexOf('port') !== -1 ? portEl
      : msg.indexOf('name') !== -1 ? nameEl
      : tokenEl;
  }finally{
    submitting = false;
    saveBtn.disabled = false;
    cancelBtn.disabled = false;
    if(closeBtn) closeBtn.disabled = false;
    liveInputs.forEach(function(el){ el.disabled = false; });
    if(pendingFocus && !pendingFocus.disabled) pendingFocus.focus();
  }
});

form.addEventListener('input', function(){ formDirty = true; });
form.addEventListener('change', function(){ formDirty = true; });
prayClearEl.addEventListener('change', function(){ prayEl.disabled = !!prayClearEl.checked; });
proxyClearEl.addEventListener('change', function(){ proxyEl.disabled = !!proxyClearEl.checked; });
window.addEventListener('beforeunload', function(ev){
  if(formDirty){ ev.preventDefault(); ev.returnValue = ''; }
});

if(addBtn){
  addBtn.addEventListener('click', function(){
    resetForm();
    openModal(addBtn);
  });
}
if(closeBtn) closeBtn.addEventListener('click', function(){ closeModal(); });
cancelBtn.addEventListener('click', function(){ closeModal(); });
if(modal){
  modal.addEventListener('click', function(ev){
    if(ev.target === modal) closeModal();
  });
}
document.addEventListener('keydown', function(ev){
  if(!modal || modal.hidden) return;
  if(ev.target && ev.target.closest && ev.target.closest('#confirm-overlay')) return;
  if(document.getElementById('confirm-overlay')) return;
  if(ev.key === 'Escape'){
    ev.preventDefault();
    closeModal();
    return;
  }
  if(ev.key !== 'Tab') return;
  const focusable = Array.from(
    modal.querySelectorAll('button, input, select, [tabindex]')
  ).filter(function(el){ return !el.disabled && el.offsetParent !== null; });
  if(!focusable.length) return;
  const first = focusable[0];
  const last = focusable[focusable.length - 1];
  const active = document.activeElement;
  if(!modal.contains(active)){
    ev.preventDefault();
    (ev.shiftKey ? last : first).focus();
  }else if(ev.shiftKey && active === first){
    ev.preventDefault();
    last.focus();
  }else if(!ev.shiftKey && active === last){
    ev.preventDefault();
    first.focus();
  }
});

document.addEventListener('visibilitychange', function(){
  if(!document.hidden) refresh();
});

setInterval(function(){
  if(!document.hidden) refresh();
}, REFRESH_MS);

refresh();

})();

(function(){
'use strict';

const host = document.getElementById('sc-rows');
if(!host) return;

const errorLine = document.getElementById('sc-error');
const rows = new Map();

function showError(text){
  if(!errorLine) return;
  errorLine.textContent = text || '';
  errorLine.className = 'form-note' + (text ? ' err' : '');
}

function stateLabel(state){
  return state === 'set' ? 'set' : 'unset';
}

function paint(row, state){
  row.dataset.state = state === 'set' ? 'set' : 'unset';
  const label = row.querySelector('.sc-state');
  if(!label) return;
  label.textContent = stateLabel(state);
  label.className = 'badge sc-state' + (state === 'set' ? ' ok' : '');
}

function paintLive(text, kind){
  const el = document.getElementById('sc-live');
  if(!el) return;
  el.textContent = text;
  el.className = 'badge' + (kind === 'error' ? ' err' : (kind === 'paused' ? '' : ' live'));
}

function currentState(key){
  const row = rows.get(key);
  return row ? (row.dataset.state || 'unset') : 'unset';
}

function setUpdated(){
  const el = document.getElementById('sc-updated');
  if(el) el.textContent = 'updated ' + new Date().toLocaleTimeString([], {hour12: false});
}

function buildRow(item){
  const row = document.createElement('div');
  row.className = 'field';

  const name = document.createElement('div');
  name.className = 'sc-name field-label';
  const key = document.createElement('b');
  key.textContent = String(item.key || '');
  const state = document.createElement('span');
  state.className = 'badge sc-state';
  name.append(key, state);

  const input = document.createElement('input');
  input.type = 'password';
  input.className = 'input';
  input.autocomplete = 'new-password';
  input.spellcheck = false;
  input.placeholder = 'new value';
  input.setAttribute('aria-label', String(item.key || '') + ' value');

  const save = document.createElement('button');
  save.type = 'button';
  save.className = 'btn btn-sm btn-primary';
  const saveIcon = document.createElement('i');
  saveIcon.setAttribute('data-lucide', 'save');
  const saveLabel = document.createElement('span');
  saveLabel.className = 'btn-label';
  saveLabel.textContent = 'Save';
  save.setAttribute('aria-label', 'Save ' + String(item.key || ''));
  save.append(saveIcon, saveLabel);

  const clear = document.createElement('button');
  clear.type = 'button';
  clear.className = 'btn btn-sm';
  const clearIcon = document.createElement('i');
  clearIcon.setAttribute('data-lucide', 'trash-2');
  const clearLabel = document.createElement('span');
  clearLabel.className = 'btn-label';
  clearLabel.textContent = 'Clear';
  clear.setAttribute('aria-label', 'Clear ' + String(item.key || ''));
  clear.append(clearIcon, clearLabel);

  const actions = document.createElement('div');
  actions.className = 'toolbar';
  actions.style.margin = '0';
  actions.style.gap = '6px';
  actions.append(save, clear);

  save.addEventListener('click', function(){
    saveValue(item.key, input, save);
  });
  clear.addEventListener('click', function(){
    clearValue(item.key, input, clear);
  });
  input.addEventListener('keydown', function(event){
    if(event.key === 'Enter') saveValue(item.key, input, save);
  });

  row.append(name, input, actions);
  return row;
}

function render(data){
  const items = (data && Array.isArray(data.keys)) ? data.keys : [];
  const setCount = items.filter(function(item){
    return item && item.state === 'set';
  }).length;
  const setEl = document.getElementById('sc-set-count');
  if(setEl) setEl.textContent = String(setCount);
  const unsetEl = document.getElementById('sc-unset-count');
  if(unsetEl) unsetEl.textContent = String(items.length - setCount);
  items.forEach(function(item){
    const key = String(item.key || '');
    let row = rows.get(key);
    if(!row){
      row = buildRow(item);
      rows.set(key, row);
      host.appendChild(row);
    }
    paint(row, item.state);
  });
  window.refreshIcons && window.refreshIcons();
}

async function refresh(){
  if(document.hidden){
    paintLive('paused', 'paused');
    return;
  }
  try{
    const data = await api('/api/secrets');
    render(data);
    showError('');
    paintLive('polling', 'live');
    setUpdated();
  }catch(e){
    paintLive('error', 'error');
    showError('Could not read the secret state: ' + e.message);
  }
}

async function saveValue(key, input, button){
  const value = input.value;
  if(!value){
    showError('Type a value for ' + key + ' first.');
    toast('Type a value for ' + key + ' first.', 'error');
    return;
  }
  const alreadySet = currentState(key) === 'set';
  const message = alreadySet
    ? key + ' already has a value. Save will replace it. A restart may be needed before the bot reads the new value.'
    : 'Save a value for ' + key + '? A restart may be needed before the bot reads the new value.';
  if(!(await window.confirmDialog(message, 'Save'))) return;
  button.disabled = true;
  try{
    const data = await api('/api/secrets', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({key: key, value: value})
    });
    input.value = '';
    const row = rows.get(key);
    if(row) paint(row, (data && data.state) || 'set');
    showError('');
    toast(key + ' saved', 'ok');
  }catch(e){
    showError(e.message);
    toast(e.message, 'error');
  }finally{
    button.disabled = false;
  }
}

async function clearValue(key, input, button){
  if(!(await window.confirmDialog(
    'Clear ' + key + '? This empties the saved value. A restart may be needed before the bot stops reading it.',
    'Clear'))) return;
  button.disabled = true;
  try{
    const data = await api('/api/secrets/clear', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({key: key})
    });
    input.value = '';
    const row = rows.get(key);
    if(row) paint(row, (data && data.state) || 'unset');
    showError('');
    toast(key + ' cleared', 'ok');
  }catch(e){
    showError(e.message);
    toast(e.message, 'error');
  }finally{
    button.disabled = false;
  }
}

document.addEventListener('visibilitychange', function(){
  if(document.hidden) paintLive('paused', 'paused');
  else refresh();
});

window.pollEvery(refresh, 5000)
refresh();

})();
"""


def env_name() -> str:
    """Return the global secret store name.  Never a full user path."""
    try:
        return secret_store.env_path().name
    except Exception:
        return ".env"


async def _json_object(request) -> dict:
    try:
        data = await request.json()
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _account_key_response(key) -> web.Response | None:
    """Return a 400 response for an account key, or None for a global key."""
    if isinstance(key, str) and key in secret_store.ACCOUNT_KEYS:
        return _bad("Account keys belong to a profile. Use Add account or Edit instead.")
    return None


async def handle_secrets_list(request, dashboard=None) -> web.Response:
    """GET /api/secrets — global key names and their state, never a value."""
    try:
        states = secret_store.status()
    except Exception:
        log.exception("secrets: could not read the secret state")
        return web.json_response(
            {"error": "could not read the secret state"}, status=500
        )
    keys = [
        {"key": key, "state": states.get(key, "unset")}
        for key in secret_store.SECRET_KEYS
        if key not in secret_store.ACCOUNT_KEYS
    ]
    return web.json_response({"keys": keys, "env_path": env_name()})


async def handle_secrets_set(request, dashboard=None) -> web.Response:
    """POST /api/secrets — save one global secret."""
    data = await _json_object(request)
    key = data.get("key")
    value = data.get("value")
    rejected = _account_key_response(key)
    if rejected is not None:
        return rejected
    if not isinstance(key, str) or not key:
        return _bad("key must be a secret name")
    if not isinstance(value, str):
        return _bad("value must be a string")
    try:
        secret_store.set_value(key, value)
    except ValueError as exc:
        return _bad(str(exc))
    except OSError:
        log.exception("secrets: could not write the secret file")
        return web.json_response(
            {"error": "could not write the secret file"}, status=500
        )
    return web.json_response({"ok": True, "state": "set"})


async def handle_secrets_clear(request, dashboard=None) -> web.Response:
    """POST /api/secrets/clear — empty one global secret."""
    data = await _json_object(request)
    key = data.get("key")
    rejected = _account_key_response(key)
    if rejected is not None:
        return rejected
    if not isinstance(key, str) or not key:
        return _bad("key must be a secret name")
    try:
        secret_store.clear_value(key)
    except ValueError as exc:
        return _bad(str(exc))
    except OSError:
        log.exception("secrets: could not write the secret file")
        return web.json_response(
            {"error": "could not write the secret file"}, status=500
        )
    return web.json_response({"ok": True, "state": "unset"})


def register(app, dashboard) -> None:
    """Register the Accounts page and its guarded routes."""
    webui.register(webui.Page(
        slug="accounts",
        title="Accounts",
        nav="Accounts",
        body=_BODY,
        script=_SCRIPT,
        order=85,
        admin=True,
        needs_bot=False,
    ))

    async def list_route(request):
        return await handle_list(request, dashboard)

    async def save_route(request):
        return await handle_save(request, dashboard)

    async def delete_route(request):
        return await handle_delete(request, dashboard)

    async def start_route(request):
        return await handle_start(request, dashboard)

    async def stop_route(request):
        return await handle_stop(request, dashboard)

    app.router.add_get("/api/accounts", dashboard.guard(list_route))
    app.router.add_post("/api/accounts", dashboard.guard(save_route))
    app.router.add_delete(
        "/api/accounts/{name}", dashboard.guard(delete_route)
    )
    app.router.add_post(
        "/api/accounts/{name}/start", dashboard.guard(start_route)
    )
    app.router.add_post(
        "/api/accounts/{name}/stop", dashboard.guard(stop_route)
    )

    async def secrets_list_route(request):
        return await handle_secrets_list(request, dashboard)

    async def secrets_set_route(request):
        return await handle_secrets_set(request, dashboard)

    async def secrets_clear_route(request):
        return await handle_secrets_clear(request, dashboard)

    app.router.add_get("/api/secrets", dashboard.guard(secrets_list_route))
    app.router.add_post("/api/secrets", dashboard.guard(secrets_set_route))
    app.router.add_post("/api/secrets/clear", dashboard.guard(secrets_clear_route))
