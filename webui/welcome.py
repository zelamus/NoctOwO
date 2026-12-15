"""webui/welcome.py — first-run setup inside the normal dashboard.

The page is a normal site page. It appears at ``/welcome`` and ``/p/welcome``
with the same header, nav and footer as every other page. While no token and
channel are stored, the status page sends the browser here.

The flow holds the token in memory until the check passes:

1. The page signs in once and reads the server and channel list.
2. The user picks a channel, or types an ID as a fallback.
3. The page writes the token and channel, then starts the bot in the same
   process.

No route in this module returns a token.
"""

from __future__ import annotations

import asyncio
import html
import logging
import os
import time

from aiohttp import web

import webui
from cogs import secrets as secret_store
from cogs import setup_verify
from core import config, setup_checks, shared_state
from webui import auth

log = logging.getLogger(__name__)

VERIFY_TIMEOUT_S = 90.0
PENDING_TTL_S = 900.0
FORCE_ENV = "OWOSELF_FORCE_SETUP"

FIELDS = [
    dict(
        path="dashboard.welcome_done",
        type="bool",
        default=False,
        label="Setup completed",
        hidden=True,
        section="Dashboard",
        read_only=True,
        help="The Welcome page sets this. Clear it to show the walkthrough again.",
    ),
    dict(
        path="dashboard.setup_account",
        type="str",
        default="",
        label="Setup account",
        hidden=True,
        section="Dashboard",
        read_only=True,
        help="The Discord account that finished the walkthrough. Not a secret.",
    ),
    dict(
        path="bootstrap.verified",
        type="bool",
        default=False,
        label="Token check passed",
        hidden=True,
        section="Setup",
        read_only=True,
        help="Set after a token check. A change to the token or the channel clears it.",
    ),
]

config.register_fields(FIELDS)

_PENDING: dict[str, object] = {}
_LOCK = asyncio.Lock()


def _configured() -> bool:
    """True when a real token and channel are stored."""
    return setup_checks.is_configured()


def _bot_online(dashboard) -> bool:
    try:
        return bool(dashboard.bot_online)
    except Exception:
        return False


def _force() -> bool:
    return str(os.getenv(FORCE_ENV, "")).strip().lower() in {"1", "true", "yes"}


def _pending_valid() -> bool:
    if not _PENDING.get("token"):
        return False
    age = time.monotonic() - float(_PENDING.get("at") or 0.0)
    return age <= PENDING_TTL_S


def _clear_pending() -> None:
    _PENDING.clear()


def _account() -> str:
    return str(config.get("dashboard.setup_account", "") or "")


def _channel_id() -> str:
    value = (
        secret_store.effective_values().get("CHANNEL_ID")
        or config.get("general.channel_id")
        or ""
    )
    return str(value or "")


def mark_verified(value: bool) -> None:
    """Record the result of a token check."""
    try:
        config.set_internal({"bootstrap.verified": bool(value)})
    except Exception:
        log.exception("welcome: could not write the verified marker")


def verified() -> bool:
    return bool(config.get("bootstrap.verified", False))


def _bad(message: str, status: int = 400) -> web.Response:
    return web.json_response({"ok": False, "error": message}, status=status)


def _local(handler):
    """Allow setup actions from the machine that runs the bot only.

    A missing remote or an address that does not parse fails closed.
    The refusal is JSON with an ``error`` key, so ``window.api`` shows
    the real message to the user.
    """

    async def wrapped(request: web.Request) -> web.StreamResponse:
        if not auth.request_is_local(request):
            return _bad("the setup actions answer on this machine only", 403)
        return await handler(request)

    return wrapped


def _guild_payload(result: setup_verify.VerifyResult) -> list[dict]:
    return [
        {
            "id": guild.id,
            "name": guild.name,
            "channels": [
                {
                    "id": channel.id,
                    "name": channel.name,
                    "category": channel.category,
                }
                for channel in guild.channels
            ],
        }
        for guild in result.guilds
    ]


def _channel_entry(channel_id: str):
    for guild in _PENDING.get("guilds") or ():
        for channel in guild.channels:
            if channel.id == channel_id:
                return channel
    return None


def _page_body(dashboard=None) -> str:
    if _configured() and not _force():
        return _complete_body(dashboard)
    return _wizard_body()


