"""tests/test_schedule.py - timetable data, supervisor decisions and the page.

No real process, no network and no real sleep.  Every file lives under
``tmp_path``.
"""

from __future__ import annotations

import json
from datetime import datetime

import pytest
from aiohttp.test_utils import make_mocked_request

import webui.schedule as page
from cogs import accounts as supervisor
from cogs import schedule
from cogs.accounts import Accounts
from core import account

TOKEN = "A" * 60
MONDAY = 7


class _Dashboard:
    """Stub dashboard: an optional bot and the gate passthrough."""

    def __init__(self, bot=None) -> None:
        self.bot = bot

    def guard(self, handler):
        return handler


class _JsonRequest:
    """Minimal request with a JSON body."""

    def __init__(self, payload) -> None:
        self._payload = payload
        self.match_info: dict = {}

    async def json(self):
        return self._payload


def _profile(name: str = "alpha", **values) -> account.Profile:
    data = dict(
        name=name,
        token=TOKEN,
        channel_id=111,
        dashboard_port=8181,
        proxy="",
        enabled=True,
        note="",
    )
    data.update(values)
    return account.Profile(**data)


def _week(**values) -> schedule.Week:
    week = schedule.blank("#2F9E8F")
    week.enabled = True
    for key, value in values.items():
        setattr(week, key, value)
    return week


def _at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, MONDAY + day, hour, minute)


@pytest.fixture
def store(tmp_path, monkeypatch):
    target = tmp_path / "schedule.json"
    monkeypatch.setattr(schedule, "paths", lambda: target)
    return target


@pytest.fixture
def profiles(tmp_path, monkeypatch):
    target = tmp_path / "accounts.json"
    monkeypatch.setattr(account, "paths", lambda: target)
    account.save([_profile()], target)
    return target


@pytest.fixture
def quiet_events(monkeypatch):
    async def fake_event(*args, **kwargs):
        return None

    monkeypatch.setattr(supervisor.shared_state, "add_event", fake_event)




def test_blank_week_starts_off():
    week = schedule.blank()

    assert week.enabled is False
    assert week.days == [True] * 7
    assert schedule.weekly_hours(week) == 0


def test_is_active_uses_the_day_and_the_hour():
    week = _week()
    week.hours[0][9] = True

    assert schedule.is_active(week, _at(0, 9, 30)) is True
    assert schedule.is_active(week, _at(0, 10, 0)) is False
    assert schedule.is_active(week, _at(1, 9, 30)) is False


def test_day_switch_blocks_every_hour():
    week = _week()
    week.hours[0][9] = True
    week.days[0] = False

    assert schedule.is_active(week, _at(0, 9, 30)) is False
    assert schedule.weekly_hours(week) == 0


def test_hour_blocks_merges_adjacent_hours():
    row = [False] * 24
    for hour in (9, 10, 11, 15, 16, 23):
        row[hour] = True

    assert schedule.hour_blocks(row) == [(9, 12), (15, 17), (23, 24)]


def test_next_change_finds_a_start_and_a_stop():
    week = _week()
    week.hours[0][9] = True
    week.hours[0][10] = True

    start = schedule.next_change(week, _at(0, 7, 30))
    stop = schedule.next_change(week, _at(0, 9, 30))

    assert start is not None
    assert start[0] == _at(0, 9)
    assert start[1] is True
    assert stop is not None
    assert stop[0] == _at(0, 11)
    assert stop[1] is False


def test_next_change_returns_none_without_hours():
    assert schedule.next_change(_week(), _at(0, 8)) is None


def test_weekly_hours_skips_a_closed_day():
    week = _week()
    week.hours[0][9] = True
    week.hours[1][9] = True
    week.days[1] = False

    assert schedule.weekly_hours(week) == 1




def test_save_then_load_round_trips(tmp_path):
    target = tmp_path / "schedule.json"
    week = _week(color="#4B8B56")
    week.hours[2][8] = True
    week.days[4] = False

    schedule.save({"beta": week, "alpha": _week()}, target)
    loaded = schedule.load(target)

    assert list(loaded) == ["alpha", "beta"]
    assert loaded["beta"].color == "#4B8B56"
    assert loaded["beta"].hours[2][8] is True
    assert loaded["beta"].days[4] is False
    assert sorted(item.name for item in tmp_path.iterdir()) == ["schedule.json"]


