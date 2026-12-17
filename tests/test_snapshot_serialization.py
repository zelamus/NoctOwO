"""Tests for snapshot serialisation via to_dict / _walk (T5)."""

import collections
import dataclasses
import datetime
import time

import pytest

from core import shared_state
from core.shared_state import BotStatus, Event, EventKind, EventPriority


class TestSnapshotSerialization:
    def test_set_becomes_sorted_list(self):
        """active_gems (a set) becomes a sorted list."""
        bs = BotStatus(active_gems={"gem3", "gem1", "gem2"})
        snap = shared_state._walk(dataclasses.asdict(bs))
        assert snap["active_gems"] == ["gem1", "gem2", "gem3"]

    def test_deque_becomes_list_of_dicts(self):
        """cash_history deque becomes list of {ts, balance} dicts."""
        bs = BotStatus(
            cash_history=collections.deque(
                [{"ts": 1000.0, "balance": 500}, {"ts": 1001.0, "balance": 600}, {"ts": 1002.0, "balance": 700}],
                maxlen=288,
            )
        )
        snap = shared_state._walk(dataclasses.asdict(bs))
        history = snap["cash_history"]
        assert isinstance(history, list)
        assert len(history) == 3
        assert history[0] == {"ts": 1000.0, "balance": 500}
        assert history[1] == {"ts": 1001.0, "balance": 600}
        assert history[2] == {"ts": 1002.0, "balance": 700}

    def test_nested_dataclass_becomes_dict(self):
        """Event dataclass instances become plain dicts."""
        bs = BotStatus(
            events=[
                Event(
                    kind=EventKind.CASH,
                    priority=EventPriority.OK,
                    ts=1000.0,
                    text="💰 test",
                    meta={"bal": 100},
                )
            ]
        )
        snap = shared_state._walk(dataclasses.asdict(bs))
        events = snap["events"]
        assert isinstance(events, list)
        assert len(events) == 1
        ev = events[0]
        assert ev["kind"] == "cash"
        assert ev["priority"] == "ok"
        assert ev["ts"] == 1000.0
        assert ev["text"] == "💰 test"
        assert ev["meta"] == {"bal": 100}

    def test_bytes_becomes_str(self):
        """bytes fields are decoded as UTF-8 with replacement."""
        bs = BotStatus(inventory_summary={"key": {"id": b"hello"}})
        snap = shared_state._walk(dataclasses.asdict(bs))
        assert snap["inventory_summary"]["key"]["id"] == "hello"

    def test_datetime_becomes_isoformat(self):
        """datetime fields become ISO 8601 strings."""
        dt = datetime.datetime(2026, 7, 19, 12, 30, 0)
        result = shared_state._walk(dt)
        assert result == "2026-07-19T12:30:00"

    def test_full_snapshot_shape(self):
        """A populated snapshot has the expected wire-format keys and types."""
        now = time.time()
        bs = BotStatus(
            cycle=42,
            started_at=now,
            cash_balance=123456,
            events=[
                Event(EventKind.CASH, EventPriority.OK, now, "\U0001f4b0 test", {"bal": 123456}),
                Event(EventKind.SYSTEM, EventPriority.INFO, now, "\U0001f7e2 online"),
            ],
            cash_history=collections.deque([{"ts": now, "balance": 123456}], maxlen=288),
        )
        snap = shared_state._walk(dataclasses.asdict(bs))

        assert snap["cycle"] == 42
        assert snap["cash_balance"] == 123456

        assert len(snap["events"]) == 2
        assert snap["events"][0]["kind"] == "cash"
        assert snap["events"][1]["kind"] == "system"

        assert len(snap["cash_history"]) == 1
        assert snap["cash_history"][0]["balance"] == 123456

    @pytest.mark.asyncio
    async def test_autohunt_remaining_counts_down_from_deadline(self):
        """autohunt_remaining in the snapshot is seconds until the deadline."""
        try:
            await shared_state.update(
                autohunt_running=True,
                autohunt_remaining=9999.0,
                autohunt_deadline=time.time() + 120,
            )
            snap = await shared_state.get_snapshot()
            assert 0 < snap["autohunt_remaining"] <= 120

            await shared_state.update(autohunt_deadline=time.time() - 5)
            snap = await shared_state.get_snapshot()
            assert snap["autohunt_remaining"] == 0.0
        finally:
            await shared_state.update(
                autohunt_running=False,
                autohunt_remaining=0.0,
                autohunt_deadline=None,
            )

    @pytest.mark.asyncio
    async def test_new_dashboard_fields_serialize_into_snapshot(self):
        state = shared_state.get_state_sync()
        saved = {
            "checklist_items": state.checklist_items,
            "quest_rows": state.quest_rows,
            "channel_name": state.channel_name,
            "autohunt_return_at": state.autohunt_return_at,
            "topgg_captcha_pending": state.topgg_captcha_pending,
            "topgg_captcha_provider": state.topgg_captcha_provider,
            "topgg_captcha_detected_at": state.topgg_captcha_detected_at,
            "topgg_captcha_sitekey": state.topgg_captcha_sitekey,
        }
        state.checklist_items = [
            {"text": "hunt 30", "done": False, "progress": 10, "target": 30}
        ]
        state.quest_rows = [
            {"text": "win 5 battles", "done": False, "progress": 2, "target": 5}
        ]
        state.channel_name = "general"
        state.autohunt_return_at = 123.0
        state.topgg_captcha_pending = True
        state.topgg_captcha_provider = "hcaptcha"
        state.topgg_captcha_detected_at = 111.0
        state.topgg_captcha_sitekey = "key-1"
        try:
            snap = await shared_state.get_snapshot()
            assert snap["checklist_items"] == [
                {"text": "hunt 30", "done": False, "progress": 10, "target": 30}
            ]
            assert snap["quest_rows"] == [
                {"text": "win 5 battles", "done": False, "progress": 2, "target": 5}
            ]
            assert snap["channel_name"] == "general"
            assert snap["autohunt_return_at"] == 123.0
            assert snap["topgg_captcha_pending"] is True
            assert snap["topgg_captcha_provider"] == "hcaptcha"
            assert snap["topgg_captcha_detected_at"] == 111.0
            assert snap["topgg_captcha_sitekey"] == "key-1"
        finally:
            for field_name, field_value in saved.items():
                setattr(state, field_name, field_value)
