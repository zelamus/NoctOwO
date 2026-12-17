"""Tests for the request-based top.gg voter."""

import base64
import datetime
import hashlib
import json
import re
import time

import pytest

from cogs import topggvote
from core import config, shared_state

AUTH_URL = (
    "https://discord.com/api/oauth2/authorize?client_id=422087909634736160"
    "&scope=identify+email&response_type=code"
    "&redirect_uri=https%3A%2F%2Ftop.gg%2Fapi%2Fauth%2Fcallback%2Fdiscord"
)
CALLBACK_URL = "https://top.gg/api/auth/callback/discord?code=abc123"


class FakeResponse:
    """Minimal HTTP response for the voter fakes."""

    def __init__(self, status_code=200, payload=None, text="", raise_json=False):
        self.status_code = status_code
        self._payload = payload or {}
        self.text = text or json.dumps(self._payload)
        self.headers = {}
        self._raise_json = raise_json

    def json(self):
        if self._raise_json:
            raise ValueError("not json")
        return self._payload


class FakeSession:
    """Scripted top.gg and Discord session for the voter flow."""

    def __init__(self, *, statuses=None, vote_record=None, vote_records=None,
                 set_cookie=True,
                 username="Lewazus", mutation_http_status=None,
                 bad_csrf_json=False, auth_url_override=None):
        self.cookies = {}
        self.headers = {}
        self.calls = []
        self.statuses = list(statuses or [
            {"timeUntilNextVote": None, "status": "READY",
             "id": "1", "isSubscribed": False},
        ])
        self.vote_record = vote_record or {
            "isAcknowledged": True,
            "newVoteCount": 511053,
            "canRetry": False,
            "error": "NONE",
            "captchaProvider": None,
        }
        self.vote_records = list(vote_records or [])
        self.set_cookie = set_cookie
        self.username = username
        self.mutation_http_status = mutation_http_status
        self.bad_csrf_json = bad_csrf_json
        self.auth_url_override = auth_url_override

    async def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        if url.endswith("/api/auth/csrf"):
            return FakeResponse(
                payload={"csrfToken": "csrf-token"},
                text="not json" if self.bad_csrf_json else "",
                raise_json=self.bad_csrf_json,
            )
        if url == CALLBACK_URL:
            if self.set_cookie:
                self.cookies["__Secure-authjs.session-token"] = "bearer-123"
            return FakeResponse(payload={}, text="<html>vote page</html>")
        if url == topggvote.VOTE_URL:
            return FakeResponse(payload={}, text="")
        raise AssertionError(f"unexpected GET {url}")

    async def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        if url.endswith("/api/auth/signin/discord"):
            assert kwargs["data"]["csrfToken"] == "csrf-token"
            return FakeResponse(payload={"url": self.auth_url_override or AUTH_URL})
        if url == AUTH_URL:
            assert kwargs["headers"]["Authorization"]
            return FakeResponse(payload={"location": CALLBACK_URL})
        if url == topggvote.GRAPHQL_URL:
            return self._graphql(kwargs["json"])
        raise AssertionError(f"unexpected POST {url}")

    def _graphql(self, body):
        operation = body.get("operationName") or ""
        headers = self.calls[-1][2].get("headers") or {}
        assert headers.get("x-apollo-operation-name") == operation
        assert headers.get("Authorization") == "Bearer bearer-123"
        if operation == "VoteEntity":
            assert "voteEntity" in body["query"]
            assert body["variables"]["entityId"] == topggvote.OWO_INTERNAL_ID
        if operation == "GetCurrentUser":
            return FakeResponse(payload={"data": {"user": {
                "__typename": "SelfUser",
                "username": self.username,
                "id": "830006400614916096",
            }}})
        if operation == "gvs":
            status = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
            return FakeResponse(payload={"data": {"entity": {
                "id": topggvote.OWO_INTERNAL_ID,
                "voteStatus": status,
            }}})
        if operation == "VoteEntity":
            if self.mutation_http_status:
                return FakeResponse(
                    status_code=self.mutation_http_status,
                    text="server error",
                )
            record = self.vote_record
            if self.vote_records:
                record = (
                    self.vote_records.pop(0)
                    if len(self.vote_records) > 1
                    else self.vote_records[0]
                )
            return FakeResponse(payload={"data": {"voteEntity": record}})
        raise AssertionError(f"unexpected operation {operation}")

    def graphql_bodies(self, operation):
        return [
            kwargs["json"]
            for _method, url, kwargs in self.calls
            if url == topggvote.GRAPHQL_URL
            and kwargs["json"].get("operationName") == operation
        ]


