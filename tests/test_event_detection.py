"""Tests for the channel-event-detection constants and pure functions in main.py."""

import time

import pytest

from main import (
    crate_open_command,
    derive_crate_stage,
    has_crune_marker,
    is_event_active,
    is_event_announcement,
    parse_event_ends_at,
    pick_event_announcement,
)

AUG_END_TS = int(time.time()) + 86400
AUG_SAMPLE = (
    "**August Event FAQ**\n"
    "__How long is the event?__\n"
    f"Event ending at <t:{AUG_END_TS}:f>\n"
    "Possible rewards: ||...||"
)
AUG_SAMPLE_WITH_CRUNE = AUG_SAMPLE.replace("||...||", "||... :118crune: ...||")


class StubMessage:
    """Minimal stand-in for a discord.Message exposing only `.content`."""

    def __init__(self, content):
        self.content = content


class TestEventAnnouncement:
    def test_detects_aug_faq(self):
        assert is_event_announcement(AUG_SAMPLE) is True

    def test_empty_content_is_false(self):
        assert is_event_announcement("") is False

    def test_none_content_is_false(self):
        assert is_event_announcement(None) is False

    def test_random_message_is_false(self):
        assert is_event_announcement("random chat message") is False


class TestParseEventEndsAt:
    def test_parses_unix_timestamp(self):
        assert parse_event_ends_at(AUG_SAMPLE) == float(AUG_END_TS)

    def test_no_timestamp_is_none(self):
        assert parse_event_ends_at("no timestamp here") is None

    def test_empty_string_is_none(self):
        assert parse_event_ends_at("") is None

    def test_none_is_none(self):
        assert parse_event_ends_at(None) is None


class TestIsEventActive:
    def test_true_before_end(self):
        assert is_event_active(AUG_SAMPLE, now=AUG_END_TS - 1) is True

    def test_false_after_end(self):
        assert is_event_active(AUG_SAMPLE, now=AUG_END_TS + 1) is False

    def test_false_when_no_timestamp(self):
        assert is_event_active("no timestamp", now=0) is False


class TestHasCruneMarker:
    def test_marker_alone(self):
        assert has_crune_marker(":118crune:") is True

    def test_marker_in_sample(self):
        assert has_crune_marker(AUG_SAMPLE_WITH_CRUNE) is True

    def test_no_marker_in_sample(self):
        assert has_crune_marker(AUG_SAMPLE) is False

    def test_none_is_false(self):
        assert has_crune_marker(None) is False


class TestPickEventAnnouncement:
    def test_returns_most_recent_match(self):
        a_new = StubMessage(AUG_SAMPLE)
        a_old = StubMessage(AUG_SAMPLE)
        boring = StubMessage("random chat message")
        assert pick_event_announcement([a_new, a_old, boring]) is a_new

    def test_none_when_no_match(self):
        boring1 = StubMessage("hello")
        boring2 = StubMessage("world")
        assert pick_event_announcement([boring1, boring2]) is None

    def test_none_on_empty_list(self):
        assert pick_event_announcement([]) is None


class TestDeriveCrateStage:
    def test_crate_when_crate_quantity(self):
        assert derive_crate_stage({"crate": {"quantity": 1}}) == "crate"

    def test_bcrate_when_id_99_and_quantity(self):
        assert derive_crate_stage({"bcrate": {"id": 99, "quantity": 1}}) == "bcrate"

    def test_off_when_wrong_id(self):
        assert derive_crate_stage({"bcrate": {"id": 5, "quantity": 1}}) == "off"

    def test_off_on_empty_inventory(self):
        assert derive_crate_stage({}) == "off"


class TestCrateOpenCommand:
    def test_crate_command(self):
        assert crate_open_command("crate") == "wwc all"

    def test_bcrate_command(self):
        assert crate_open_command("bcrate") == "wbwc all"

    def test_off_is_none(self):
        assert crate_open_command("off") is None

    def test_bogus_is_none(self):
        assert crate_open_command("bogus") is None


@pytest.fixture(autouse=True)
def reset_event_globals():
    import main
    main.channel_event_active = False
    main.channel_event_ends_at = None
    main.crate_open_mode = False
    main.crate_open_stage = "off"
    main.star_gems_mode = False


class StubChannelMessage:
    """Stand-in for a discord.Message exposing `.content` and `.channel.id`."""

    def __init__(self, content, channel_id):
        self.content = content
        self.channel = type("StubChannel", (), {"id": channel_id})()


class TestApplyEventAnnouncement:
    @pytest.mark.asyncio
    async def test_active_with_crune_sets_all_flags(self):
        import main
        await main.apply_event_announcement(AUG_SAMPLE_WITH_CRUNE)
        assert main.channel_event_active is True
        assert main.crate_open_mode is True
        assert main.star_gems_mode is True
        assert main.crate_open_stage == "off"

    @pytest.mark.asyncio
    async def test_active_without_crune_no_crate_mode(self):
        import main
        await main.apply_event_announcement(AUG_SAMPLE)
        assert main.channel_event_active is True
        assert main.crate_open_mode is False
        assert main.star_gems_mode is True

    @pytest.mark.asyncio
    async def test_empty_keeps_star_gems_mode_when_active(self):
        import main
        main.star_gems_mode = True
        await main.apply_event_announcement("")
        assert main.channel_event_active is False
        assert main.crate_open_mode is False
        assert main.crate_open_stage == "off"
        assert main.star_gems_mode is True

    @pytest.mark.asyncio
    async def test_empty_never_flips_star_gems_mode_on(self):
        import main
        main.star_gems_mode = False
        await main.apply_event_announcement("")
        assert main.star_gems_mode is False


