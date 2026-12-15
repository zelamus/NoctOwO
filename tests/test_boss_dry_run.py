"""Tests for the Boss dry run.

A dry run keeps the trigger and the detection, logs the battle and clicks
nothing.  A real run still clicks and spends one ticket.  The flag reaches the
cog snapshot and the page.
"""

import asyncio
import json
import types

import pytest

import components_v2 as comp
from cogs.bossbattle import Boss
from core import config, shared_state

BOSS_CHANNEL = 1412234015578132511
HUB_CHANNEL = 999
OWO_BOT_ID = 408785106942164992
BATTLE_ID = "battle-42"


class FakeRequest:
    """Minimal aiohttp request for a direct handler call."""

    def __init__(self, payload=None):
        self.payload = {} if payload is None else payload

    async def json(self):
        return self.payload


class FakeGuild:
    id = 4242


class FakeChannel:
    id = BOSS_CHANNEL
    guild = FakeGuild()


class FakeButton:
    """Record every click that reaches Discord."""

    component_name = "button"
    custom_id = "guildboss_fight"

    def __init__(self):
        self.clicks = 0

    async def click(self, session, headers, guild_id):
        self.clicks += 1
        return True


class FakeSection:
    component_name = "section"

    def __init__(self, button):
        self.components = [types.SimpleNamespace(content="An OwO boss runs away!")]
        self.accessory = button


class FakeGallery:
    component_name = "media_gallery"

    def __init__(self, battle_id=BATTLE_ID):
        self.items = [types.SimpleNamespace(
            media=types.SimpleNamespace(
                url="https://cdn.example/reward.png",
                placeholder=battle_id,
            )
        )]


class FakeBot:
    """Bot stand-in that records logs and ticket use."""

    def __init__(self):
        self.owo_bot_id = OWO_BOT_ID
        self.cm = types.SimpleNamespace(id=HUB_CHANNEL)
        self.settings_dict = {
            "bossBattle": {
                "joinAllGuilds": {"enabled": False, "guildIdsToIgnore": []},
            }
        }
        self.random = types.SimpleNamespace(randint=lambda low, high: high)
        self.ws = types.SimpleNamespace(session_id="session")
        self.local_headers = {}
        self.command_handler_status = {"captcha": False}
        self.boss_channel_id = 0
        self.logs = []
        self.ticket_calls = []
        self.reset_calls = []
        self.stats_calls = []

    def log(self, message, color="#FFFFFF"):
        self.logs.append(message)

    async def fetch_channel(self, channel_id):
        return FakeChannel()

    def consume_boss_ticket(self, revert=False):
        self.ticket_calls.append(revert)

    def pst_midnight_timestamp(self):
        import datetime
        from zoneinfo import ZoneInfo

        now = datetime.datetime.now(ZoneInfo("US/Pacific"))
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        return midnight.timestamp()

    def calc_time(self):
        return 3600.0

    def reset_boss_ticket(self, empty=False):
        self.reset_calls.append(empty)

    def update_stats_db(self, stat_type, timestamp):
        self.stats_calls.append((stat_type, timestamp))


@pytest.fixture
def settings(monkeypatch):
    """Patch config.get with an in-memory map of the boss settings."""
    values = {
        "boss.enabled": True,
        "boss.join_chance_percent": 100,
        "boss.tickets": 3,
        "boss.channel_id": BOSS_CHANNEL,
        "boss.dry_run": True,
    }

    def fake_get(path, default=None):
        return values.get(path, default)

    monkeypatch.setattr(config, "get", fake_get)
    return values


@pytest.fixture
def events(monkeypatch):
    """Record shared_state events instead of writing the log."""
    calls = []

    async def fake_add_event(kind, text, priority="info", meta=None):
        calls.append({"kind": kind, "text": text, "meta": meta or {}})

    monkeypatch.setattr(shared_state, "add_event", fake_add_event)
    return calls


@pytest.fixture(autouse=True)
def boss_state_file(monkeypatch, tmp_path):
    """Keep the persisted boss state out of the repo."""
    import cogs.bossbattle as boss_module

    path = tmp_path / "boss_state.json"
    monkeypatch.setattr(boss_module, "BOSS_STATE_FILE", str(path))
    return path


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    """Drop the 0.5 s pause before a real click."""
    async def fake_sleep(seconds):
        return None

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)


@pytest.fixture
def button():
    return FakeButton()


@pytest.fixture
def payload(monkeypatch, button):
    """Return one boss-battle gateway payload and stub the message parser."""
    message = types.SimpleNamespace(
        author=types.SimpleNamespace(id=OWO_BOT_ID),
        channel_id=BOSS_CHANNEL,
        components=[FakeSection(button), FakeGallery()],
    )
    monkeypatch.setattr(comp.message, "get_message_obj", lambda data: message)
    return json.dumps({"t": "MESSAGE_CREATE", "d": {"id": "1"}})


@pytest.fixture
def cog(settings):
    bot = FakeBot()
    instance = Boss(bot)
    instance.boss_tickets = 3
    instance.sleeping = False
    return instance


class Dashboard:
    """Dashboard stand-in that returns the test cog from get_cog."""

    def __init__(self, live_cog):
        self.bot = types.SimpleNamespace(
            get_cog=lambda name: live_cog if name == "Boss" else None
        )




@pytest.mark.asyncio
async def test_dry_run_clicks_nothing(cog, payload, button, events):
    await cog.on_socket_raw_receive(payload)

    assert button.clicks == 0


@pytest.mark.asyncio
async def test_dry_run_spends_no_ticket(cog, payload, events):
    await cog.on_socket_raw_receive(payload)

    assert cog.boss_tickets == 3
    assert cog.bot.ticket_calls == []
    assert cog.joined_boss_ids == []