def _complete_body(dashboard=None) -> str:
    online = _bot_online(dashboard)
    badge = (
        '<span class="badge ok">online</span>'
        if online
        else '<span class="badge warn">offline</span>'
    )
    account = html.escape(_account() or "the saved account")
    channel = html.escape(_channel_id() or "the saved channel")
    if online:
        actions = '<a class="btn btn-primary" href="/">Open the dashboard</a>'
        note = "The token and channel are saved. The bot is online."
    else:
        actions = (
            '<button id="wz-start" class="btn btn-primary" type="button">'
            "Start the bot</button>"
            '<a class="btn" href="/p/maintenance">Maintenance</a>'
        )
        note = "The token and channel are saved. The bot is offline."
    return f"""
<style>{_STYLE}</style>
<div class="page-head">
  <div>
    <div class="card-label">Setup</div>
    <h1 class="page-title">The bot is configured</h1>
    <p class="page-sub">{account} · channel {channel}</p>
  </div>
  <div class="page-actions">
    <a class="btn" href="/p/accounts">Accounts</a>
    <a class="btn" href="/p/accounts">Secrets</a>
    <a class="btn" href="/config">Settings</a>
  </div>
</div>
<div class="wz">
  <section class="card">
    <div class="card-head">
      <div><div class="card-label">Status</div><div class="card-title">Bot {badge}</div></div>
    </div>
    <p class="card-sub">{note}</p>
    <p class="form-note">To change the account, stop the bot on Maintenance, then clear the token on Secrets and reload this page.</p>
    <div class="wz-actions">
      {actions}
    </div>
  </section>
</div>
"""


def _wizard_body() -> str:
    return f"""
<style>{_STYLE}</style>
<div class="page-head">
  <div>
    <div class="card-label">First run</div>
    <h1 class="page-title">Connect your account</h1>
    <p class="page-sub">The site is already running. The bot starts as soon as the token and the channel are ready.</p>
  </div>
</div>
<div class="wz" id="wz">
  <div class="wz-rail" aria-hidden="true">
    <span class="wz-dot on" data-dot="0"></span>
    <span class="wz-dot" data-dot="1"></span>
    <span class="wz-dot" data-dot="2"></span>
  </div>

  <section class="card wz-step on" data-step="token">
    <div class="card-label">Step 1 of 2</div>
    <h2 class="card-title" tabindex="-1">Discord token</h2>
    <p class="card-sub">Paste the user token. This page signs in once to read the server and channel list. The token is not saved until you finish.</p>
    <label class="field">
      <span class="field-label">Token</span>
      <input id="wz-token" class="input" type="password" autocomplete="off" spellcheck="false" placeholder="Paste the Discord token">
    </label>
    <p id="wz-error" class="form-note err" aria-live="polite"></p>
    <div class="wz-actions">
      <button id="wz-check" class="btn btn-primary" type="button">Check token</button>
    </div>
  </section>

  <section class="card wz-step" data-step="channel">
    <div class="card-label">Step 2 of 2</div>
    <h2 class="card-title" tabindex="-1">Server and channel</h2>
    <p class="card-sub">Pick a channel where OwO answers. Announcement channels appear only when you can post in them.</p>
    <label class="field">
      <span class="field-label">Search</span>
      <input id="wz-search" class="input" placeholder="Filter servers and channels">
    </label>
    <div class="wz-grid">
      <label class="field">
        <span class="field-label">Server</span>
        <select id="wz-guild" class="select"></select>
      </label>
      <label class="field">
        <span class="field-label">Channel</span>
        <select id="wz-channel" class="select"></select>
      </label>
    </div>
    <details class="wz-manual">
      <summary>Enter a channel ID instead</summary>
      <label class="field">
        <span class="field-label">Channel ID</span>
        <input id="wz-manual" class="input" inputmode="numeric" placeholder="17 to 20 digits">
      </label>
    </details>
    <div class="wz-actions">
      <button id="wz-back-token" class="btn" type="button">Back</button>
      <button id="wz-pick" class="btn btn-primary" type="button">Finish and start</button>
    </div>
  </section>

  <section class="card wz-step" data-step="starting">
    <div class="card-label">Starting</div>
    <h2 class="card-title" tabindex="-1">Connecting to Discord</h2>
    <p id="wz-start-text" class="card-sub">The login passed. This page moves to the dashboard when the bot is online.</p>
    <div class="wz-actions">
      <button id="wz-retry" class="btn" type="button" hidden>Retry</button>
    </div>
  </section>
</div>
"""


