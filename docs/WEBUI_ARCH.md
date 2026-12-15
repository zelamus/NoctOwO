# Web control centre — architecture contract

Every feature in this program ships two halves:

1. A runtime half (a module or a cog) that owns its own settings and tests.
2. A web half (a page under `webui/`) so the owner never edits a file by hand.

This document is the contract between the halves. Read it before you write code.

## 1. File ownership

One owner per file. Never edit a file that another brief owns.

| Path | Owner | State |
|---|---|---|
| `cogs/dashboard.py` | webui core | rewritten once, then frozen |
| `webui/__init__.py`, `webui/shell.py`, `webui/auth.py` | webui core | created once, then frozen |
| `webui/<feature>.py` | that feature | free |
| `cogs/<feature>.py` | that feature | free |
| `cogs/analytics.py`, `cogs/watchdog.py`, `cogs/updater.py`, `core/account.py` | that feature | free |
| `core/config.py` | frozen | use `core.config.register_fields` |
| `main.py` | frozen | use the cog protocol |
| `core/shared_state.py` | frozen | add keys only, never rename |
| `tests/test_<feature>*.py` | that feature | free |

A feature that needs a new value in the snapshot reports it. The core owner adds
the field to `core.shared_state.BotStatus` and the key appears in `/api/status`.

Frozen means: do not edit. If a feature needs a change there, report it in your
final message instead.

## 2. Settings without touching `core/config.py`

A feature declares its own fields and registers them at import time:

```python
from core import config

FIELDS = [
    dict(path="autoenhance.enabled", type="bool", default=False,
         label="Auto-enhance", section="Auto-enhance",
         help="Upgrade HuntBot traits with essence."),
    dict(path="autoenhance.reserve_essence", type="int", default=500,
         label="Essence reserve", section="Auto-enhance",
         help="Never spend essence below this amount.", min=0),
]
config.register_fields(FIELDS)
```

Field keys: `path`, `type`, `default`, `label`, `section`, `help`, and optional
`choices`, `min`, `max`, `read_only`, `hidden`, `step`, `placeholder`.

Allowed types: `bool`, `int`, `float`, `str`, `choice`, `int_list`, `str_list`,
`json`. Read with `config.get("path")`. The Config page renders the field
automatically, so a new setting needs no HTML.

Rules:

- Call `register_fields` at module import, once, at the top level.
- A registered path is permanent for the process. Never reuse a path.
- Add `enabled` as the first field of every feature. Default it to `False`
  for anything that spends, transfers, or deletes value.

## 3. Pages without touching `cogs/dashboard.py`

`webui/__init__.py` exposes:

```python
@dataclass
class Page:
    slug: str                     # URL: /p/<slug>
    title: str                    # <title>
    nav: str                      # nav label
    body: str | Callable[[Any], str] = ""   # HTML, or a function of the dashboard cog
    script: str = ""              # inline JS, injected before </body>
    order: int = 100              # nav order
    admin: bool = True            # hidden from the nav until admin is unlocked

def register(page: Page) -> None: ...
def set_base_css(css: str) -> None: ...      # called by the core, do not call
def render(page: Page, dashboard: Any) -> str: ...
```

A feature module exposes one function and registers its routes there:

```python
def register(app, dashboard) -> None:
    webui.register(webui.Page(slug="autoenhance", title="Auto-enhance",
                              nav="Enhance", body=_BODY, script=_SCRIPT,
                              order=30, admin=True))
    app.router.add_get("/api/autoenhance", dashboard.guard(_handle_state))
    app.router.add_post("/api/autoenhance/run", dashboard.guard(_handle_run))
```

`dashboard.guard(handler)` wraps a handler with the admin gate and returns a
`web.Handler`. Use it for every route that reads state or changes state. Do not
invent a second gate.

The core loads every module in the `webui` package that exposes
`register(app, dashboard)`. It uses `pkgutil` discovery, so a new page needs no
edit outside its own module. A module that fails to import is logged and
skipped; `auth` and `shell` are core and never register a page.

## 4. Page conventions

- Inline CSS only, appended to the shared stylesheet. No CDN script, no build
  step, no framework. The dashboard must work on a LAN with no internet.
- Reuse the existing tokens: `--surface`, `--hairline`, `--accent`, `--green`,
  `--amber`, `--red`, `--ink`, `--ink-dim`, `--mono`, `--sans`, `--radius`.
- Use the shared card markup: `<section class="card"><div class="card-label">…`.
- Every mutation shows a result: success toast or an inline error line. Never a
  silent no-op.
- Poll live values with `fetch()` on an interval of 5 s or more. Stop polling
  when `document.hidden`.
- Escape every value that came from Discord or from a user before you insert it
  into HTML. Use `textContent`, not `innerHTML`, for untrusted strings.
- No secret ever reaches HTML, JSON, a log line, or an error message. A secret
  field shows `set` or `unset` and nothing else.