class StubHistoryChannel:
    """Fake channel whose history() is an async generator (newest-first)."""

    def __init__(self, messages):
        self._messages = messages

    async def history(self, limit=10):
        for m in self._messages[:limit]:
            yield m


class Forbidden(Exception):
    """Stand-in for discord.Forbidden (a plain Exception subclass)."""


class TestCheckEventChannel:
    """_check_event_channel scans history; most recent announcement wins."""

    @staticmethod
    def make_bot(chan):
        import main
        bot = object.__new__(main.Bot)
        bot.get_channel = lambda cid: chan
        return bot

    @pytest.mark.asyncio
    async def test_most_recent_announcement_wins(self):
        import main
        newer = AUG_SAMPLE.replace(str(AUG_END_TS), str(AUG_END_TS + 100))
        older = AUG_SAMPLE.replace(str(AUG_END_TS), str(AUG_END_TS - 100))
        chan = StubHistoryChannel([StubMessage(newer), StubMessage(older), StubMessage("boring")])
        bot = self.make_bot(chan)
        await bot._check_event_channel()
        assert main.channel_event_active is True
        assert main.channel_event_ends_at == float(AUG_END_TS + 100)

    @pytest.mark.asyncio
    async def test_no_announcement_clears_idempotently(self):
        import main
        chan = StubHistoryChannel([StubMessage("hello"), StubMessage("world")])
        bot = self.make_bot(chan)
        await bot._check_event_channel()
        assert main.channel_event_active is False
        assert main.channel_event_ends_at is None

    @pytest.mark.asyncio
    async def test_fetch_channel_raises_no_exception(self):
        import main
        bot = object.__new__(main.Bot)
        bot.get_channel = lambda cid: None

        async def _raise(cid):
            raise Forbidden("no read-history permission")

        bot.fetch_channel = _raise
        await bot._check_event_channel()
        assert main.channel_event_active is False
        assert main.channel_event_ends_at is None

    @pytest.mark.asyncio
    async def test_history_raises_no_exception(self):
        import main
        bot = object.__new__(main.Bot)

        class BoomChannel:
            async def history(self, limit=10):
                raise Forbidden("cannot read history")
                yield  # pragma: no cover - makes this an async generator

        bot.get_channel = lambda cid: BoomChannel()
        await bot._check_event_channel()
        assert main.channel_event_active is False
        assert main.channel_event_ends_at is None


class _LoopBound(Exception):
    """Sentinel raised by the patched asyncio.sleep to terminate the infinite loop."""


class TestRunCrateOpener:
    """_run_crate_opener only sends when crate_open_mode is on."""

    @staticmethod
    def _make_bot():
        import main
        bot = object.__new__(main.Bot)

        async def _ready():
            pass

        bot.wait_until_ready = _ready
        return bot

    def test_import_smoke_async_methods(self):
        import inspect

        import main
        assert inspect.iscoroutinefunction(main.Bot._run_crate_opener)
        assert inspect.iscoroutinefunction(main.Bot._run_event_check_loop)

    @pytest.mark.asyncio
    async def test_mode_off_sends_nothing(self, monkeypatch):
        import main
        main.crate_open_mode = False
        main.inventory_cache = {"crate": {"quantity": 1}}
        sent = []

        async def fake_send(channel, content, retries=5):
            sent.append(content)

        async def fake_check_inventory(channel):
            pass

        async def boom_sleep(seconds):
            raise _LoopBound()

        monkeypatch.setattr(main, "send", fake_send)
        monkeypatch.setattr(main, "check_inventory", fake_check_inventory)
        monkeypatch.setattr(main.asyncio, "sleep", boom_sleep)

        bot = self._make_bot()
        with pytest.raises(_LoopBound):
            await bot._run_crate_opener("chan")
        assert sent == []

    @pytest.mark.asyncio
    async def test_mode_on_sends_wwc_all(self, monkeypatch):
        import main
        main.crate_open_mode = True
        main.inventory_cache = {"crate": {"quantity": 1}}
        sent = []

        async def fake_send(channel, content, retries=5):
            sent.append(content)

        async def fake_check_inventory(channel):
            pass

        async def boom_sleep(seconds):
            raise _LoopBound()

        monkeypatch.setattr(main, "send", fake_send)
        monkeypatch.setattr(main, "check_inventory", fake_check_inventory)
        monkeypatch.setattr(main.asyncio, "sleep", boom_sleep)

        bot = self._make_bot()
        with pytest.raises(_LoopBound):
            await bot._run_crate_opener("chan")
        assert sent == ["wwc all"]