_STYLE = """
.wz{max-width:760px}
.wz-rail{display:flex;gap:8px;margin:0 0 18px}
.wz-dot{width:32px;height:4px;border-radius:99px;background:var(--hairline)}
.wz-dot.on{background:var(--accent)}
.wz-step{display:none}
.wz-step.on{display:block}
.wz-actions{display:flex;gap:10px;justify-content:flex-end;margin-top:18px;flex-wrap:wrap}
.wz-grid{display:grid;grid-template-columns:1fr 1fr;gap:14px}
.wz-manual{margin-top:14px;color:var(--ink-dim)}
.wz-manual summary{cursor:pointer;font-size:13px;margin-bottom:10px}
.form-note.err{color:var(--red)}
.form-note.err:empty{display:none}
@media(max-width:640px){.wz-grid{grid-template-columns:1fr}}
"""


_SCRIPT = """
(function(){
  const $ = (id) => document.getElementById(id);
  const steps = ['token', 'channel', 'starting'];
  let guilds = [];

  function show(name){
    document.querySelectorAll('.wz-step').forEach((el) => {
      el.classList.toggle('on', el.dataset.step === name);
    });
    const index = steps.indexOf(name);
    document.querySelectorAll('.wz-dot').forEach((el, i) => {
      el.classList.toggle('on', i <= index);
    });
    if (name !== 'starting' && $('wz-error')) $('wz-error').textContent = '';
    const heading = document.querySelector('.wz-step.on h2');
    if (heading) heading.focus();
  }

  function fail(message){
    const el = $('wz-error');
    if (el) el.textContent = message || 'The request failed.';
    if (window.toast) toast(message || 'The request failed.', 'error');
  }

  function post(path, payload){
    return window.api(path, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(payload || {})
    });
  }

  function fillGuilds(){
    const select = $('wz-guild');
    const filter = ($('wz-search').value || '').toLowerCase();
    select.innerHTML = '';
    guilds.filter((guild) => {
      if (!filter) return true;
      if (guild.name.toLowerCase().includes(filter)) return true;
      return guild.channels.some((channel) => channel.name.toLowerCase().includes(filter));
    }).forEach((guild) => {
      const option = document.createElement('option');
      option.value = guild.id;
      option.textContent = guild.name + ' (' + guild.channels.length + ')';
      select.appendChild(option);
    });
    fillChannels();
  }

  function fillChannels(){
    const guild = guilds.find((item) => item.id === $('wz-guild').value);
    const select = $('wz-channel');
    const filter = ($('wz-search').value || '').toLowerCase();
    select.innerHTML = '';
    if (!guild) return;
    guild.channels.filter((channel) => {
      if (!filter) return true;
      return channel.name.toLowerCase().includes(filter)
        || (guild.name + ' ' + channel.name).toLowerCase().includes(filter);
    }).forEach((channel) => {
      const option = document.createElement('option');
      option.value = channel.id;
      option.textContent = channel.category ? channel.category + ' / ' + channel.name : channel.name;
      select.appendChild(option);
    });
  }

  async function checkToken(){
    const token = $('wz-token').value.trim();
    if (!token) return fail('Paste the token first.');
    const button = $('wz-check');
    button.disabled = true;
    button.textContent = 'Checking...';
    try {
      const data = await post('/api/welcome/token', {token});
      guilds = data.guilds || [];
      if (!guilds.length) return fail('The account cannot post in any server channel.');
      fillGuilds();
      show('channel');
    } catch (err) { fail(err.message); }
    finally { button.disabled = false; button.textContent = 'Check token'; }
  }

  async function pickChannel(){
    const manual = ($('wz-manual').value || '').trim();
    const channelId = manual || $('wz-channel').value;
    if (!channelId) return fail('Pick a channel first.');
    $('wz-pick').disabled = true;
    try {
      await post('/api/welcome/channel', {channel_id: channelId});
      await post('/api/welcome/finish', {});
      show('starting');
      poll();
    } catch (err) { fail(err.message); $('wz-pick').disabled = false; }
  }

  async function poll(){
    const startedAt = Date.now();
    for (let i = 0; i < 80; i++) {
      $('wz-start-text').textContent = 'Waiting for the bot to come online... ' + Math.floor((Date.now() - startedAt) / 1000) + 's elapsed';
      await new Promise((resolve) => setTimeout(resolve, 1500));
      try {
        const data = await window.api('/api/status');
        if (data && data.bot_online) { location.replace('/'); return; }
      } catch (err) { /* the site may still be starting */ }
    }
    $('wz-start-text').textContent = 'The bot did not come online. Check the log, then retry.';
    $('wz-retry').hidden = false;
  }

  async function retry(){
    $('wz-retry').hidden = true;
    try {
      await post('/api/welcome/retry', {});
      poll();
    } catch (err) {
      $('wz-start-text').textContent = err.message;
      $('wz-retry').hidden = false;
    }
  }

  async function startNow(){
    const button = $('wz-start');
    if (button) { button.disabled = true; button.textContent = 'Starting...'; }
    try {
      await post('/api/welcome/retry', {});
      for (let i = 0; i < 40; i++) {
        await new Promise((resolve) => setTimeout(resolve, 1500));
        try {
          const data = await window.api('/api/status');
          if (data && data.bot_online) { location.replace('/'); return; }
        } catch (err) { /* the site may still be starting */ }
      }
      fail('The bot did not come online. Check the log, then retry.');
    } catch (err) {
      fail(err.message);
    }
    if (button) { button.disabled = false; button.textContent = 'Start the bot'; }
  }

  function bind(id, event, handler){
    const el = $(id);
    if (el) el.addEventListener(event, handler);
  }

  bind('wz-check', 'click', checkToken);
  bind('wz-token', 'keydown', (event) => {
    if (event.key === 'Enter') checkToken();
  });
  bind('wz-search', 'input', fillGuilds);
  bind('wz-guild', 'change', fillChannels);
  bind('wz-pick', 'click', pickChannel);
  bind('wz-back-token', 'click', () => show('token'));
  bind('wz-retry', 'click', retry);
  bind('wz-start', 'click', startNow);
})();
"""