def test_load_returns_empty_for_a_missing_file(tmp_path):
    assert schedule.load(tmp_path / "missing.json") == {}


def test_load_returns_empty_for_bad_json(tmp_path):
    target = tmp_path / "schedule.json"
    target.write_text("{not json", encoding="utf-8")

    assert schedule.load(target) == {}


def test_load_skips_a_malformed_entry(tmp_path):
    target = tmp_path / "schedule.json"
    target.write_text(
        json.dumps({
            "accounts": {
                "good": {
                    "enabled": True,
                    "color": "#2F9E8F",
                    "days": [True] * 7,
                    "hours": [[False] * 24 for _ in range(7)],
                },
                "short": {"enabled": True, "days": [True], "hours": []},
                "junk": "not an object",
            }
        }),
        encoding="utf-8",
    )

    loaded = schedule.load(target)

    assert list(loaded) == ["good"]




def test_week_from_payload_merges_a_partial_body():
    base = _week()
    base.hours[0][9] = True

    week, error = schedule.week_from_payload({"enabled": False}, base)

    assert error == ""
    assert week is not None
    assert week.enabled is False
    assert week.hours[0][9] is True


@pytest.mark.parametrize("payload", [
    {"days": [True] * 6},
    {"hours": [[False] * 24 for _ in range(6)]},
    {"hours": [[False] * 23] * 7},
    {"enabled": "maybe"},
    {"color": "green"},
])
def test_week_from_payload_rejects_a_bad_shape(payload):
    week, error = schedule.week_from_payload(payload, schedule.blank())

    assert week is None
    assert error


def test_week_from_payload_accepts_a_full_week():
    payload = {
        "enabled": True,
        "color": "#A85454",
        "days": [True] * 7,
        "hours": [[False] * 24 for _ in range(7)],
    }

    week, error = schedule.week_from_payload(payload)

    assert error == ""
    assert week is not None
    assert week.enabled is True
    assert week.color == "#A85454"




def test_decision_starts_inside_a_window():
    week = _week()
    week.hours[0][9] = True

    action = schedule.decision(
        week, _at(0, 9, 10), running=False, enabled=True
    )

    assert action == "start"


def test_decision_waits_for_the_restart_delay():
    week = _week()
    week.hours[0][9] = True

    action = schedule.decision(
        week,
        _at(0, 9, 10),
        running=False,
        enabled=True,
        last_attempt=100.0,
        now_ts=120.0,
        cooldown_secs=300.0,
    )

    assert action == "wait"


def test_decision_stops_outside_a_window_in_full_mode():
    week = _week()
    week.hours[0][9] = True

    assert schedule.decision(
        week, _at(0, 12), running=True, enabled=True, mode="full"
    ) == "stop"
    assert schedule.decision(
        week, _at(0, 12), running=True, enabled=True, mode="start_only"
    ) == "none"


def test_decision_does_nothing_when_the_schedule_is_off():
    week = _week()
    week.hours[0][9] = True

    assert schedule.decision(
        week, _at(0, 9, 30), running=False, enabled=False
    ) == "none"
    assert schedule.decision(
        None, _at(0, 9, 30), running=True, enabled=True
    ) == "none"


def test_is_manager_uses_the_child_marker(monkeypatch):
    monkeypatch.delenv("OWO_ACCOUNT_NAME", raising=False)
    assert schedule.is_manager() is True
    monkeypatch.setenv("OWO_ACCOUNT_NAME", "alpha")
    assert schedule.is_manager() is False


def test_color_for_is_stable():
    assert schedule.color_for("alpha") == schedule.color_for("alpha")
    assert schedule.color_for("alpha").startswith("#")
    assert schedule.is_color(schedule.color_for("alpha")) is True
    assert schedule.is_color("green") is False


