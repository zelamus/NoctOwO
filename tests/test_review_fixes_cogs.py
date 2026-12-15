"""Tests for the review fixes in the autoquest and giveaway cogs.

The tests also cover the economy state cache.  Each test uses fakes or a
temporary file.  No test needs a live bot or a network call.
"""

import asyncio
import json
import os
import types

import pytest

from cogs import autoquest, economy, giveaway
from cogs.economy import Economy, state_file_mtime
from core import shared_state


@pytest.fixture(autouse=True)
def reset_economy_instance(monkeypatch):
    """Clear the module instance pointer after each test."""
    monkeypatch.setattr(economy, "_instance", None)


@pytest.fixture
def economy_state_file(monkeypatch, tmp_path):
    """Point the economy state file at a temporary path."""
    path = tmp_path / "economy_state.json"
    monkeypatch.setattr(economy, "STATE_FILE", str(path))
    return path


def _wq_raw():
    """Return a raw payload that the wq detector accepts."""
    return {
        "components": [
            {
                "type": 12,
                "items": [{"media": {"url": "https://example.invalid/quest-rows.png"}}],
            }
        ]
    }


class _FakeResponse:
    """Return a fixed status from the fake interaction post."""

    status = 204

    async def text(self):
        return ""


class _FakePost:
    """Act as the async context manager that a post call returns."""

    def __init__(self, session):
        self._session = session

    async def __aenter__(self):
        return _FakeResponse()

    async def __aexit__(self, *args):
        return False


class _FakeSession:
    """Record post calls and return a successful response."""

    closed = False

    def __init__(self):
        self.calls = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append(
            {"url": url, "json": json, "headers": headers, "timeout": timeout}
        )
        return _FakePost(self)


@pytest.mark.asyncio
async def test_wait_for_raw_cache_returns_a_late_entry():
    """The poll helper reads a cache entry that arrives after the call."""
    bot = types.SimpleNamespace(_raw_message_cache={})

    async def fill_cache():
        await asyncio.sleep(0.12)
        bot._raw_message_cache["42"] = {"ok": True}

    task = asyncio.create_task(fill_cache())
    raw = await autoquest._wait_for_raw_cache(bot, 42, timeout=2.0)
    await task
    assert raw == {"ok": True}


@pytest.mark.asyncio
async def test_wait_for_raw_cache_returns_none_at_the_deadline():
    """The poll helper returns None when no entry arrives in time."""
    bot = types.SimpleNamespace(_raw_message_cache={})
    raw = await autoquest._wait_for_raw_cache(bot, 42, timeout=0.12)
    assert raw is None


@pytest.mark.asyncio
async def test_wq_waiter_polls_for_a_late_raw_entry():
    """The wq waiter accepts a v2 reply whose raw entry arrives late."""
    channel = types.SimpleNamespace(id=999)
    msg = types.SimpleNamespace(
        id=42,
        author=types.SimpleNamespace(id=autoquest.OWO_BOT_ID),
        channel=channel,
        flags=types.SimpleNamespace(value=32768),
        embeds=[],
    )
    raw = _wq_raw()
    bot = types.SimpleNamespace(_raw_message_cache={})

    async def fake_wait_for(event, check=None, timeout=None):
        assert event == "message"
        assert check(msg)
        return msg

    bot.wait_for = fake_wait_for

    async def fill_cache():
        await asyncio.sleep(0.2)
        bot._raw_message_cache["42"] = raw

    cog = object.__new__(autoquest.AutoQuest)
    cog.bot = bot
    task = asyncio.create_task(fill_cache())
    got_msg, got_raw = await cog._wait_for_wq_response(channel, timeout=5.0)
    await task
    assert got_msg is msg
    assert got_raw is raw


@pytest.mark.asyncio
async def test_wq_waiter_times_out_when_no_raw_entry_arrives():
    """The wq waiter keeps the old return shape when the cache stays empty."""
    channel = types.SimpleNamespace(id=999)
    msg = types.SimpleNamespace(
        id=42,
        author=types.SimpleNamespace(id=autoquest.OWO_BOT_ID),
        channel=channel,
        flags=types.SimpleNamespace(value=32768),
        embeds=[],
    )

    async def fake_wait_for(event, check=None, timeout=None):
        return msg

    bot = types.SimpleNamespace(_raw_message_cache={}, wait_for=fake_wait_for)
    cog = object.__new__(autoquest.AutoQuest)
    cog.bot = bot
    got_msg, got_raw = await cog._wait_for_wq_response(channel, timeout=0.25)
    assert got_msg is msg
    assert got_raw is None


def test_get_interact_session_reuses_one_session(monkeypatch):
    """The session helper creates one session for the running loop."""
    created = []

    class FakeClientSession:
        def __init__(self, timeout=None):
            self.timeout = timeout
            self.closed = False
            created.append(self)

    monkeypatch.setattr(autoquest, "_INTERACT_SESSION", None)
    monkeypatch.setattr(autoquest, "_INTERACT_SESSION_LOOP", None)
    monkeypatch.setattr(autoquest.aiohttp, "ClientSession", FakeClientSession)

    async def call_twice():
        first = autoquest._get_interact_session()
        second = autoquest._get_interact_session()
        return first, second

    first, second = asyncio.run(call_twice())
    assert first is second
    assert len(created) == 1
    assert created[0].timeout.total == 15