@pytest.fixture(autouse=True)
def clear_vote_cache(monkeypatch):
    topggvote._SESSION_CACHE.clear()
    monkeypatch.setattr(topggvote, "_LAST_ATTEMPT_AT", 0.0)
    monkeypatch.setattr(topggvote, "_LAST_OUTCOME", None)
    yield
    topggvote._SESSION_CACHE.clear()


@pytest.fixture(autouse=True)
def fake_discord_authorize(monkeypatch):
    if not hasattr(topggvote, "_orig_authorize_sync"):
        topggvote._orig_authorize_sync = topggvote._authorize_sync

    def authorize(auth_url, token):
        assert token
        assert auth_url.startswith(
            "https://discord.com/api/oauth2/authorize?"
        )
        return CALLBACK_URL

    monkeypatch.setattr(topggvote, "_authorize_sync", authorize)


def test_trace_id_matches_the_vote_page_shape():
    moment = datetime.datetime(2026, 12, 14, 5, 37, 48, tzinfo=datetime.UTC)
    trace_id = topggvote.make_trace_id("TestAgent/1.0", now=moment)
    assert re.fullmatch(
        r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
        trace_id,
    )
    raw = bytes.fromhex(trace_id.replace("-", ""))
    assert raw[0] == 37
    assert raw[1] == 48
    digest = hashlib.sha256(b"TestAgent/1.0|2026-12-14T5").digest()
    assert raw[2] == digest[0]
    assert raw[3] == digest[1]
    assert raw[6] >> 4 == 4
    assert raw[8] >> 6 == 2


def test_encode_vote_data_round_trips():
    plain = json.loads(base64.b64decode(
        topggvote.encode_vote_data("trace-1")
    ).decode())
    assert plain == {"traceId": "trace-1"}

    with_captcha = json.loads(base64.b64decode(
        topggvote.encode_vote_data("trace-1", "captcha-token")
    ).decode())
    assert with_captcha == {"traceId": "trace-1", "captcha": "captcha-token"}


def test_vote_config_defaults():
    assert config.get("checklist.vote_enabled") is True
    assert config.get("checklist.vote_browser_fallback") is None
    assert config.get("checklist.vote_browser_headless") is None


@pytest.mark.asyncio
async def test_vote_succeeds_without_a_captcha():
    session = FakeSession()
    result = await topggvote.vote("token-1", session=session)

    assert result.outcome == "voted"
    assert result.ok
    assert result.username == "Lewazus"

    bodies = session.graphql_bodies("VoteEntity")
    assert len(bodies) == 1
    variables = bodies[0]["variables"]
    assert variables["entityId"] == topggvote.OWO_INTERNAL_ID
    assert variables["query"] == ""
    encoded = json.loads(base64.b64decode(variables["encodedData"]).decode())
    assert re.fullmatch(
        r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
        encoded["traceId"],
    )
    assert "captcha" not in encoded


@pytest.mark.asyncio
async def test_vote_skips_the_mutation_on_cooldown():
    session = FakeSession(statuses=[
        {"timeUntilNextVote": "2026-12-15T00:36:14.430Z",
         "status": "ON_COOLDOWN", "id": "9", "isSubscribed": False},
    ])
    result = await topggvote.vote("token-2", session=session)

    assert result.outcome == "already_voted"
    assert result.ok
    assert result.next_vote_at == "2026-12-15T00:36:14.430Z"
    assert session.graphql_bodies("VoteEntity") == []