def test_valid_timezone_accepts_empty_and_a_known_name():
    assert schedule.valid_timezone("") is True
    assert schedule.valid_timezone("Europe/Amsterdam") is True
    assert schedule.valid_timezone("Not/AZone") is False




def _fake_config(**values):
    table = {
        "schedule.enabled": True,
        "schedule.mode": "full",
        "schedule.restart_delay_secs": 300,
    }
    table.update(values)

    def fake_get(path, default=None):
        return table.get(path, default)

    return fake_get


@pytest.mark.asyncio
async def test_check_schedule_starts_an_account_inside_a_window(
    store, profiles, quiet_events, monkeypatch
):
    week = _week()
    week.hours[0][9] = True
    schedule.save({"alpha": week}, store)
    monkeypatch.setattr(supervisor.schedule, "is_manager", lambda: True)
    monkeypatch.setattr(supervisor.config, "get", _fake_config())
    started = []
    cog = Accounts(bot=object())
    monkeypatch.setattr(
        cog, "start", lambda name: started.append(name) or {"ok": True, "pid": 7}
    )

    actions = await cog.check_schedule(now=_at(0, 9, 5))

    assert started == ["alpha"]
    assert actions == [{"account": "alpha", "action": "started"}]


@pytest.mark.asyncio
async def test_check_schedule_stops_outside_a_window(
    store, profiles, quiet_events, monkeypatch
):
    week = _week()
    week.hours[0][9] = True
    schedule.save({"alpha": week}, store)
    monkeypatch.setattr(supervisor.schedule, "is_manager", lambda: True)
    monkeypatch.setattr(supervisor.config, "get", _fake_config())
    stopped = []
    cog = Accounts(bot=object())
    monkeypatch.setattr(
        cog,
        "status",
        lambda: [{"name": "alpha", "running": True, "pid": 7}],
    )
    monkeypatch.setattr(cog, "stop", lambda name: stopped.append(name) or {"ok": True})

    actions = await cog.check_schedule(now=_at(0, 12))

    assert stopped == ["alpha"]
    assert actions == [{"account": "alpha", "action": "stopped"}]


@pytest.mark.asyncio
async def test_check_schedule_start_only_keeps_a_running_account(
    store, profiles, quiet_events, monkeypatch
):
    week = _week()
    week.hours[0][9] = True
    schedule.save({"alpha": week}, store)
    monkeypatch.setattr(supervisor.schedule, "is_manager", lambda: True)
    monkeypatch.setattr(
        supervisor.config, "get", _fake_config(**{"schedule.mode": "start_only"})
    )
    stopped = []
    cog = Accounts(bot=object())
    monkeypatch.setattr(
        cog,
        "status",
        lambda: [{"name": "alpha", "running": True, "pid": 7}],
    )
    monkeypatch.setattr(cog, "stop", lambda name: stopped.append(name) or {"ok": True})

    actions = await cog.check_schedule(now=_at(0, 12))

    assert stopped == []
    assert actions == []


@pytest.mark.asyncio
async def test_check_schedule_does_nothing_when_disabled(
    store, profiles, quiet_events, monkeypatch
):
    week = _week()
    week.hours[0][9] = True
    schedule.save({"alpha": week}, store)
    monkeypatch.setattr(supervisor.schedule, "is_manager", lambda: True)
    monkeypatch.setattr(
        supervisor.config, "get", _fake_config(**{"schedule.enabled": False})
    )
    started = []
    cog = Accounts(bot=object())
    monkeypatch.setattr(cog, "start", started.append)

    assert await cog.check_schedule(now=_at(0, 9, 5)) == []
    assert started == []


@pytest.mark.asyncio
async def test_check_schedule_skips_an_unscheduled_account(
    store, profiles, quiet_events, monkeypatch
):
    monkeypatch.setattr(supervisor.schedule, "is_manager", lambda: True)
    monkeypatch.setattr(supervisor.config, "get", _fake_config())
    started = []
    cog = Accounts(bot=object())
    monkeypatch.setattr(cog, "start", started.append)

    assert await cog.check_schedule(now=_at(0, 9, 5)) == []
    assert started == []