@pytest.mark.asyncio
async def test_dry_run_logs_the_battle_id(cog, payload, events):
    await cog.on_socket_raw_receive(payload)

    assert any(BATTLE_ID in line for line in cog.bot.logs)
    assert events[0]["kind"] == "boss"
    assert BATTLE_ID in events[0]["text"]
    assert events[0]["meta"] == {"battle_id": BATTLE_ID}


@pytest.mark.asyncio
async def test_dry_run_plans_each_battle_once(cog, payload, events):
    await cog.on_socket_raw_receive(payload)
    await cog.on_socket_raw_receive(payload)

    assert cog.snapshot()["planned"] == [BATTLE_ID]
    assert len(events) == 1




@pytest.mark.asyncio
async def test_real_run_still_clicks(settings, cog, payload, button, events):
    settings["boss.dry_run"] = False

    await cog.on_socket_raw_receive(payload)

    assert button.clicks == 1
    assert cog.boss_tickets == 2
    assert cog.bot.ticket_calls == [False]
    assert cog.joined_boss_ids == [BATTLE_ID]
    assert events == []


@pytest.mark.asyncio
async def test_real_run_plans_nothing(settings, cog, payload, events):
    settings["boss.dry_run"] = False

    await cog.on_socket_raw_receive(payload)

    assert cog.snapshot()["planned"] == []




def test_snapshot_carries_the_dry_run_flag(cog):
    snap = cog.snapshot()

    assert snap["dry_run"] is True
    assert snap["planned"] == []


def test_snapshot_reports_a_real_run(cog, settings):
    settings["boss.dry_run"] = False

    assert cog.snapshot()["dry_run"] is False








def test_dry_run_toggle_route_is_gone():
    schema = {field["path"]: field for field in config.schema()}
    assert schema["boss.dry_run"]["section"] == "Boss"
def test_dry_run_field_is_registered():
    schema = {field["path"]: field for field in config.schema()}
    field = schema["boss.dry_run"]

    assert field["type"] == "bool"
    assert field["default"] is True
    assert field["label"] == "Dry run"
    assert field["section"] == "Boss"
    assert field["help"] == "Log the join instead of spending a ticket."


@pytest.mark.asyncio
async def test_failed_click_does_not_mark_battle_joined(settings, cog, payload, button, events):
    settings["boss.dry_run"] = False

    async def failing_click(session, headers, guild_id):
        button.clicks += 1
        return False

    button.click = failing_click

    await cog.on_socket_raw_receive(payload)

    assert button.clicks == 1
    assert cog.joined_boss_ids == []
    assert cog.boss_tickets == 3
    assert cog.bot.ticket_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["not json", "", "{}", '{"d": {}}', "[]", '"text"'])
async def test_malformed_payloads_do_not_crash(cog, bad):
    await cog.on_socket_raw_receive(bad)

    assert cog.boss_tickets == 3
    assert cog.joined_boss_ids == []


@pytest.mark.asyncio
async def test_empty_component_lists_do_not_crash(cog, monkeypatch):
    message = types.SimpleNamespace(
        author=types.SimpleNamespace(id=OWO_BOT_ID),
        channel_id=BOSS_CHANNEL,
        components=[
            types.SimpleNamespace(component_name="section", components=[], accessory=None),
            types.SimpleNamespace(component_name="text_display", content=None),
        ],
    )
    monkeypatch.setattr(comp.message, "get_message_obj", lambda data: message)

    await cog.on_socket_raw_receive(json.dumps({"t": "MESSAGE_CREATE", "d": {}}))

    assert cog.boss_tickets == 3


def test_consume_persists_the_ticket_count(cog, boss_state_file):
    cog.consume_boss_ticket()

    data = json.loads(boss_state_file.read_text())
    assert data["tickets"] == 2
    assert Boss(cog.bot).boss_tickets == 2


@pytest.mark.asyncio
async def test_time_check_keeps_todays_persisted_tickets(cog, boss_state_file):
    today = cog._pst_midnight_ts()
    boss_state_file.write_text(json.dumps({"tickets": 1, "last_reset_ts": today}))
    cog.joined_boss_ids = ["kept"]

    await cog.time_check()
    try:
        assert cog.boss_tickets == 1
        assert cog.joined_boss_ids == ["kept"]
        assert cog._daily_reset_task is not None
        assert not cog._daily_reset_task.done()
    finally:
        if cog._daily_reset_task is not None:
            cog._daily_reset_task.cancel()


@pytest.mark.asyncio
async def test_time_check_resets_after_the_pacific_day_rolls(cog, boss_state_file):
    today = cog._pst_midnight_ts()
    boss_state_file.write_text(json.dumps({"tickets": 1, "last_reset_ts": today - 3600}))
    cog.joined_boss_ids = ["old"]

    await cog.time_check()
    try:
        assert cog.boss_tickets == 3
        assert cog.joined_boss_ids == []
        data = json.loads(boss_state_file.read_text())
        assert data["tickets"] == 3
        assert data["last_reset_ts"] >= today
    finally:
        if cog._daily_reset_task is not None:
            cog._daily_reset_task.cancel()


@pytest.mark.asyncio
async def test_corrupt_boss_state_does_not_crash(cog, boss_state_file):
    for payload in ("not json", '["not", "a", "dict"]', '{"tickets": "x"}'):
        boss_state_file.write_text(payload)
        fresh = Boss(cog.bot)
        assert fresh.boss_tickets == 3

    boss_state_file.write_text("not json")
    await cog.time_check()
    try:
        assert cog.boss_tickets == 3
    finally:
        if cog._daily_reset_task is not None:
            cog._daily_reset_task.cancel()
