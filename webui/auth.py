"""webui/auth.py — password gate for the dashboard.

``DASHBOARD_PASSWORD`` in the environment turns the login on.  Empty or
missing keeps the dashboard public, exactly as before.

Login and admin are separate gates: this module only decides whether a client
may reach the dashboard at all.  The admin allowlist and click combo stay in
``cogs/dashboard.py``.

No secret reaches HTML, JSON, a log line, or an error message.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import ipaddress
import logging
import math
import os
import re
import secrets
import time
from urllib.parse import quote

from aiohttp import web

from core import config
from webui import shell

log = logging.getLogger(__name__)

COOKIE_NAME = "owo_session"
MAX_FAILURES = 5
LOCKOUT_SECS = 300

_SCRYPT_N = 2**14
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32
_SALT_BYTES = 16

FIELDS = [
    dict(
        path="dashboard.session_hours",
        type="int",
        default=12,
        min=1,
        max=720,
        label="Session length (h)",
        section="Dashboard",
        help="How long one dashboard login stays valid.",
    ),
    dict(
        path="dashboard.auth_local_bypass",
        type="bool",
        default=True,
        label="Local login bypass",
        section="Dashboard",
        help=(
            "Skip the login for a client on this machine: loopback, or the "
            "address the site is bound to."
        ),
    ),
    dict(
        path="dashboard.local_full_access",
        type="bool",
        default=True,
        label="Local full access",
        section="Dashboard",
        help=(
            "Let a client on this machine change settings without the admin "
            "combo. It applies only while no dashboard password is set."
        ),
    ),
]

config.register_fields(FIELDS)

_sessions: dict[str, float] = {}
_failures: dict[str, int] = {}
_locked: dict[str, float] = {}
_hash_cache: tuple[str, str] | None = None

_LOGIN_CSS = """\
.login-card{max-width:380px;margin:48px auto;display:flex;flex-direction:column;gap:10px}
.login-card form{display:flex;flex-direction:column;gap:10px}
.login-card input[type=password]{
  background:var(--surface-h,#1C2030);color:var(--ink,#E8E4E0);
  border:1px solid var(--hairline,#1E2230);border-radius:var(--radius-sm,6px);
  padding:8px 10px;font-family:var(--mono,monospace);font-size:0.84rem;outline:none;
}
.login-card input[type=password]:focus{border-color:var(--accent,#5e6ad2)}
.login-error{font-family:var(--mono,monospace);font-size:0.75rem;color:var(--red,#FF6B6B);min-height:1em}
.login-note{font-family:var(--mono,monospace);font-size:0.72rem;color:var(--ink-muted,#5A5560)}
"""




def _password() -> str:
    """The configured password.  Empty means the gate is off."""
    return os.getenv("DASHBOARD_PASSWORD", "") or ""


def hash_password(password: str) -> str:
    """Return ``scrypt$<salt_hex>$<hash_hex>`` for a password."""
    salt = os.urandom(_SALT_BYTES)
    digest = hashlib.scrypt(
        str(password).encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
    )
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    """Compare a password against a stored hash in constant time."""
    try:
        algo, salt_hex, hash_hex = str(stored).split("$")
    except (AttributeError, ValueError):
        return False
    if algo != "scrypt":
        return False
    try:
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
    except ValueError:
        return False
    if not salt or not expected:
        return False
    try:
        digest = hashlib.scrypt(
            str(password).encode("utf-8"),
            salt=salt,
            n=_SCRYPT_N,
            r=_SCRYPT_R,
            p=_SCRYPT_P,
            dklen=len(expected),
        )
    except (ValueError, MemoryError):
        return False
    return hmac.compare_digest(digest, expected)


def _stored_hash() -> str:
    """Hash of the configured password, cached until the password changes."""
    global _hash_cache
    current = _password()
    if _hash_cache is None or _hash_cache[0] != current:
        if _hash_cache is not None:
            _sessions.clear()
        _hash_cache = (current, hash_password(current))
    return _hash_cache[1]




def create_session(hours: int | float | None = None) -> str:
    """Create a session token that expires after ``hours`` hours."""
    if hours is None:
        hours = _session_hours()
    try:
        seconds = max(1, int(float(hours))) * 3600
    except (TypeError, ValueError):
        seconds = 12 * 3600
    token = secrets.token_urlsafe(32)
    now = time.time()
    _prune(now)
    _sessions[token] = now + seconds
    return token


def session_valid(token: str) -> bool:
    """True while ``token`` is a live session for the current password."""
    if not token:
        return False
    if _hash_cache is None or _hash_cache[0] != _password():
        _stored_hash()
    expires = _sessions.get(token)
    if expires is None:
        return False
    if expires <= time.time():
        _sessions.pop(token, None)
        return False
    return True


def drop_session(token: str) -> None:
    """Forget one session token."""
    if token:
        _sessions.pop(token, None)


def _prune(now: float) -> None:
    for token in [t for t, exp in _sessions.items() if exp <= now]:
        _sessions.pop(token, None)
    for ip in [i for i, until in _locked.items() if until <= now]:
        _locked.pop(ip, None)
        _failures.pop(ip, None)


def _session_hours() -> int:
    try:
        return max(1, int(config.get("dashboard.session_hours", 12)))
    except (TypeError, ValueError):
        return 12




def lockout_remaining(ip: str) -> int:
    """Seconds left on the lockout for ``ip``, or 0 when it may try again."""
    until = _locked.get(ip, 0.0)
    now = time.time()
    if until <= now:
        if until:
            _locked.pop(ip, None)
            _failures.pop(ip, None)
        return 0
    return math.ceil(until - now)


def attempts_left(ip: str) -> int:
    """Failed attempts still allowed for ``ip`` before a lockout."""
    if lockout_remaining(ip):
        return 0
    return max(0, MAX_FAILURES - _failures.get(ip, 0))


def register_failure(ip: str) -> int:
    """Record a failed login and return the remaining attempts."""
    now = time.time()
    if _locked.get(ip, 0.0) > now:
        return 0
    count = _failures.get(ip, 0) + 1
    if count >= MAX_FAILURES:
        _failures[ip] = 0
        _locked[ip] = now + LOCKOUT_SECS
        log.warning("webui: login locked for %s after %d failures", ip, MAX_FAILURES)
        return 0
    _failures[ip] = count
    return MAX_FAILURES - count


def clear_failures(ip: str) -> None:
    """Forget the failure count for ``ip`` after a good login."""
    _failures.pop(ip, None)
    _locked.pop(ip, None)




def _client_ip(request: web.Request) -> str:
    return request.remote or ""


def _parse_ip(value) -> object:
    try:
        return ipaddress.ip_address(str(value).split("%")[0])
    except ValueError:
        return None


def _is_loopback(ip: str) -> bool:
    address = _parse_ip(ip) if ip else None
    return bool(address is not None and address.is_loopback)


def request_is_local(request: web.Request) -> bool:
    """True when the client is the machine that runs the bot.

    The client is local when its address is loopback. The client is also
    local when its address equals the server socket address. A missing
    remote or an address that does not parse fails closed and returns False.
    """
    remote = _parse_ip(getattr(request, "remote", None) or "")
    if remote is None:
        return False
    if remote.is_loopback:
        return True
    transport = getattr(request, "transport", None)
    if transport is None:
        return False
    try:
        sockname = transport.get_extra_info("sockname") or ()
    except Exception:
        return False
    if not sockname:
        return False
    host = sockname[0] if isinstance(sockname, (list, tuple)) else sockname
    local = _parse_ip(host)
    return local is not None and remote == local


def _request_is_local(request: web.Request) -> bool:
    return request_is_local(request)


def _local_bypass() -> bool:
    return bool(config.get("dashboard.auth_local_bypass", True))


_NEXT_RE = re.compile(r"^/[!-~]*\Z")


def _safe_next(value: str) -> str:
    """Return a local path, or ``/`` for anything that could leave the site.

    Only printable ASCII after the first slash is accepted.  A tab or a
    newline would let the browser read ``//evil.example`` as a host.
    """
    if not value or not _NEXT_RE.fullmatch(value):
        return "/"
    if value.startswith("//") or value.startswith("/\\"):
        return "/"
    return value




@web.middleware
async def _middleware(request: web.Request, handler):
    if not _password():
        return await handler(request)

    path = request.path
    if (
        path in {"/login", "/favicon.ico", "/brand.png"}
        or path.startswith("/static/")
        or path == "/assets/lucide.min.js"
        or path.startswith("/assets/fonts/")
    ):
        return await handler(request)

    if _local_bypass() and request_is_local(request):
        return await handler(request)

    if session_valid(request.cookies.get(COOKIE_NAME, "")):
        return await handler(request)

    if path.startswith("/api/"):
        return web.json_response({"error": "auth"}, status=401)
    target = path
    if request.query_string:
        target = path + "?" + request.query_string
    return web.Response(status=302, headers={"Location": "/login?next=" + quote(target)})




def _login_body(next_path: str, error: str, note: str) -> str:
    error_html = (
        f'<p class="login-error">{html.escape(error)}</p>'
        if error
        else '<p class="login-error"></p>'
    )
    note_html = f'<p class="login-note">{html.escape(note)}</p>' if note else ""
    return (
        '<section class="card login-card">'
        '<div class="card-label">sign in</div>'
        '<form method="post" action="/login">'
        f'<input type="hidden" name="next" value="{html.escape(next_path, quote=True)}">'
        '<label class="config-label" for="login-password">Password</label>'
        '<input id="login-password" name="password" type="password" '
        'autocomplete="current-password" required autofocus>'
        '<button class="btn" type="submit">Sign in</button>'
        "</form>" + error_html + note_html + "</section>"
    )


def _login_response(
    next_path: str,
    error: str = "",
    note: str = "",
    status: int = 200,
) -> web.Response:
    document = shell.page_doc(
        "NoctOwo \u00b7 sign in",
        "",
        _login_body(next_path, error, note),
        extra_css=_LOGIN_CSS,
        show_logout=False,
    )
    return web.Response(
        text=document,
        status=status,
        content_type="text/html",
        charset="utf-8",
    )


def _redirect(location: str) -> web.Response:
    return web.Response(status=302, headers={"Location": location})


def _set_session_cookie(
    response: web.Response,
    request: web.Request,
    token: str,
    hours: int,
) -> None:
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=int(hours) * 3600,
        path="/",
        httponly=True,
        samesite="Strict",
        secure=request.secure,
    )


async def handle_login(request: web.Request) -> web.Response:
    """Render the password form."""
    next_path = _safe_next(request.query.get("next", "/"))
    return _login_response(next_path)


async def handle_login_post(request: web.Request) -> web.Response:
    """Check the password, open a session, and redirect."""
    ip = _client_ip(request)
    try:
        form = await request.post()
    except Exception:
        form = {}

    next_path = _safe_next(str(form.get("next") or "/"))

    remaining = lockout_remaining(ip)
    if remaining:
        return _login_response(
            next_path,
            f"too many attempts, locked for {remaining}s",
            status=429,
        )

    if not _password():
        return _redirect(next_path)

    password = str(form.get("password") or "")
    if not password or not verify_password(password, _stored_hash()):
        left = register_failure(ip)
        if left:
            return _login_response(
                next_path,
                f"wrong password, {left} attempt(s) left",
                status=401,
            )
        remaining = lockout_remaining(ip)
        return _login_response(
            next_path,
            f"too many attempts, locked for {remaining}s",
            status=429,
        )

    clear_failures(ip)
    hours = _session_hours()
    token = create_session(hours)
    response = _redirect(next_path)
    _set_session_cookie(response, request, token, hours)
    log.info("webui: login ok from %s", ip)
    return response


async def handle_logout(request: web.Request) -> web.Response:
    """Drop the session and send the client back to the login page."""
    drop_session(request.cookies.get(COOKIE_NAME, ""))
    response = _redirect("/login")
    response.del_cookie(COOKIE_NAME, path="/")
    return response


def install(app: web.Application, dashboard: object = None) -> None:
    """Add the middleware and the login routes to ``app``.

    ``dashboard`` is accepted for the module protocol.  The gate needs only
    the environment and the config, so it is not used here.
    """
    app.middlewares.append(_middleware)
    app.router.add_get("/login", handle_login)
    app.router.add_post("/login", handle_login_post)
    app.router.add_post("/logout", handle_logout)


def gate_enabled() -> bool:
    """True when a password is configured, so a login is required."""
    return bool(_password())


def request_authenticated(request: web.Request) -> bool:
    """True when this request already passed the login gate."""
    if not _password():
        return False
    if _local_bypass() and request_is_local(request):
        return True
    return session_valid(request.cookies.get(COOKIE_NAME, ""))