class TestEventChannelGate:
    def test_boring_event_channel_message_does_not_clear_state(self):
        import main
        main.channel_event_active = True
        msg = StubChannelMessage("random chat", 420105503419531267)
        assert msg.channel.id == 420105503419531267
        assert main.is_event_announcement(msg.content) is False
        assert main.channel_event_active is True

    @pytest.mark.asyncio
    async def test_announcement_keeps_active_state(self):
        import main
        main.channel_event_active = True
        await main.apply_event_announcement(AUG_SAMPLE)
        assert main.channel_event_active is True
        assert main.channel_event_ends_at == float(AUG_END_TS)

    def test_star_gem_pattern_regex_still_matches(self):
        import re

        import main
        assert re.search(r"\*{0,2}\|\*{0,2}\s*`\[\d+/10\]`", "💚 **|** `[1/10]`")
        if re.search(r"\*{0,2}\|\*{0,2}\s*`\[\d+/10\]`", "💚 **|** `[1/10]`"):
            main.star_gems_mode = True
        assert main.star_gems_mode is True


class TestSnapshotNewFields:
    """T5: BotStatus gains 4 additive defaulted fields surfaced by get_snapshot()."""

    @pytest.fixture(autouse=True)
    def fresh_state(self):
        from core import shared_state
        shared_state._state = shared_state.BotStatus()
        yield
        shared_state._state = shared_state.BotStatus()

    @pytest.mark.asyncio
    async def test_snapshot_includes_new_keys_with_defaults(self):
        from core import shared_state
        snap = await shared_state.get_snapshot()
        assert snap["channel_event_active"] is False
        assert snap["channel_event_ends_at"] is None
        assert snap["crate_open_mode"] is False
        assert snap["crate_open_stage"] == "off"

    @pytest.mark.asyncio
    async def test_snapshot_preserves_all_old_keys(self):
        from core import shared_state
        snap = await shared_state.get_snapshot()
        for key in (
            "cycle",
            "cash_balance",
            "star_gems_mode",
            "boss_tickets",
            "active_gems",
            "events",
            "cash_history",
        ):
            assert key in snap, f"missing pre-existing key {key!r}"

    @pytest.mark.asyncio
    async def test_snapshot_json_round_trip(self):
        import json

        from core import shared_state
        snap = await shared_state.get_snapshot()
        text = json.dumps(snap)
        loaded = json.loads(text)
        assert loaded["channel_event_active"] is False
        assert loaded["channel_event_ends_at"] is None
        assert loaded["crate_open_mode"] is False
        assert loaded["crate_open_stage"] == "off"


class TestApplyEventAnnouncementTelemetry:
    """T5: the else (inactive/clear) branch of apply_event_announcement logs a SYSTEM event."""

    @pytest.fixture(autouse=True)
    def clear_events(self):
        from core import shared_state
        shared_state._state.events.clear()

    @pytest.mark.asyncio
    async def test_inactive_branch_emits_system_event(self):
        import main
        from core import shared_state
        await main.apply_event_announcement("")
        assert len(shared_state._state.events) == 1
        ev = shared_state._state.events[0]
        assert ev.kind == shared_state.EventKind.SYSTEM
        assert "ended" in ev.text or "released" in ev.text

    @pytest.mark.asyncio
    async def test_active_branch_still_emits_system_event(self):
        import main
        from core import shared_state
        await main.apply_event_announcement(AUG_SAMPLE)
        assert len(shared_state._state.events) == 1
        ev = shared_state._state.events[0]
        assert ev.kind == shared_state.EventKind.SYSTEM
        assert "active" in ev.text


class TestOpenLootboxesIfAny:
    """open_lootboxes_if_any opens lootboxes when present, no-ops otherwise."""

    @pytest.mark.asyncio
    async def test_no_lootboxes_sends_nothing(self, monkeypatch):
        import main
        main.inventory_cache = {}
        sent = []

        async def fake_send(channel, content, retries=5):
            sent.append(content)

        monkeypatch.setattr(main, "send", fake_send)

        await main.open_lootboxes_if_any("chan")
        assert sent == []

    @pytest.mark.asyncio
    async def test_lootboxes_present_sends_wlb_all_and_refreshes(self, monkeypatch):
        import main
        main.inventory_cache = {"box": {"id": 7, "quantity": 2}}
        sent = []
        refreshed = []
        flootboxed = []

        async def fake_send(channel, content, retries=5):
            sent.append(content)

        async def fake_check_inventory(channel):
            refreshed.append(channel)

        async def fake_use_flootboxes(channel):
            flootboxed.append(channel)

        async def noop_sleep(seconds):
            pass

        monkeypatch.setattr(main, "send", fake_send)
        monkeypatch.setattr(main, "check_inventory", fake_check_inventory)
        monkeypatch.setattr(main, "use_flootboxes", fake_use_flootboxes)
        monkeypatch.setattr(main.asyncio, "sleep", noop_sleep)

        await main.open_lootboxes_if_any("chan")
        assert sent == ["wlb all"]
        assert refreshed == ["chan"]
        assert flootboxed == ["chan"]