@pytest.mark.asyncio
async def test_vote_mutation_already_voted_error():
    session = FakeSession(vote_record={
        "isAcknowledged": False,
        "newVoteCount": 0,
        "canRetry": False,
        "error": "USER_ALREADY_VOTED",
        "captchaProvider": None,
    })
    result = await topggvote.vote("token-3", session=session)

    assert result.outcome == "already_voted"


@pytest.mark.asyncio
async def test_vote_solves_captcha_with_injected_solver():
    seen = []

    async def fake_solver(provider, sitekey, url):
        seen.append((provider, sitekey, url))
        return "tok-123"

    await shared_state.update(
        topgg_captcha_pending=False,
        topgg_captcha_provider="",
        topgg_captcha_detected_at=None,
        topgg_captcha_sitekey="",
    )
    session = FakeSession(vote_records=[
        {
            "isAcknowledged": False,
            "newVoteCount": 0,
            "canRetry": True,
            "error": "REQUIRE_CAPTCHA",
            "captchaProvider": "hcaptcha",
        },
        {
            "isAcknowledged": True,
            "newVoteCount": 511054,
            "canRetry": False,
            "error": "NONE",
            "captchaProvider": None,
        },
    ])
    try:
        result = await topggvote.vote(
            "token-4", session=session, captcha_solver=fake_solver
        )

        assert result.outcome == topggvote.VoteOutcome.VOTED
        assert seen[0][0] == "hcaptcha"
        assert shared_state.get_state_sync().topgg_captcha_pending is False
        bodies = session.graphql_bodies("VoteEntity")
        assert len(bodies) == 2
        encoded = json.loads(base64.b64decode(
            bodies[1]["variables"]["encodedData"]
        ).decode())
        assert encoded["captcha"] == "tok-123"
    finally:
        await shared_state.update(
            topgg_captcha_pending=False,
            topgg_captcha_provider="",
            topgg_captcha_detected_at=None,
            topgg_captcha_sitekey="",
        )


@pytest.mark.asyncio
async def test_vote_reports_captcha_required_when_solver_gives_no_token():
    async def fake_solver(provider, sitekey, url):
        return None

    await shared_state.update(
        topgg_captcha_pending=False,
        topgg_captcha_provider="",
        topgg_captcha_detected_at=None,
        topgg_captcha_sitekey="",
    )
    session = FakeSession(vote_records=[
        {
            "isAcknowledged": False,
            "newVoteCount": 0,
            "canRetry": True,
            "error": "REQUIRE_CAPTCHA",
            "captchaProvider": "hcaptcha",
        },
    ])
    try:
        result = await topggvote.vote(
            "token-5", session=session, captcha_solver=fake_solver
        )

        assert result.outcome == topggvote.VoteOutcome.CAPTCHA_REQUIRED
        assert "captcha" in result.detail
        state = shared_state.get_state_sync()
        assert state.topgg_captcha_pending is True
        assert state.topgg_captcha_provider == "hcaptcha"
    finally:
        await shared_state.update(
            topgg_captcha_pending=False,
            topgg_captcha_provider="",
            topgg_captcha_detected_at=None,
            topgg_captcha_sitekey="",
        )


@pytest.mark.asyncio
async def test_vote_fails_when_login_sets_no_cookie():
    session = FakeSession(set_cookie=False)
    result = await topggvote.vote("token-7", session=session)

    assert result.outcome == "login_failed"
    assert not result.ok


@pytest.mark.asyncio
async def test_vote_rejects_an_empty_token_without_http():
    session = FakeSession()
    result = await topggvote.vote("", session=session)

    assert result.outcome == "error"
    assert session.calls == []


def test_validate_auth_url_allowlist():
    assert topggvote._validate_auth_url(AUTH_URL)
    assert not topggvote._validate_auth_url(
        "https://evil.example/api/oauth2/authorize?"
        "client_id=422087909634736160&response_type=code&"
        "redirect_uri=https%3A%2F%2Ftop.gg%2Fapi%2Fauth%2Fcallback%2Fdiscord"
    )
    assert not topggvote._validate_auth_url(
        AUTH_URL.replace("422087909634736160", "123456789")
    )
    assert not topggvote._validate_auth_url(AUTH_URL.replace("https://", "http://"))
    assert not topggvote._validate_auth_url("")