@pytest.mark.asyncio
async def test_interact_reuses_the_session_and_sets_a_timeout(monkeypatch):
    """Each click posts through the shared session with a 15 second timeout."""
    session = _FakeSession()
    monkeypatch.setattr(autoquest, "_get_interact_session", lambda: session)
    bot = types.SimpleNamespace(
        ws=types.SimpleNamespace(session_id="sid"),
        token="tok",
        local_headers={"Authorization": "tok"},
    )
    cog = object.__new__(autoquest.AutoQuest)
    cog.bot = bot
    channel = types.SimpleNamespace(id=7, guild=None)

    assert await cog._interact(channel, 42, 32768, 2, "quests:rr")
    assert await cog._interact(channel, 42, 32768, 3, "quests:select", ["1"])

    assert len(session.calls) == 2
    for call in session.calls:
        assert call["url"] == "https://discord.com/api/v9/interactions"
        assert call["timeout"].total == 15
    assert session.calls[0]["json"]["data"] == {
        "component_type": 2,
        "custom_id": "quests:rr",
    }
    assert session.calls[1]["json"]["data"] == {
        "component_type": 3,
        "custom_id": "quests:select",
        "values": ["1"],
    }
    assert session.calls[0]["json"]["session_id"] == "sid"


def test_save_db_writes_the_same_file_format(monkeypatch, tmp_path):
    """The giveaway save writes the joined ids under the joined key."""
    path = tmp_path / "giveaway_db.json"
    monkeypatch.setattr(giveaway, "DB_PATH", str(path))
    giveaway._save_db({2, 1})
    data = json.loads(path.read_text(encoding="utf-8"))
    assert set(data) == {"joined"}
    assert set(data["joined"]) == {1, 2}


@pytest.mark.asyncio
async def test_click_and_record_saves_in_a_thread(monkeypatch):
    """A recorded click saves a copy of the joined set off the event loop."""
    saved = []

    def fake_save(joined):
        saved.append(set(joined() if callable(joined) else joined))

    monkeypatch.setattr(giveaway, "_save_db", fake_save)
    monkeypatch.setattr(giveaway, "_load_db", set)
    state = shared_state.get_state_sync()
    old_captcha = state.captcha_detected
    state.captcha_detected = False
    try:
        cog = giveaway.Giveaway(bot=None)

        class FakeButton:
            async def click(self):
                return None

        message = types.SimpleNamespace(
            id=55,
            embeds=[],
            channel=types.SimpleNamespace(name="giveaways"),
        )
        await cog._click_and_record(FakeButton(), message)
    finally:
        state.captcha_detected = old_captcha

    assert cog.joined == {55}
    assert saved == [{55}]


def test_state_file_mtime_reports_a_missing_file(economy_state_file):
    """A missing state file reports a modification time of None."""
    assert state_file_mtime() is None
    economy_state_file.write_text("{}", encoding="utf-8")
    assert isinstance(state_file_mtime(), int)


def test_load_state_skips_a_file_with_the_same_mtime(economy_state_file):
    """An unchanged mtime means the next load reads nothing from disk."""
    economy_state_file.write_text(
        json.dumps({"day": Economy._utc_day(), "total": 100}), encoding="utf-8"
    )
    cog = Economy(bot=None)
    assert cog.today_total() == 100

    mtime = economy_state_file.stat().st_mtime_ns
    economy_state_file.write_text(
        json.dumps({"day": Economy._utc_day(), "total": 999}), encoding="utf-8"
    )
    os.utime(economy_state_file, ns=(mtime, mtime))

    cog._load_state()
    assert cog.today_total() == 100


def test_load_state_reloads_when_the_mtime_changes(economy_state_file):
    """A changed mtime means the next load adopts the saved total."""
    economy_state_file.write_text(
        json.dumps({"day": Economy._utc_day(), "total": 100}), encoding="utf-8"
    )
    cog = Economy(bot=None)
    assert cog.today_total() == 100

    mtime = economy_state_file.stat().st_mtime_ns
    economy_state_file.write_text(
        json.dumps({"day": Economy._utc_day(), "total": 999}), encoding="utf-8"
    )
    bumped = mtime + 5_000_000_000
    os.utime(economy_state_file, ns=(bumped, bumped))

    cog._load_state()
    assert cog.today_total() == 999


def test_save_state_primes_the_mtime_cache(economy_state_file):
    """A save records the new mtime so the next load skips the disk read."""
    cog = Economy(bot=None)
    cog._today_total = 123
    cog._save_state()
    assert economy_state_file.exists()

    mtime = economy_state_file.stat().st_mtime_ns
    economy_state_file.write_text(
        json.dumps({"day": Economy._utc_day(), "total": 555}), encoding="utf-8"
    )
    os.utime(economy_state_file, ns=(mtime, mtime))

    cog._load_state()
    assert cog.today_total() == 123