### Icons (Lucide)

Icons come from Lucide. The library is vendored at `webui/assets/lucide.min.js` and served at `/assets/lucide.min.js`. A page must never load Lucide from a CDN. The dashboard must work on a LAN with no internet.
Markup form: `<i data-lucide="name"></i>`. The script replaces it with an svg.
Function `refreshIcons()` in `HELPERS_JS` re-runs `createIcons`. Call it after a script writes `innerHTML` that contains `data-lucide` elements.
Icon size comes from `PAGE_CSS` rules for `.lucide` in context. Add a context rule when a new surface needs a different size.

## 5. Authentication

`webui/auth.py` owns the gate.

- `DASHBOARD_PASSWORD` in `.env` turns the login on. Empty or missing means the
  dashboard stays public, as it is today.
- Password check: `hashlib.scrypt` with a random salt, compared with
  `hmac.compare_digest`.
- Session: random 32-byte token in an in-memory store, cookie `owo_session`,
  `HttpOnly`, `SameSite=Strict`, `Secure` only when the connection itself is
  TLS (never from `X-Forwarded-Proto`), `Max-Age` from
  `dashboard.session_hours`. A password change ends every open session.
- Failed logins: 5 per IP, then a 5-minute lockout. Count in memory only.
- Loopback bypass: `dashboard.auth_local_bypass` (default `True`) skips the
  login for `127.0.0.1` and `::1`.
- Local full access: `dashboard.local_full_access` (default `True`) lets a
  loopback client read and write every guarded route without the admin combo.
  It removes the chicken-and-egg of editing a file to reach the page that
  edits files. It applies only while no password is set: a password already
  covers the local client.
- Routes: `GET /login`, `POST /login`, `POST /logout`.
- A request without a session gets `302` to `/login?next=<path>` for HTML and
  `401 {"error":"auth"}` for `/api/*`. The `next` value must be one slash
  followed by printable ASCII, so it cannot become a redirect to another site.
- The password is the admin credential. A logged-in client may use every route,
  the destructive admin ones included. The IP allowlist plus the click combo
  stay as the way in when no password is set.
- `dashboard.guard(handler)` passes a request when any gate is open: the admin
  combo, a valid session, or local full access with no password set. A denied
  request gets `403 {"error":"not allowed"}`.

## 6. Live state

`core.shared_state.get_snapshot()` is the only source of live state. Add keys, never
rename one. A feature that needs a new value calls
`core.shared_state.update(<key>=<value>)` from its tick.

The status page polls `/api/status` with an `If-None-Match` ETag. A feature page
may poll its own endpoint, and must send an ETag too when the payload is large.

## 7. Cog protocol

```python
from discord.ext import commands

class AutoEnhance(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def tick(self, channel) -> None:
        """Called once per main-loop cycle. Must be fast and must not raise."""
```

Rules:

- `tick` returns in well under a second. Do slow work in a task you own.
- Catch your own exceptions and log them. The loop already guards you, but a
  silent failure hides a bug.
- Send through `main.send(channel, text)` or `main.send_chat(...)`. Import
  `main` inside the function, never at module top level: `main` imports cogs.
- Never read `message_queue.get()` directly. Use `main.wait_for_owo*` with
  `main.owo_listener_lock`.
- Read settings with `config.get` on every tick. The owner edits them live.
- Respect `main.RUN_PAUSED`, `main.CAPTCHA_HOLD`, and the humanizer pause. The
  main loop already stops ticking while paused, but a background task must
  check `main.CAPTCHA_HOLD` before it sends.
- A route that sends on demand returns `409` while `main.CAPTCHA_HOLD` or
  `main.RUN_PAUSED` is set. `main.send` waits for the hold to clear, so a
  request that called it would hang. A dry run may still pass.

## 8. Dry run

Every feature that spends, transfers, sells, or deletes value ships a
`<feature>.dry_run` setting, default `True`, and a `dry_run` argument on the
public entry point. In dry-run mode the feature logs the exact command it would
send and emits a `core.shared_state` event, and sends nothing.

## 9. Tests

- Add `tests/test_<feature>.py`. No network, no Discord, no real sleeps.
- Monkeypatch `main.send` and `config.get` (or patch `config._values`) instead
  of running the bot.
- Cover: the disabled path, the dry-run path, the happy path, and one failure
  path.
- The whole suite must stay green: `.\.venv\Scripts\python.exe -m pytest tests/ -q`.

## 10. Definition of done

A feature is done when all of these hold:

1. Settings appear under `/config` in their own section, with help text.
2. A page appears in the nav and works from a browser on the LAN.
3. The page can turn the feature on and off, and edit every setting the feature
   needs. No file edit is required for normal use.
4. Dry run works and is the default for anything that spends value.
5. Tests cover the feature and the suite is green.
6. No secret is exposed and no existing snapshot key changed.
7. The final message lists the files, the commands you ran, and their output.
