"""top.gg vote for the OwO daily checklist.

The voter signs in to top.gg with the account Discord token.
It reads the vote status and casts the vote through the site GraphQL API.
It uses YesCaptcha when top.gg demands a captcha token.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import dataclasses
import datetime
import enum
import hashlib
import json
import logging
import re
import secrets
import time
from urllib.parse import parse_qs, urlparse

import requests

from core import config, shared_state

log = logging.getLogger(__name__)

OWO_DISCORD_ID = "408785106942164992"
OWO_INTERNAL_ID = "4283331369380249600"
VOTE_URL = f"https://top.gg/bot/{OWO_DISCORD_ID}/vote"
GRAPHQL_URL = "https://top.gg/api/graphql"
TOPGG_DISCORD_CLIENT_ID = "422087909634736160"
DISCORD_AUTHORIZE_PATH = "/api/oauth2/authorize"
TOPGG_CALLBACK_PATH = "/api/auth/callback/discord"
TOPGG_CALLBACK_URL = f"https://top.gg{TOPGG_CALLBACK_PATH}"
CHROME_MAJOR = "140"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    f"AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{CHROME_MAJOR}.0.0.0 Safari/537.36"
)

USER_QUERY = "query GetCurrentUser { user { __typename username id } }"
STATUS_QUERY = (
    "query gvs($i: String!) { entity(id: $i) { id voteStatus { "
    "timeUntilNextVote status id isSubscribed } } }"
)
VOTE_MUTATION = (
    "mutation VoteEntity($entityId: String!, $encodedData: String!, "
    "$query: String!) { voteEntity(entityId: $entityId, "
    "encodedData: $encodedData, query: $query) { isAcknowledged "
    "newVoteCount canRetry error captchaProvider } }"
)

_SESSION_COOKIE_NAMES = ("__Secure-authjs.session-token", "authjs.session-token")
_SESSION_CACHE: dict[str, tuple[dict[str, str], float]] = {}
SESSION_TTL_SECS = 1800.0
SESSION_CACHE_MAX = 32
VOTE_DEADLINE_SECS = 240.0
ATTEMPT_GATE_SECS = 600.0
_VOTE_LOCK = asyncio.Lock()
_LAST_ATTEMPT_AT = 0.0
_LAST_OUTCOME: VoteOutcome | None = None


class VoteOutcome(enum.StrEnum):
    """The typed result of one top.gg vote attempt."""

    VOTED = "voted"
    ALREADY_VOTED = "already_voted"
    CAPTCHA_REQUIRED = "captcha_required"
    LOGIN_FAILED = "login_failed"
    ERROR = "error"
    BUSY = "busy"
    DISABLED = "disabled"
    SKIPPED = "skipped"


@dataclasses.dataclass(frozen=True)
class VoteResult:
    """The outcome of one top.gg vote attempt."""

    outcome: VoteOutcome
    detail: str = ""
    username: str = ""
    next_vote_at: str = ""

    @property
    def ok(self) -> bool:
        """Return True when top.gg records the vote or a cooldown."""
        return self.outcome in (VoteOutcome.VOTED, VoteOutcome.ALREADY_VOTED)


def make_trace_id(user_agent: str, now: datetime.datetime | None = None) -> str:
    """Build the trace identifier the vote page sends in encodedData."""
    moment = now or datetime.datetime.now(datetime.UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=datetime.UTC)
    else:
        moment = moment.astimezone(datetime.UTC)
    hour_key = f"{moment.year}-{moment.month}-{moment.day}T{moment.hour}"
    digest = hashlib.sha256(f"{user_agent}|{hour_key}".encode()).digest()
    raw = bytearray(secrets.token_bytes(16))
    raw[0] = moment.minute
    raw[1] = moment.second
    raw[2] = digest[0]
    raw[3] = digest[1]
    raw[6] = (raw[6] & 15) | 64
    raw[8] = (raw[8] & 63) | 128
    hexed = "".join(f"{byte:02x}" for byte in raw)
    return (
        f"{hexed[0:8]}-{hexed[8:12]}-{hexed[12:16]}-"
        f"{hexed[16:20]}-{hexed[20:]}"
    )


def encode_vote_data(trace_id: str, captcha_token: str | None = None) -> str:
    """Encode the vote payload the site sends to the mutation."""
    payload: dict[str, str] = {"traceId": trace_id}
    if captcha_token:
        payload["captcha"] = captcha_token
    text = json.dumps(payload, separators=(",", ":"))
    return base64.b64encode(text.encode()).decode()


def _cache_key(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()[:16]


def _cache_get(key: str) -> dict[str, str]:
    entry = _SESSION_CACHE.get(key)
    if not entry:
        return {}
    cookies, expires = entry
    if time.monotonic() > expires:
        _SESSION_CACHE.pop(key, None)
        return {}
    return dict(cookies)


def _cache_put(key: str, cookies: dict[str, str]) -> None:
    _SESSION_CACHE[key] = (dict(cookies), time.monotonic() + SESSION_TTL_SECS)
    while len(_SESSION_CACHE) > SESSION_CACHE_MAX:
        oldest = next(iter(_SESSION_CACHE))
        _SESSION_CACHE.pop(oldest, None)


def _cookie_dict(session) -> dict[str, str]:
    try:
        return {str(k): str(v) for k, v in dict(session.cookies).items()}
    except Exception as exc:
        log.debug("top.gg cookie read failed. %s.", type(exc).__name__)
        return {}


def _bearer_from_cookies(cookies: dict[str, str]) -> str:
    for name in _SESSION_COOKIE_NAMES:
        value = cookies.get(name) or ""
        if value:
            return value
    return ""


def _is_retryable(resp) -> bool:
    status = getattr(resp, "status_code", 0) or 0
    return bool(status in (403, 429) or status >= 500)


def _is_cf_challenge(resp) -> bool:
    status = getattr(resp, "status_code", 0) or 0
    text = getattr(resp, "text", "") or ""
    return status == 403 and "Just a moment" in text[:2000]


async def _send(session, method: str, url: str, tries: int = 4, **kwargs):
    """Send one request and retry transport level blocks.

    A POST retries only on a Cloudflare challenge page. The challenge
    page proves the server never processed the request. Every other
    POST failure returns at once. Callers recheck state instead of
    sending the same POST twice.
    """
    resp = None
    for attempt in range(tries):
        func = session.get if method == "GET" else session.post
        try:
            resp = await func(url, **kwargs)
        except Exception as exc:
            if method == "GET" and attempt + 1 < tries:
                log.debug("top.gg %s request failed. %s", method, exc)
                await asyncio.sleep(1 + attempt * 2)
                continue
            log.debug("top.gg %s request failed. %s", method, exc)
            return None
        retry = _is_retryable(resp) if method == "GET" else _is_cf_challenge(resp)
        if not retry:
            return resp
        if attempt + 1 < tries:
            await asyncio.sleep(_retry_delay(resp, attempt))
    return resp


def _retry_delay(resp, attempt: int) -> float:
    """Return the backoff seconds. Respect a sane Retry-After value."""
    headers = getattr(resp, "headers", None) or {}
    try:
        retry_after = int(headers.get("Retry-After") or headers.get("retry-after") or 0)
    except (TypeError, ValueError):
        retry_after = 0
    if 0 < retry_after <= 60:
        return float(retry_after)
    return float(1 + attempt * 2)


def _validate_auth_url(url: str) -> bool:
    """Return True when Discord authorize URL matches the allowlist.

    The check runs before any code sends the account token. The URL
    must name discord.com, the top.gg client, and the top.gg callback.
    """
    try:
        parsed = urlparse(url or "")
        query = {key: values[0] for key, values in parse_qs(parsed.query).items()}
    except Exception:
        return False
    return bool(
        parsed.scheme == "https"
        and parsed.netloc == "discord.com"
        and parsed.path == DISCORD_AUTHORIZE_PATH
        and query.get("client_id") == TOPGG_DISCORD_CLIENT_ID
        and query.get("redirect_uri") == TOPGG_CALLBACK_URL
        and query.get("response_type") == "code"
    )


def _validate_callback_url(url: str) -> bool:
    """Return True when the callback URL names the top.gg callback."""
    try:
        parsed = urlparse(url or "")
    except Exception:
        return False
    return bool(
        parsed.scheme == "https"
        and parsed.netloc == "top.gg"
        and parsed.path == TOPGG_CALLBACK_PATH
    )


def _json_of(resp) -> dict:
    try:
        data = resp.json()
    except Exception as exc:
        log.debug("top.gg response parse failed. %s.", type(exc).__name__)
        return {}
    return data if isinstance(data, dict) else {}


def _gql_headers(bearer: str, operation: str, user_agent: str = "") -> dict[str, str]:
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Accept-Language": "en-US,en;q=0.9",
        "Origin": "https://top.gg",
        "Referer": VOTE_URL,
        "Authorization": f"Bearer {bearer}",
        "apollo-require-preflight": "true",
        "x-apollo-operation-name": operation,
        "sec-fetch-dest": "empty",
        "sec-fetch-mode": "cors",
        "sec-fetch-site": "same-origin",
    }
    if user_agent:
        headers["User-Agent"] = user_agent
    return headers


async def _gql(session, bearer: str, query: str, variables: dict, operation: str, user_agent: str = "") -> dict:
    """Run one GraphQL operation and return the decoded body."""
    body = {"query": query, "variables": variables, "operationName": operation}
    resp = await _send(
        session,
        "POST",
        GRAPHQL_URL,
        json=body,
        headers=_gql_headers(bearer, operation, user_agent),
        timeout=30,
    )
    if resp is None or getattr(resp, "status_code", 0) != 200:
        log.warning("top.gg GraphQL %s failed. The site returned no usable reply.", operation)
        return {}
    body = _json_of(resp)
    errors = body.get("errors") or []
    if errors and isinstance(errors[0], dict):
        message = str(errors[0].get("message") or "")[:200]
        log.warning("top.gg GraphQL %s returned an error. %s", operation, message)
    return body


def _authorize_sync(auth_url: str, token: str) -> str:
    """Ask Discord to authorize top.gg. Return the callback URL."""
    try:
        resp = requests.post(
            auth_url,
            json={"authorize": True, "suppress_cooldown": False},
            headers={
                "Authorization": token,
                "Content-Type": "application/json",
                "Origin": "https://discord.com",
                "Referer": auth_url,
                "User-Agent": USER_AGENT,
            },
            timeout=30,
        )
    except Exception as exc:
        log.debug("top.gg Discord authorize failed. %s.", type(exc).__name__)
        return ""
    try:
        data = resp.json()
    except Exception:
        return ""
    return str(data.get("location") or "") if isinstance(data, dict) else ""


async def _login(session, token: str, discord_authorize=None) -> str:
    """Sign in to top.gg with a Discord token. Return the session bearer."""
    resp = await _send(session, "GET", "https://top.gg/api/auth/csrf", timeout=30)
    csrf = _json_of(resp).get("csrfToken") or ""
    if not csrf:
        log.warning("top.gg login failed. The site returned no csrf token.")
        return ""
    resp = await _send(
        session,
        "POST",
        "https://top.gg/api/auth/signin/discord",
        data={"csrfToken": csrf, "callbackUrl": VOTE_URL},
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "X-Auth-Return-Redirect": "1",
            "Referer": "https://top.gg/auth/login",
        },
        timeout=30,
    )
    auth_url = _json_of(resp).get("url") or ""
    if not auth_url:
        log.warning("top.gg login failed. The site returned no Discord authorize URL.")
        return ""
    if not _validate_auth_url(auth_url):
        log.warning("top.gg login failed. The authorize URL fails the allowlist check.")
        return ""
    if discord_authorize is None:
        loop = asyncio.get_running_loop()
        location = await loop.run_in_executor(
            None, _authorize_sync, auth_url, token
        )
    else:
        location = await discord_authorize(auth_url, token)
    if not location:
        log.warning("top.gg login failed. Discord returned no callback URL.")
        return ""
    if not _validate_callback_url(location):
        log.warning("top.gg login failed. The callback URL fails the allowlist check.")
        return ""
    resp = await _send(
        session,
        "GET",
        location,
        headers={"Referer": "https://discord.com/"},
        timeout=30,
    )
    if resp is None or getattr(resp, "status_code", 0) != 200:
        log.warning("top.gg login failed. The callback returned no usable reply.")
        return ""
    bearer = _bearer_from_cookies(_cookie_dict(session))
    if not bearer:
        log.warning("top.gg login failed. The site set no session cookie.")
    return bearer


async def _current_user(session, bearer: str) -> dict | None:
    """Return the signed in top.gg user record, or None."""
    body = await _gql(session, bearer, USER_QUERY, {}, "GetCurrentUser")
    user = ((body.get("data") or {}).get("user")) or None
    if isinstance(user, dict) and user.get("__typename") == "SelfUser":
        return user
    return None


async def _vote_status(session, bearer: str) -> dict | None:
    """Return the entity vote status record, or None."""
    body = await _gql(session, bearer, STATUS_QUERY, {"i": OWO_INTERNAL_ID}, "gvs")
    entity = ((body.get("data") or {}).get("entity")) or {}
    status = entity.get("voteStatus") if isinstance(entity, dict) else None
    return status if isinstance(status, dict) else None


def _sitekey_near_keyword(text: str, provider: str, keyword: str, pattern: str) -> str:
    """Return one pattern match for one keyword. Return empty when no match fits."""
    matches = [(m.start(), m.group(0)) for m in re.finditer(pattern, text)]
    if not matches:
        return ""
    provider_names = {"turnstile": ("turnstile", "cloudflare"), "hcaptcha": ("hcaptcha",)}
    provider_matches = provider in provider_names.get(keyword, ())
    lowered = text.lower()
    positions = [m.start() for m in re.finditer(re.escape(keyword), lowered)]
    for start, value in matches:
        if any(abs(start - position) <= 1000 for position in positions):
            return value
    if provider_matches:
        return matches[0][1]
    return ""


async def _fetch_captcha_sitekey(session, provider: str) -> str:
    """Read the captcha sitekey from the vote page. Return empty on failure."""
    try:
        resp = await session.get(VOTE_URL, timeout=30)
        text = getattr(resp, "text", "") or ""
    except Exception as exc:
        log.debug("top.gg captcha sitekey fetch failed. %s.", type(exc).__name__)
        return ""
    if not isinstance(text, str):
        text = str(text)
    if not text:
        return ""
    key = ""
    match = re.search(r'data-sitekey="([^"]+)"', text)
    if match:
        key = match.group(1).strip()
    if not key:
        match = re.search(r'(?i)"?sitekey"?\s*[:=]\s*"([^"]+)"', text)
        if match:
            key = match.group(1).strip()
    if not key:
        match = re.search(r"(?i)'?sitekey'?\s*[:=]\s*'([^']+)'", text)
        if match:
            key = match.group(1).strip()
    if not key:
        key = _sitekey_near_keyword(
            text, provider, "turnstile", r"\b[01]x[0-9A-Za-z_-]{8,}\b"
        )
    if not key:
        key = _sitekey_near_keyword(
            text,
            provider,
            "hcaptcha",
            r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
        )
    if key:
        await shared_state.update(topgg_captcha_sitekey=key)
    return key


def _yescaptcha_client():
    """Return one YesCaptcha client when a key exists, or None."""
    try:
        key = str(config.token("YESCAPTCHA_API_KEY") or "").strip()
    except Exception as exc:
        log.debug("YesCaptcha key read failed. %s.", type(exc).__name__)
        return None
    if not key:
        return None
    try:
        from cogs.captcha import YesCaptchaClient
    except Exception as exc:
        log.debug("YesCaptcha client import failed. %s.", type(exc).__name__)
        return None
    return YesCaptchaClient(key)


def _make_session():
    """Create one impersonated HTTP session with browser headers."""
    from curl_cffi.requests import AsyncSession

    session = AsyncSession(impersonate="chrome")
    with contextlib.suppress(Exception):
        session.headers.update(
            {
                "User-Agent": USER_AGENT,
                "Accept-Language": "en-US,en;q=0.9",
                "sec-ch-ua": (
                    f'"Chromium";v="{CHROME_MAJOR}", '
                    f'"Google Chrome";v="{CHROME_MAJOR}", '
                    '"Not-A.Brand";v="99"'
                ),
                "sec-ch-ua-mobile": "?0",
                "sec-ch-ua-platform": '"Windows"',
            }
        )
    return session


async def vote(
    token: str,
    *,
    captcha_solver=None,
    session=None,
    discord_authorize=None,
) -> VoteResult:
    """Vote for OwO on top.gg with one account token.

    The function closes a session it creates. A caller that passes a
    session owns that session and closes it.
    """
    token = (token or "").strip()
    if not token:
        return VoteResult(VoteOutcome.ERROR, detail="no Discord token is configured")
    owns_session = session is None
    if session is None:
        try:
            session = _make_session()
        except ImportError:
            log.error(
                "curl_cffi is not installed. Top.gg voting needs curl_cffi. "
                "Termux has no curl_cffi wheel, so voting stays off there."
            )
            return VoteResult(
                VoteOutcome.ERROR,
                detail="curl_cffi is not installed (no Termux wheel)",
            )
    try:
        return await _vote_with_session(
            session,
            token,
            captcha_solver=captcha_solver,
            discord_authorize=discord_authorize,
        )
    except Exception as exc:
        log.error("top.gg vote failed. %s.", type(exc).__name__)
        return VoteResult(VoteOutcome.ERROR, detail="top.gg vote failed")
    finally:
        if owns_session:
            with contextlib.suppress(Exception):
                await session.close()


async def _vote_with_session(
    session,
    token: str,
    *,
    captcha_solver=None,
    discord_authorize=None,
) -> VoteResult:
    """Run the login, status and mutation steps on one HTTP session."""
    cache_key = _cache_key(token)
    cached = _cache_get(cache_key)
    if cached:
        with contextlib.suppress(Exception):
            session.cookies.update(cached)
    bearer = _bearer_from_cookies(_cookie_dict(session)) or _bearer_from_cookies(cached)
    user = await _current_user(session, bearer) if bearer else None
    if user is None:
        bearer = await _login(session, token, discord_authorize)
        if not bearer:
            _SESSION_CACHE.pop(cache_key, None)
            return VoteResult(VoteOutcome.LOGIN_FAILED, detail="top.gg sign in failed")
        _cache_put(cache_key, _cookie_dict(session))
        user = await _current_user(session, bearer)
        if user is None:
            _SESSION_CACHE.pop(cache_key, None)
            return VoteResult(VoteOutcome.LOGIN_FAILED, detail="top.gg rejected the session")
    username = str(user.get("username") or "")
    status = await _vote_status(session, bearer)
    if status and status.get("status") == "ON_COOLDOWN":
        return VoteResult(
            VoteOutcome.ALREADY_VOTED,
            detail="top.gg vote is on cooldown",
            username=username,
            next_vote_at=str(status.get("timeUntilNextVote") or ""),
        )
    data = await _cast_vote(session, bearer, captcha_token=None)
    if data is None:
        status = await _vote_status(session, bearer)
        if status and status.get("status") == "ON_COOLDOWN":
            return VoteResult(
                VoteOutcome.ALREADY_VOTED,
                detail="top.gg recorded the vote before the reply arrived",
                username=username,
                next_vote_at=str(status.get("timeUntilNextVote") or ""),
            )
        if await _current_user(session, bearer) is None:
            _SESSION_CACHE.pop(cache_key, None)
            return VoteResult(
                VoteOutcome.LOGIN_FAILED,
                detail="top.gg rejected the session",
                username=username,
            )
        log.warning("top.gg vote request failed. The next checklist will retry.")
        return VoteResult(
            VoteOutcome.ERROR,
            detail="top.gg vote request failed",
            username=username,
        )
    if data.get("isAcknowledged"):
        log.info("top.gg vote recorded for %s.", username or "the account")
        return VoteResult(VoteOutcome.VOTED, username=username)
    error = str(data.get("error") or "")
    if error == "USER_ALREADY_VOTED":
        return VoteResult(
            VoteOutcome.ALREADY_VOTED,
            detail="top.gg already records a vote for this account",
            username=username,
        )
    if error == "REQUIRE_CAPTCHA":
        return await _vote_after_captcha(
            session,
            bearer,
            username=username,
            captcha_provider=str(data.get("captchaProvider") or ""),
            captcha_solver=captcha_solver,
        )
    detail = error if re.fullmatch(r"[A-Z_]{3,40}", error) else "top.gg returned no vote result"
    log.warning("top.gg vote failed. The site returned %s.", detail)
    return VoteResult(VoteOutcome.ERROR, detail=detail, username=username)


async def _cast_vote(session, bearer: str, captcha_token: str | None, user_agent: str = "") -> dict | None:
    """Cast one vote through the mutation. Return the vote record or None."""
    encoded = encode_vote_data(make_trace_id(user_agent or USER_AGENT), captcha_token)
    body = await _gql(
        session,
        bearer,
        VOTE_MUTATION,
        {"encodedData": encoded, "entityId": OWO_INTERNAL_ID, "query": ""},
        "VoteEntity",
        user_agent,
    )
    record = ((body.get("data") or {}).get("voteEntity")) or None
    return record if isinstance(record, dict) else None


async def _vote_after_captcha(
    session,
    bearer: str,
    *,
    username: str,
    captcha_provider: str = "",
    captcha_solver=None,
) -> VoteResult:
    """Finish a captcha gated vote with a YesCaptcha token."""
    provider = captcha_provider.lower() if re.fullmatch(r"[A-Za-z_]{1,20}", captcha_provider or "") else ""
    provider_text = f" ({provider})" if provider else ""
    current = shared_state.get_state_sync()
    pending_fields: dict = {
        "topgg_captcha_pending": True,
        "topgg_captcha_provider": provider,
    }
    if not getattr(current, "topgg_captcha_pending", False):
        pending_fields["topgg_captcha_detected_at"] = time.time()
    await shared_state.update(**pending_fields)
    sitekey = await _fetch_captcha_sitekey(session, provider)
    token = None
    user_agent = ""
    if captcha_solver is not None:
        try:
            token = await captcha_solver(provider, sitekey, VOTE_URL)
        except Exception as exc:
            log.warning("top.gg captcha solve failed. %s.", type(exc).__name__)
            token = None
    else:
        client = _yescaptcha_client()
        if client is not None:
            try:
                retries = int(config.get("captcha.hcaptcha_retries", 3))
            except (TypeError, ValueError):
                retries = 3
            try:
                min_balance = int(config.get("captcha.hcaptcha_min_balance", 30))
                if min_balance < 0:
                    min_balance = 30
            except (TypeError, ValueError):
                min_balance = 30
            try:
                token = await client.solve_captcha_token(
                    provider,
                    sitekey,
                    VOTE_URL,
                    retries=retries,
                    min_balance=min_balance,
                )
                user_agent = str(getattr(client, "last_user_agent", "") or "")
            except Exception as exc:
                log.warning(
                    "top.gg captcha solve failed. %s.", type(exc).__name__
                )
                token = None
    if not token:
        return VoteResult(
            VoteOutcome.CAPTCHA_REQUIRED,
            detail=(
                f"top.gg requires a captcha{provider_text} "
                "and YesCaptcha gave no token"
            ),
            username=username,
        )
    token = str(token)
    data2 = await _cast_vote(session, bearer, captcha_token=token, user_agent=user_agent)
    if data2 and data2.get("isAcknowledged"):
        await shared_state.update(
            topgg_captcha_pending=False,
            topgg_captcha_provider="",
            topgg_captcha_detected_at=None,
            topgg_captcha_sitekey="",
        )
        log.info("top.gg vote recorded for %s.", username or "the account")
        return VoteResult(VoteOutcome.VOTED, username=username)
    status = await _vote_status(session, bearer)
    if status and status.get("status") == "ON_COOLDOWN":
        await shared_state.update(
            topgg_captcha_pending=False,
            topgg_captcha_provider="",
            topgg_captcha_detected_at=None,
            topgg_captcha_sitekey="",
        )
        log.info("top.gg vote recorded for %s.", username or "the account")
        return VoteResult(
            VoteOutcome.VOTED,
            username=username,
            next_vote_at=str(status.get("timeUntilNextVote") or ""),
        )
    return VoteResult(
        VoteOutcome.CAPTCHA_REQUIRED,
        detail="top.gg still records no vote after the captcha token",
        username=username,
    )


async def run_vote_once(token: str, source: str = "checklist") -> VoteResult:
    """Run one guarded vote attempt. This is the sole service entry point.

    Concurrent callers get a busy result. The service reads settings
    once, enforces an overall deadline, applies the attempt gate for
    checklist calls, and writes shared state and one timeline event.
    """
    if _VOTE_LOCK.locked():
        return VoteResult(
            VoteOutcome.BUSY,
            detail="a top.gg vote attempt is running",
        )
    async with _VOTE_LOCK:
        return await _run_vote_once_locked(token, source)


async def _run_vote_once_locked(token: str, source: str) -> VoteResult:
    global _LAST_ATTEMPT_AT, _LAST_OUTCOME
    if not bool(config.get("checklist.vote_enabled", True)):
        return VoteResult(
            VoteOutcome.DISABLED,
            detail="top.gg voting is off in settings",
        )
    now = time.monotonic()
    if (
        source == "checklist"
        and _LAST_OUTCOME
        in (VoteOutcome.CAPTCHA_REQUIRED, VoteOutcome.ERROR, VoteOutcome.LOGIN_FAILED)
        and now - _LAST_ATTEMPT_AT < ATTEMPT_GATE_SECS
    ):
        return VoteResult(
            VoteOutcome.SKIPPED,
            detail="top.gg vote attempted recently",
        )
    _LAST_ATTEMPT_AT = now
    try:
        result = await asyncio.wait_for(
            vote(token),
            timeout=VOTE_DEADLINE_SECS,
        )
    except TimeoutError:
        log.warning("top.gg vote attempt timed out.")
        result = VoteResult(VoteOutcome.ERROR, detail="top.gg vote timed out")
    except Exception as exc:
        log.error("top.gg vote attempt failed. %s.", type(exc).__name__)
        result = VoteResult(VoteOutcome.ERROR, detail="top.gg vote failed")
    _LAST_OUTCOME = result.outcome
    await _record_result(result, source)
    return result


async def _record_result(result: VoteResult, source: str) -> None:
    """Write shared state and one timeline event for a finished attempt."""
    current = shared_state.get_state_sync()
    next_vote_at = result.next_vote_at or str(getattr(current, "topgg_next_vote_at", "") or "")
    fields: dict = {
        "topgg_vote_status": result.outcome.value,
        "topgg_vote_at": time.time(),
        "topgg_next_vote_at": next_vote_at,
    }
    if result.outcome in (
        VoteOutcome.VOTED,
        VoteOutcome.ALREADY_VOTED,
        VoteOutcome.ERROR,
        VoteOutcome.LOGIN_FAILED,
        VoteOutcome.DISABLED,
    ):
        fields.update(
            topgg_captcha_pending=False,
            topgg_captcha_provider="",
            topgg_captcha_detected_at=None,
            topgg_captcha_sitekey="",
        )
    await shared_state.update(**fields)
    texts = {
        VoteOutcome.VOTED: "top.gg vote recorded.",
        VoteOutcome.ALREADY_VOTED: "top.gg vote already recorded.",
        VoteOutcome.CAPTCHA_REQUIRED: f"top.gg vote needs a captcha. {result.detail}",
        VoteOutcome.LOGIN_FAILED: f"top.gg vote failed. {result.detail}",
        VoteOutcome.ERROR: f"top.gg vote failed. {result.detail}",
    }
    priorities = {
        VoteOutcome.VOTED: shared_state.EventPriority.OK,
        VoteOutcome.ALREADY_VOTED: shared_state.EventPriority.INFO,
        VoteOutcome.CAPTCHA_REQUIRED: shared_state.EventPriority.WARN,
        VoteOutcome.LOGIN_FAILED: shared_state.EventPriority.ERROR,
        VoteOutcome.ERROR: shared_state.EventPriority.ERROR,
    }
    await shared_state.add_event(
        shared_state.EventKind.QUEST,
        texts.get(result.outcome, f"top.gg vote finished. {result.detail}"),
        priorities.get(result.outcome, shared_state.EventPriority.INFO),
        {
            "topgg_vote": result.outcome.value,
            "username": result.username,
            "source": source,
        },
    )