def test_validate_callback_url_allowlist():
    assert topggvote._validate_callback_url(CALLBACK_URL)
    assert not topggvote._validate_callback_url(
        "https://evil.example/api/auth/callback/discord?code=x"
    )
    assert not topggvote._validate_callback_url(
        "https://top.gg/bot/408785106942164992/vote"
    )


@pytest.mark.asyncio
async def test_post_retries_only_on_a_cloudflare_challenge(monkeypatch):
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(topggvote.asyncio, "sleep", fake_sleep)

    class CfSession:
        def __init__(self):
            self.calls = 0

        async def post(self, url, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return FakeResponse(
                    status_code=403, text="<title>Just a moment...</title>"
                )
            return FakeResponse(status_code=200, payload={"ok": True})

    session = CfSession()
    resp = await topggvote._send(session, "POST", "https://top.gg/x")
    assert resp.status_code == 200
    assert session.calls == 2


@pytest.mark.asyncio
async def test_post_failure_is_not_retried(monkeypatch):
    async def fake_sleep(seconds):
        raise AssertionError("a failed POST must not sleep and retry")

    monkeypatch.setattr(topggvote.asyncio, "sleep", fake_sleep)

    class FailSession:
        def __init__(self):
            self.calls = 0

        async def post(self, url, **kwargs):
            self.calls += 1
            return FakeResponse(status_code=500, text="server error")

    session = FailSession()
    resp = await topggvote._send(session, "POST", "https://top.gg/x")
    assert resp.status_code == 500
    assert session.calls == 1


@pytest.mark.asyncio
async def test_get_transport_error_retries(monkeypatch):
    async def fake_sleep(seconds):
        return None

    monkeypatch.setattr(topggvote.asyncio, "sleep", fake_sleep)

    class FlakySession:
        def __init__(self):
            self.calls = 0

        async def get(self, url, **kwargs):
            self.calls += 1
            if self.calls == 1:
                raise TimeoutError("resolving timed out")
            return FakeResponse(status_code=200, payload={"ok": True})

    session = FlakySession()
    resp = await topggvote._send(session, "GET", "https://top.gg/x")
    assert resp.status_code == 200
    assert session.calls == 2


@pytest.mark.asyncio
async def test_post_transport_error_returns_none_without_retry():
    class DeadSession:
        def __init__(self):
            self.calls = 0

        async def post(self, url, **kwargs):
            self.calls += 1
            raise TimeoutError("resolving timed out")

    session = DeadSession()
    resp = await topggvote._send(session, "POST", "https://top.gg/x")
    assert resp is None
    assert session.calls == 1


@pytest.mark.asyncio
async def test_failed_mutation_rechecks_status_instead_of_resending():
    session = FakeSession(
        statuses=[
            {"timeUntilNextVote": None, "status": "READY",
             "id": "1", "isSubscribed": False},
            {"timeUntilNextVote": "2026-12-15T01:00:00.000Z",
             "status": "ON_COOLDOWN", "id": "2", "isSubscribed": False},
        ],
        mutation_http_status=500,
    )
    result = await topggvote.vote("token-8", session=session)

    assert result.outcome == "already_voted"
    assert result.next_vote_at == "2026-12-15T01:00:00.000Z"
    assert len(session.graphql_bodies("VoteEntity")) == 1


@pytest.mark.asyncio
async def test_schedule_topgg_vote_runs_one_task(monkeypatch):
    import asyncio as asyncio_module

    import main

    gate = asyncio_module.Event()
    calls = []

    async def fake_run(bot):
        calls.append(bot)
        await gate.wait()
        return True

    monkeypatch.setattr(main, "run_topgg_vote", fake_run)
    monkeypatch.setattr(main, "_topgg_vote_task", None)
    bot = object()
    try:
        assert main.schedule_topgg_vote(bot) is True
        assert main.schedule_topgg_vote(bot) is False
        await asyncio_module.sleep(0)
        assert calls == [bot]
        gate.set()
        await main._topgg_vote_task
        assert main.schedule_topgg_vote(bot) is True
        gate.set()
        await main._topgg_vote_task
    finally:
        task = main._topgg_vote_task
        if task is not None and not task.done():
            gate.set()
            await task


@pytest.mark.asyncio
async def test_login_rejects_an_evil_authorize_url():
    evil = (
        "https://evil.example/api/oauth2/authorize?"
        "client_id=422087909634736160&response_type=code&"
        "redirect_uri=https%3A%2F%2Ftop.gg%2Fapi%2Fauth%2Fcallback%2Fdiscord"
    )
    session = FakeSession(auth_url_override=evil)
    result = await topggvote.vote("token-evil", session=session)

    assert result.outcome == topggvote.VoteOutcome.LOGIN_FAILED
    assert all(url != evil for _method, url, _kw in session.calls)


@pytest.mark.asyncio
async def test_login_fails_on_malformed_csrf_json():
    session = FakeSession(bad_csrf_json=True)
    result = await topggvote.vote("token-bad-json", session=session)

    assert result.outcome == topggvote.VoteOutcome.LOGIN_FAILED


@pytest.mark.asyncio
async def test_seeded_session_cache_skips_login():
    key = topggvote._cache_key("token-cache")
    topggvote._SESSION_CACHE[key] = (
        {"__Secure-authjs.session-token": "bearer-123"},
        time.monotonic() + 3600,
    )
    session = FakeSession(set_cookie=False)
    result = await topggvote.vote("token-cache", session=session)

    assert result.outcome == topggvote.VoteOutcome.VOTED
    assert [c for c in session.calls if c[1].endswith("/api/auth/csrf")] == []


@pytest.mark.asyncio
async def test_expired_session_cache_logs_in_again():
    key = topggvote._cache_key("token-expired")
    topggvote._SESSION_CACHE[key] = (
        {"__Secure-authjs.session-token": "bearer-123"},
        time.monotonic() - 1,
    )
    session = FakeSession()
    result = await topggvote.vote("token-expired", session=session)

    assert result.outcome == topggvote.VoteOutcome.VOTED
    assert len([c for c in session.calls if c[1].endswith("/api/auth/csrf")]) == 1


def test_authorize_sync_posts_token_and_returns_location(monkeypatch):
    seen = {}

    class Resp:
        def json(self):
            return {"location": CALLBACK_URL}

    def fake_post(url, **kwargs):
        seen["url"] = url
        seen["kwargs"] = kwargs
        return Resp()

    monkeypatch.setattr(topggvote.requests, "post", fake_post)
    monkeypatch.setattr(topggvote, "_authorize_sync", topggvote._orig_authorize_sync)
    location = topggvote._authorize_sync(AUTH_URL, "secret-token")

    assert location == CALLBACK_URL
    assert seen["url"] == AUTH_URL
    assert seen["kwargs"]["headers"]["Authorization"] == "secret-token"
    assert seen["kwargs"]["json"] == {"authorize": True, "suppress_cooldown": False}


def test_authorize_sync_failure_returns_empty(monkeypatch):
    def fake_post(url, **kwargs):
        raise RuntimeError("connection reset https://discord.com/?code=leak")

    monkeypatch.setattr(topggvote.requests, "post", fake_post)
    monkeypatch.setattr(topggvote, "_authorize_sync", topggvote._orig_authorize_sync)
    assert topggvote._authorize_sync(AUTH_URL, "secret-token") == ""


@pytest.mark.asyncio
async def test_service_writes_state_once_and_keeps_next_vote(monkeypatch):
    async def fake_vote(token, **kwargs):
        return topggvote.VoteResult(
            topggvote.VoteOutcome.VOTED, username="Lewazus"
        )

    monkeypatch.setattr(topggvote, "vote", fake_vote)
    await shared_state.update(
        topgg_vote_status="",
        topgg_vote_at=None,
        topgg_next_vote_at="2030-01-01T00:00:00Z",
    )

    result = await topggvote.run_vote_once("token-svc", source="checklist")

    assert result.outcome == topggvote.VoteOutcome.VOTED
    state = shared_state.get_state_sync()
    assert state.topgg_vote_status == "voted"
    assert state.topgg_next_vote_at == "2030-01-01T00:00:00Z"
    assert state.events[0].text == "top.gg vote recorded."
    assert state.events[0].meta["source"] == "checklist"


@pytest.mark.asyncio
async def test_service_returns_busy_while_locked(monkeypatch):
    async def fake_vote(token, **kwargs):
        raise AssertionError("busy callers must not vote")

    monkeypatch.setattr(topggvote, "vote", fake_vote)
    async with topggvote._VOTE_LOCK:
        result = await topggvote.run_vote_once("token-busy")

    assert result.outcome == topggvote.VoteOutcome.BUSY


@pytest.mark.asyncio
async def test_service_honors_the_disabled_setting(monkeypatch):
    async def fake_vote(token, **kwargs):
        raise AssertionError("disabled service must not vote")

    monkeypatch.setattr(topggvote, "vote", fake_vote)
    monkeypatch.setattr(
        topggvote.config, "get",
        lambda path, default=None: False
        if path == "checklist.vote_enabled"
        else default,
    )

    result = await topggvote.run_vote_once("token-off")

    assert result.outcome == topggvote.VoteOutcome.DISABLED


@pytest.mark.asyncio
async def test_service_gates_recent_failures_for_checklist_only(monkeypatch):
    import asyncio as asyncio_module

    async def fake_vote(token, **kwargs):
        return topggvote.VoteResult(
            topggvote.VoteOutcome.ALREADY_VOTED, username="Lewazus"
        )

    monkeypatch.setattr(topggvote, "vote", fake_vote)
    monkeypatch.setattr(topggvote, "_LAST_ATTEMPT_AT", time.monotonic())
    monkeypatch.setattr(
        topggvote, "_LAST_OUTCOME", topggvote.VoteOutcome.CAPTCHA_REQUIRED
    )

    skipped = await topggvote.run_vote_once("token-gate", source="checklist")
    assert skipped.outcome == topggvote.VoteOutcome.SKIPPED

    manual = await topggvote.run_vote_once("token-gate", source="manual")
    assert manual.outcome == topggvote.VoteOutcome.ALREADY_VOTED
    assert asyncio_module is not None


@pytest.mark.asyncio
async def test_service_enforces_the_overall_deadline(monkeypatch):
    import asyncio as asyncio_module

    async def fake_vote(token, **kwargs):
        await asyncio_module.sleep(5)
        return topggvote.VoteResult(topggvote.VoteOutcome.VOTED)

    monkeypatch.setattr(topggvote, "vote", fake_vote)
    monkeypatch.setattr(topggvote, "VOTE_DEADLINE_SECS", 0.05)

    result = await topggvote.run_vote_once("token-slow")

    assert result.outcome == topggvote.VoteOutcome.ERROR
    assert result.detail == "top.gg vote timed out"


@pytest.mark.asyncio
async def test_solve_task_returns_turnstile_token_and_agent(monkeypatch):
    from cogs import captcha

    async def fake_sleep(seconds):
        return None

    monkeypatch.setattr(captcha.asyncio, "sleep", fake_sleep)

    class FakeYesCaptchaResponse:
        def __init__(self, payload):
            self.status = 200
            self._payload = payload

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def json(self):
            return self._payload

    class FakeYesCaptchaSession:
        def post(self, url, **kwargs):
            if url.endswith("createTask"):
                return FakeYesCaptchaResponse({"errorId": 0, "taskId": "t1"})
            return FakeYesCaptchaResponse({
                "errorId": 0,
                "status": "ready",
                "solution": {"token": "turnstile-tok", "userAgent": "UA-1"},
            })

    client = captcha.YesCaptchaClient("key-1")
    result = await client._solve_task(
        FakeYesCaptchaSession(),
        1,
        sitekey="0xTestKey",
        website_url="https://top.gg",
        task_type="TurnstileTaskProxylessM1",
        want_agent=True,
    )

    assert result == ("turnstile-tok", "UA-1")