def test_register_adds_page_and_guarded_routes(monkeypatch):
    monkeypatch.setattr(page.webui, "_PAGES", {})
    routes = []

    class Router:
        def add_get(self, path, handler):
            routes.append(("GET", path))

        def add_post(self, path, handler):
            routes.append(("POST", path))

    class App:
        router = Router()

    page.register(App(), _Dashboard())

    registered = page.webui.pages(admin_open=True)
    assert [item.slug for item in registered] == ["schedule"]
    assert registered[0].order == 86
    assert registered[0].nav == "Schedule"
    assert ("GET", "/api/schedule") in routes
    assert ("POST", "/api/schedule/week") in routes
    assert ("POST", "/api/schedule/settings") not in routes


@pytest.mark.asyncio
async def test_state_lists_accounts_without_a_token(
    store, profiles, monkeypatch
):
    week = _week()
    week.hours[0][9] = True
    schedule.save({"alpha": week}, store)
    monkeypatch.setattr(page, "_settings", lambda: {
        "enabled": True, "mode": "full", "timezone": ""
    })
    monkeypatch.setattr(page.schedule, "is_manager", lambda: True)
    request = make_mocked_request("GET", "/api/schedule")

    response = await page.handle_state(request, _Dashboard())

    assert response.status == 200
    assert TOKEN not in response.text
    data = json.loads(response.text)
    assert data["accounts"][0]["name"] == "alpha"
    assert data["accounts"][0]["color"] == "#2F9E8F"
    assert data["accounts"][0]["hours"][0][9] is True


@pytest.mark.asyncio
async def test_week_route_rejects_an_unknown_account(store, profiles):
    request = _JsonRequest({"account": "ghost"})

    response = await page.handle_week(request, _Dashboard())

    assert response.status == 404


@pytest.mark.asyncio
async def test_week_route_saves_the_grid(store, profiles):
    rows = [[False] * 24 for _ in range(7)]
    rows[0][9] = True
    request = _JsonRequest({
        "account": "alpha",
        "enabled": True,
        "days": [True] * 7,
        "hours": rows,
    })

    response = await page.handle_week(request, _Dashboard())

    assert response.status == 200
    loaded = schedule.load(store)
    assert loaded["alpha"].enabled is True
    assert loaded["alpha"].hours[0][9] is True
    assert loaded["alpha"].color


def test_page_links_to_schedule_settings_without_old_controls():
    assert 'href="/config?section=Schedule"' in page._BODY
    for old_id in ("sc-enabled", "sc-mode", "sc-tz", "sc-note", "sc-save-btn"):
        assert old_id not in page._BODY
        assert old_id not in page._SCRIPT
    assert "/api/schedule/settings" not in page._SCRIPT
    assert not hasattr(page, "handle_settings")


def test_script_uses_text_content_for_account_names():
    assert "textContent" in page._SCRIPT
    assert "innerHTML" not in page._SCRIPT
    assert "api('/api/schedule" in page._SCRIPT
    assert "pointerdown" in page._SCRIPT


def test_toggle_toast_waits_for_save_success():
    assert "toggleToasts.set(name" in page._SCRIPT
    assert "toggleToasts.get(name)" in page._SCRIPT
    toggle_body = page._SCRIPT.split(
        "function toggleAccount(name, checked){", 1
    )[1].split("function toggleDay", 1)[0]
    assert "toast(" not in toggle_body


def test_save_indicator_is_per_account():
    assert "failedAccounts" in page._SCRIPT
    assert "refreshSaveIndicator" in page._SCRIPT
    assert "saveFailed" not in page._SCRIPT


def test_ctrl_z_allows_a_checkbox_focus():
    assert "type === 'checkbox'" in page._SCRIPT
    assert "isCheckbox" in page._SCRIPT


def test_mobile_blocks_and_touch_paint():
    assert "@media (pointer:coarse)" in page._BODY
    assert "min-height:44px" in page._BODY
    assert "moved <= 8" in page._SCRIPT
