"""Tests for the captcha hold in ``main.py``."""

import asyncio
import os
import types

import pytest
import pytest_asyncio

import main
from core import shared_state

CAPTCHA_FIELDS = (
    "captcha_detected",
    "captcha_panel_enabled",
    "captcha_kind",
    "captcha_image_url",
    "captcha_letter_count",
    "captcha_answers_tried",
    "captcha_detected_at",
    "captcha_last_reminder_at",
    "captcha_resume_at",
    "captcha_balance",
    "captcha_solves_left",
    "captcha_balance_checked_at",
    "captcha_solver_used",
    "captcha_wrong_answers",
    "captcha_hcaptcha_sitekey",
    "humanizer_state",
    "schedule_active",
)


@pytest_asyncio.fixture
async def captcha_guard(monkeypatch):
    """Record captcha calls. The fixture restores shared state after."""
    state = shared_state.get_state_sync()
    saved = {name: getattr(state, name) for name in CAPTCHA_FIELDS}
    records = {"analytics": [], "pending": [], "clears": []}

    def record_captcha(*args, **kwargs):
        records["analytics"].append(args)

    monkeypatch.setattr(main.analytics, "record_captcha", record_captcha)
    monkeypatch.setattr(main, "_write_captcha_pending", records["pending"].append)
    monkeypatch.setattr(
        main, "_clear_captcha_pending", lambda: records["clears"].append(True)
    )
    monkeypatch.setattr(main, "CAPTCHA_HOLD", False)
    _patch_config(monkeypatch, {"captcha.resume_delay_secs": 0})
    try:
        yield records
    finally:
        await shared_state.update(**saved)


def _make_bot():
    """Make one Bot instance. The helper skips ``Bot.__init__``."""
    bot = object.__new__(main.Bot)
    bot.captcha_dm_channel = None
    bot.captcha_kill_task = None
    bot.captcha_resume_task = None
    bot.captcha_solver_used = ""
    bot.captcha_last_confidence = None
    bot._yescaptcha_client = None
    bot._yescaptcha_key = ""
    bot.command_handler_status = {"captcha": False}
    bot.session = None
    bot._connection = types.SimpleNamespace(user=None)
    bot.local_headers = {}
    bot._start_captcha_kill_timer = lambda *args, **kwargs: None
    bot._alert_captcha_async = lambda *args, **kwargs: None
    return bot


def _patch_config(monkeypatch, overrides):
    """Patch ``config.get``. The helper returns override values first."""
    real_get = main.config.get

    def _get(path=None, default=None, *args, **kwargs):
        if path in overrides:
            return overrides[path]
        return real_get(path, default, *args, **kwargs)

    monkeypatch.setattr(main.config, "get", _get)


class FakeChannel:
    """One fake channel. The class records each send call."""

    def __init__(self):
        self.sent = []

    async def send(self, *args, **kwargs):
        self.sent.append((args, kwargs))


class FakeMessage:
    """One fake captcha message."""

    def __init__(self, channel):
        self.content = (
            "Please verify you are human. Here is a link with 5 letters"
        )
        self.attachments = []
        self.embeds = []
        self.channel = channel


def _results(records):
    """Return the result value from each analytics record."""
    return [args[2] for args in records["analytics"] if len(args) > 2]


@pytest.mark.asyncio
async def test_resume_without_proof_refused(captcha_guard, monkeypatch):
    """Resume without proof keeps the hold."""
    monkeypatch.setattr(main, "CAPTCHA_HOLD", True)
    await shared_state.update(captcha_detected=True, captcha_kind="letterword")
    bot = _make_bot()
    result = await bot.resume_captcha()
    assert result["ok"] is False
    assert main.CAPTCHA_HOLD is True
    assert "solved" not in _results(captcha_guard)


@pytest.mark.asyncio
async def test_resume_with_proof_clears_hold(captcha_guard, monkeypatch):
    """Resume with proof clears the hold."""
    monkeypatch.setattr(main, "CAPTCHA_HOLD", True)
    await shared_state.update(captcha_detected=True, captcha_kind="letterword")
    bot = _make_bot()
    result = await bot.resume_captcha(proof=True)
    assert result["ok"] is True
    assert main.CAPTCHA_HOLD is False
    assert shared_state.get_state_sync().captcha_detected is False
    assert "solved" in _results(captcha_guard)


@pytest.mark.asyncio
async def test_resume_with_force_clears_hold(captcha_guard, monkeypatch):
    """Resume with force clears the hold."""
    monkeypatch.setattr(main, "CAPTCHA_HOLD", True)
    await shared_state.update(captcha_detected=True, captcha_kind="letterword")
    bot = _make_bot()
    result = await bot.resume_captcha(force=True)
    assert result["ok"] is True
    assert main.CAPTCHA_HOLD is False
    assert "resumed_unverified" in _results(captcha_guard)