def register(app, dashboard) -> None:
    """Register the welcome page and its guarded routes."""
    webui.register(webui.Page(
        slug="welcome",
        title="Welcome",
        nav="Welcome",
        body=_body,
        script=_SCRIPT,
        order=1,
        admin=True,
        group="top",
        desc="First-run setup",
        needs_bot=False,
        nav_hidden=True,
    ))

    async def handle_page(request: web.Request) -> web.Response:
        admin_open = bool(dashboard.access_open(request))
        page = next(
            (item for item in webui.pages(admin_open) if item.slug == "welcome"),
            None,
        )
        if page is None and not _configured():
            page = next(
                (item for item in webui.pages(True) if item.slug == "welcome"),
                None,
            )
        if page is None:
            raise web.HTTPNotFound()
        return web.Response(
            text=webui.render(page, dashboard, admin_open=admin_open),
            content_type="text/html",
            charset="utf-8",
        )

    async def handle_state(request: web.Request) -> web.Response:
        pending = _pending_valid()
        return web.json_response({
            "ok": True,
            "configured": _configured(),
            "bot_online": _bot_online(dashboard),
            "force": _force(),
            "pending": pending,
            "account": _PENDING.get("account", "") if pending else "",
            "guilds": _guild_payload_dicts() if pending else [],
        })

    async def handle_token(request: web.Request) -> web.Response:
        if _configured() and not _force():
            return _bad("the bot is already configured. Change it on the Accounts page.", 409)
        data = await _json_object(request)
        token = setup_checks.normalize(data.get("token", ""))
        problem = setup_checks.check_token(token)
        if problem:
            return _bad(problem)
        async with _LOCK:
            result = await setup_verify.verify_async(
                token, "", timeout=VERIFY_TIMEOUT_S
            )
        if not result.ok:
            return _bad(result.error)
        _PENDING.update({
            "token": token,
            "account": result.account,
            "user_id": result.user_id,
            "guilds": result.guilds,
            "channel_id": "",
            "channel": "",
            "at": time.monotonic(),
        })
        return web.json_response({
            "ok": True,
            "account": result.account,
            "user_id": result.user_id,
            "guilds": _guild_payload(result),
        })

    async def handle_channel(request: web.Request) -> web.Response:
        if not _pending_valid():
            return _bad("check the token first.")
        data = await _json_object(request)
        channel_id = setup_checks.normalize(data.get("channel_id", ""))
        problem = setup_checks.check_channel_id(channel_id)
        if problem:
            return _bad(problem)
        found = _channel_entry(channel_id)
        if found is not None:
            _PENDING["channel_id"] = found.id
            _PENDING["channel"] = found.name
            return web.json_response({
                "ok": True,
                "channel": found.name,
                "manual": False,
            })
        token = str(_PENDING.get("token") or "")
        async with _LOCK:
            result = await setup_verify.verify_async(
                token, channel_id, timeout=VERIFY_TIMEOUT_S
            )
        if not result.ok:
            return _bad(result.error)
        _PENDING["channel_id"] = channel_id
        _PENDING["channel"] = result.channel or channel_id
        _PENDING["guilds"] = result.guilds
        return web.json_response({
            "ok": True,
            "channel": _PENDING["channel"],
            "manual": True,
        })

    async def handle_finish(request: web.Request) -> web.Response:
        if not _pending_valid() or not _PENDING.get("channel_id"):
            return _bad("pick a channel first.")
        if _bot_online(dashboard):
            return _bad("stop the bot before you change the account.", 409)
        token = str(_PENDING.get("token") or "")
        channel_id = str(_PENDING.get("channel_id") or "")
        account = str(_PENDING.get("account") or "")
        starter = getattr(dashboard, "start_bot", None)
        if starter is None:
            return _bad("this dashboard cannot start the bot.", 400)
        try:
            secret_store.set_value("TOKEN", token)
            secret_store.set_value("CHANNEL_ID", channel_id)
        except Exception:
            log.exception("welcome: could not write the setup values")
            return _bad("could not write the secret file", 500)
        try:
            await starter()
        except Exception as exc:
            log.exception("welcome: the bot could not start")
            return _bad(f"the bot could not start: {type(exc).__name__}", 500)
        mark_verified(True)
        try:
            config.set_internal({
                "dashboard.welcome_done": True,
                "dashboard.setup_account": account,
            })
        except Exception:
            log.exception("welcome: could not write the setup markers")
        _clear_pending()
        await shared_state.add_event(
            shared_state.EventKind.SYSTEM,
            f"\u2705 Setup finished for {account}",
            shared_state.EventPriority.OK,
        )
        return web.json_response({"ok": True, "starting": True})

    async def handle_retry(request: web.Request) -> web.Response:
        if not _configured():
            return _bad("the token and channel are not saved.")
        starter = getattr(dashboard, "start_bot", None)
        if starter is None:
            return _bad("the dashboard cannot start the bot.", 400)
        try:
            await starter()
        except Exception as exc:
            log.exception("welcome: retry failed")
            return _bad(f"the bot could not start: {type(exc).__name__}", 500)
        return web.json_response({"ok": True, "starting": True})

    async def handle_reset(request: web.Request) -> web.Response:
        _clear_pending()
        return web.json_response({"ok": True})

    async def handle_page_guarded(request: web.Request) -> web.StreamResponse:
        if not _configured():
            return await handle_page(request)
        return await dashboard.guard(handle_page)(request)

    app.router.add_get("/welcome", handle_page_guarded)
    app.router.add_get("/api/welcome", dashboard.guard(_local(handle_state)))
    app.router.add_post("/api/welcome/token", dashboard.guard(_local(handle_token)))
    app.router.add_post("/api/welcome/channel", dashboard.guard(_local(handle_channel)))
    app.router.add_post("/api/welcome/finish", dashboard.guard(_local(handle_finish)))
    app.router.add_post("/api/welcome/retry", dashboard.guard(_local(handle_retry)))
    app.router.add_post("/api/welcome/reset", dashboard.guard(_local(handle_reset)))


def _body(dashboard=None) -> str:
    return _page_body(dashboard)


async def _json_object(request: web.Request) -> dict:
    try:
        data = await request.json()
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _guild_payload_dicts() -> list[dict]:
    guilds = _PENDING.get("guilds") or ()
    return [
        {
            "id": guild.id,
            "name": guild.name,
            "channels": [
                {
                    "id": channel.id,
                    "name": channel.name,
                    "category": channel.category,
                }
                for channel in guild.channels
            ],
        }
        for guild in guilds
    ]