@pytest.mark.asyncio
async def test_delayed_resume(captcha_guard, monkeypatch):
    """Proof schedules a delayed clear. The hold stays until the delay ends."""
    _patch_config(monkeypatch, {"captcha.resume_delay_secs": 0.2})
    monkeypatch.setattr(main, "CAPTCHA_HOLD", True)
    await shared_state.update(
        captcha_detected=True,
        captcha_kind="letterword",
        captcha_detected_at=1720000000.5,
    )
    bot = _make_bot()
    result = await bot.resume_captcha(proof=True)
    assert result["ok"] is True
    assert result["delayed"] is True
    assert main.CAPTCHA_HOLD is True
    await asyncio.sleep(0.45)
    assert main.CAPTCHA_HOLD is False
    assert shared_state.get_state_sync().captcha_detected is False


@pytest.mark.asyncio
async def test_handle_letterword_sets_hold(captcha_guard, monkeypatch):
    """One letterword message sets the hold."""
    _patch_config(
        monkeypatch,
        {
            "captcha.letterword_enabled": False,
            "captcha.hcaptcha_enabled": False,
            "captcha.panel_enabled": True,
            "safety.exit_on_captcha": True,
        },
    )
    bot = _make_bot()
    message = FakeMessage(FakeChannel())
    await bot.handle_human_check(message)
    state = shared_state.get_state_sync()
    assert main.CAPTCHA_HOLD is True
    assert state.captcha_kind == "letterword"
    assert state.captcha_letter_count == 5
    assert len(captcha_guard["pending"]) == 1
    assert captcha_guard["pending"][0]["kind"] == "letterword"
    assert ("letterword", "detect", "detected") in captcha_guard["analytics"]


@pytest.mark.asyncio
async def test_handle_dedupes_when_hold_active(captcha_guard, monkeypatch):
    """A second message does not write pending again."""
    monkeypatch.setattr(main, "CAPTCHA_HOLD", True)
    bot = _make_bot()
    message = FakeMessage(FakeChannel())
    await bot.handle_human_check(message)
    assert captcha_guard["pending"] == []


@pytest.mark.asyncio
async def test_captcha_pending_path_is_sanitized(monkeypatch):
    """The pending path uses a clean slug."""
    monkeypatch.setattr(
        main, "_self_account_name", lambda: "bad name/with slash"
    )
    path = main._captcha_pending_path()
    name = os.path.basename(path)
    assert path.endswith(".json")
    assert name.startswith("captcha_pending_")
    slug = name[len("captcha_pending_") : -len(".json")]
    assert slug
    assert " " not in slug
    assert "/" not in slug
    assert "\\" not in slug


@pytest.mark.asyncio
async def test_submit_answer_passthrough_off(captcha_guard, monkeypatch):
    """The bot refuses a manual answer when passthrough is off."""
    _patch_config(monkeypatch, {"captcha.passthrough_enabled": False})
    await shared_state.update(captcha_detected=True, captcha_kind="letterword")
    bot = _make_bot()
    channel = FakeChannel()
    bot.captcha_dm_channel = channel
    result = await bot.submit_captcha_answer("abcde")
    assert result == {"ok": False, "message": "Manual passthrough is off."}
    assert channel.sent == []


@pytest.mark.asyncio
async def test_hcaptcha_token_needs_no_api_key(captcha_guard, monkeypatch):
    """The manual token path verifies without a YesCaptcha key."""
    seen = {}

    class FakeClient:
        """One fake YesCaptcha client. The class records the verify call."""

        balance = None

        def __init__(self, key):
            seen["key"] = key

        async def verify_token(self, headers, user_id, token):
            seen["token"] = token
            return True

    monkeypatch.setattr(main.captcha_feature, "YesCaptchaClient", FakeClient)
    monkeypatch.setattr(main.config, "token", lambda name: "")
    await shared_state.update(captcha_detected=True, captcha_kind="hcaptcha")
    bot = _make_bot()
    result = await bot.submit_captcha_hcaptcha_token("manual-token")
    assert result["ok"] is True
    assert seen == {"key": "", "token": "manual-token"}


@pytest.mark.asyncio
async def test_restore_skips_active_hold(captcha_guard, monkeypatch):
    """A restore during an active hold keeps the current episode."""
    monkeypatch.setattr(main, "CAPTCHA_HOLD", True)
    monkeypatch.setattr(
        main,
        "_read_captcha_pending",
        lambda: {"kind": "hcaptcha", "detected_at": 1.0, "letter_count": 0},
    )
    await shared_state.update(
        captcha_detected=True, captcha_kind="hcaptcha", captcha_detected_at=99.0
    )
    bot = _make_bot()
    await bot._restore_captcha_pending()
    state = shared_state.get_state_sync()
    assert state.captcha_detected_at == 99.0
