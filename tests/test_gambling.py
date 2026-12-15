"""Tests for P10: the gambling risk engine and its page."""

import json
import logging
import sys
import types
from unittest import mock

import pytest

import webui
import webui.gambling as page
from cogs.gambling import (
    OWO_BOT_ID,
    Gambling,
    blackjack_action,
    blackjack_actions,
    blackjack_total,
    choose_blackjack_action,
    next_bet,
    parse_result,
    stop_reason,
)
from core import config, shared_state

RISK = {
    "strategy": "flat",
    "base_bet": 100,
    "max_bet": 1000,
    "martingale_multiplier": 2.0,
    "stop_loss": 500,
    "take_profit": 1000,
    "daily_loss_limit": 2000,
}


class FakeRequest:
    """Minimal aiohttp request for a direct handler call."""

    def __init__(self, payload):
        self.payload = payload

    async def json(self):
        return self.payload


@pytest.fixture
def settings(monkeypatch):
    """Patch config.get with an in-memory map."""
    values = {
        "gambling.enabled": True,
        "gambling.dry_run": True,
        "gambling.game": "coinflip",
        "gambling.strategy": "flat",
        "gambling.base_bet": 100,
        "gambling.max_bet": 1000,
        "gambling.martingale_multiplier": 2.0,
        "gambling.stop_loss": 5000,
        "gambling.take_profit": 10000,
        "gambling.daily_loss_limit": 20000,
        "gambling.cooldown_secs": 120,
        "general.channel_id": 123,
    }

    def fake_get(path, default=None):
        return values.get(path, default)

    monkeypatch.setattr(config, "get", fake_get)
    return values


@pytest.fixture
def fake_main(monkeypatch):
    """Install a fake main module with an AsyncMock send."""
    module = types.ModuleType("main")
    module.CAPTCHA_HOLD = False
    module.RUN_PAUSED = False
    module.send = mock.AsyncMock()
    monkeypatch.setitem(sys.modules, "main", module)
    return module


@pytest.fixture(autouse=True)
def reset_instance(monkeypatch):
    """Keep the module-level cog pointer from leaking between tests."""
    import cogs.gambling as module

    monkeypatch.setattr(module, "_instance", None)


@pytest.fixture(autouse=True)
def clean_events():
    shared_state._state.events.clear()
    shared_state._state.activity_log.clear()
    yield
    shared_state._state.events.clear()
    shared_state._state.activity_log.clear()


@pytest.fixture
def cog():
    return Gambling(bot=None)




def test_flat_bet_ignores_the_streak():
    state = {"base_bet": 100, "streak": -4, "session_net": -300, "day_net": -300}

    assert next_bet(state, RISK) == 100


def test_flat_bet_is_capped_at_max_bet():
    state = {"base_bet": 5000, "streak": 0, "session_net": 0, "day_net": 0}
    risk = dict(RISK, max_bet=1000)

    assert next_bet(state, risk) == 1000


def test_martingale_doubles_per_loss_and_resets_on_a_win(settings, cog):
    settings["gambling.strategy"] = "martingale"
    settings["gambling.max_bet"] = 100000

    assert next_bet(cog.state(), cog.settings()) == 100

    cog.record_result("loss", 100)
    assert next_bet(cog.state(), cog.settings()) == 200

    cog.record_result("loss", 200)
    assert next_bet(cog.state(), cog.settings()) == 400

    cog.record_result("win", 400)
    assert next_bet(cog.state(), cog.settings()) == 100


def test_martingale_respects_the_max_bet_cap():
    state = {"base_bet": 100, "streak": -5, "session_net": 0, "day_net": 0}
    risk = dict(RISK, strategy="martingale", max_bet=1000)

    assert next_bet(state, risk) == 1000


def test_bet_is_zero_when_a_stop_rule_fires():
    state = {"base_bet": 100, "streak": 0, "session_net": -500, "day_net": 0}

    assert next_bet(state, RISK) == 0




def test_stop_loss_fires():
    state = {"base_bet": 100, "streak": 0, "session_net": -500, "day_net": 0}

    assert stop_reason(state, RISK) == "session stop loss reached"


def test_take_profit_fires():
    state = {"base_bet": 100, "streak": 0, "session_net": 1000, "day_net": 0}

    assert stop_reason(state, RISK) == "take profit reached"


def test_daily_loss_limit_fires():
    state = {"base_bet": 100, "streak": 0, "session_net": 0, "day_net": -2000}

    assert stop_reason(state, RISK) == "daily loss limit reached"


def test_no_stop_rule_between_the_limits():
    state = {"base_bet": 100, "streak": 0, "session_net": -499, "day_net": -1999}

    assert stop_reason(state, RISK) is None


def test_a_zero_limit_disables_that_rule():
    state = {"base_bet": 100, "streak": 0, "session_net": 0, "day_net": 0}
    risk = dict(RISK, stop_loss=0, take_profit=0, daily_loss_limit=0)

    assert stop_reason(state, risk) is None




def test_blackjack_doubles_eleven_against_six():
    assert blackjack_action(11, 6) == "double"


def test_blackjack_doubles_eleven_against_an_ace():
    """The S17 chart doubles 11 against every upcard, the ace included."""
    assert blackjack_action(11, 11) == "double"


@pytest.mark.asyncio
async def test_listener_feeds_an_owo_reply_to_the_ledger(settings, cog, monkeypatch):
    """A pending bet plus an OwO message must reach observe_reply."""
    seen = []
    monkeypatch.setattr(
        cog, "observe_reply", lambda text, game=None: seen.append(text)
    )
    cog._record_bet(100)
    message = types.SimpleNamespace(
        author=types.SimpleNamespace(id=OWO_BOT_ID),
        content="you won 200 cowoncy",
    )
    await cog.on_message(message)
    assert seen == ["you won 200 cowoncy"]


@pytest.mark.asyncio
async def test_listener_ignores_another_author(settings, cog, monkeypatch):
    seen = []
    monkeypatch.setattr(
        cog, "observe_reply", lambda text, game=None: seen.append(text)
    )
    cog._record_bet(100)
    message = types.SimpleNamespace(
        author=types.SimpleNamespace(id=1), content="you won 200 cowoncy"
    )
    await cog.on_message(message)
    assert seen == []


@pytest.mark.asyncio
async def test_listener_ignores_a_message_with_no_pending_bet(
    settings, cog, monkeypatch
):
    seen = []
    monkeypatch.setattr(
        cog, "observe_reply", lambda text, game=None: seen.append(text)
    )
    message = types.SimpleNamespace(
        author=types.SimpleNamespace(id=OWO_BOT_ID),
        content="you won 200 cowoncy",
    )
    await cog.on_message(message)
    assert seen == []


def test_day_net_resets_on_a_new_utc_day(settings, cog, monkeypatch):
    """The daily loss limit must clear when the UTC date changes."""
    import cogs.gambling as gambling_module

    cog.record_result("loss", 500)
    assert cog.state()["day_net"] == -500
    monkeypatch.setattr(
        gambling_module, "_utc_day", lambda now=None: "2999-01-01"
    )
    assert cog.state()["day_net"] == 0


def test_blackjack_hits_hard_sixteen_against_ten():
    assert blackjack_action(16, 10) == "hit"


def test_blackjack_hits_soft_eighteen_against_nine():
    assert blackjack_action(18, 9, soft=True) == "hit"


def test_blackjack_splits_a_pair_of_eights():
    assert blackjack_action(16, 10, pair=8) == "split"


def test_blackjack_accepts_a_pair_as_a_tuple():
    assert blackjack_action((8, 8), 10) == "split"


def test_blackjack_stands_on_sixteen_against_six():
    assert blackjack_action(16, 6) == "stand"


def test_blackjack_stands_on_seventeen():
    assert blackjack_action(17, 11) == "stand"


def test_blackjack_hits_twelve_against_two():
    assert blackjack_action(12, 2) == "hit"




def test_parse_result_reads_a_win():
    parsed = parse_result("You won 250 cowoncy", "coinflip")

    assert parsed == {"outcome": "win", "amount": 250}


def test_parse_result_reads_a_loss_with_bold_and_commas():
    parsed = parse_result("**You lost** 1,000 cowoncy", "blackjack")

    assert parsed == {"outcome": "loss", "amount": 1000}


def test_parse_result_reads_a_push():
    parsed = parse_result("Push. Your bet comes back.", "blackjack")

    assert parsed == {"outcome": "push", "amount": 0}


def test_parse_result_returns_none_without_a_result():
    assert parse_result("You are on a hunt", "coinflip") is None
    assert parse_result("", "slots") is None
    assert parse_result(None, "slots") is None




@pytest.mark.asyncio
async def test_disabled_tick_sends_nothing(settings, fake_main, cog):
    settings["gambling.enabled"] = False

    await cog.tick(mock.sentinel.channel)

    assert cog._task is None
    fake_main.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_listener_records_a_manual_bet_while_disabled(
    settings, cog, monkeypatch
):
    """A bet from the page must record its reply even with the loop off."""
    settings["gambling.enabled"] = False
    seen = []
    monkeypatch.setattr(
        cog, "observe_reply", lambda text, game=None: seen.append(text)
    )
    cog._record_bet(100)
    message = types.SimpleNamespace(
        author=types.SimpleNamespace(id=OWO_BOT_ID),
        content="you won 200 cowoncy",
    )

    await cog.on_message(message)

    assert seen == ["you won 200 cowoncy"]


@pytest.mark.asyncio
async def test_pause_and_captcha_block_the_tick(settings, fake_main, cog):
    fake_main.RUN_PAUSED = True
    await cog.tick(mock.sentinel.channel)
    assert cog._task is None

    fake_main.RUN_PAUSED = False
    fake_main.CAPTCHA_HOLD = True
    await cog.tick(mock.sentinel.channel)

    assert cog._task is None
    fake_main.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_dry_run_does_not_send(settings, fake_main, cog, caplog):
    with caplog.at_level(logging.INFO, logger="cogs.gambling"):
        result = await cog.run_once(mock.sentinel.channel, dry_run=True)

    fake_main.send.assert_not_awaited()
    assert result["command"] == "w coinflip 100"
    assert result["sent"] is False
    assert cog.ledger()["bets"] == 0
    assert "[gambling] would send: w coinflip 100" in caplog.text
    assert any(
        "would send: w coinflip 100" in event.text
        for event in shared_state._state.events
    )


@pytest.mark.asyncio
async def test_live_run_sends_the_command_and_counts_the_bet(
    settings, fake_main, cog
):
    channel = mock.sentinel.channel

    result = await cog.run_once(channel, dry_run=False)

    fake_main.send.assert_awaited_once_with(channel, "w coinflip 100")
    assert result["sent"] is True
    assert cog.ledger()["bets"] == 1


@pytest.mark.asyncio
async def test_a_stop_rule_sends_nothing(settings, fake_main, cog):
    cog.record_result("loss", 5000)

    result = await cog.run_once(mock.sentinel.channel, dry_run=False)

    fake_main.send.assert_not_awaited()
    assert result["stop_reason"] == "session stop loss reached"
    assert result["bet"] == 0


@pytest.mark.asyncio
async def test_send_failure_is_logged(settings, fake_main, cog, caplog):
    fake_main.send.side_effect = RuntimeError("network down")

    with caplog.at_level(logging.ERROR, logger="cogs.gambling"):
        result = await cog.run_once(mock.sentinel.channel, dry_run=False)

    assert result["sent"] is False
    assert cog.ledger()["bets"] == 0
    assert "send failed" in caplog.text


def test_record_result_updates_the_ledger(cog):
    cog.record_result("win", 150)
    cog.record_result("loss", 50)
    cog.record_result("push", 0)

    ledger = cog.ledger()

    assert ledger["bets"] == 3
    assert ledger["wins"] == 1
    assert ledger["losses"] == 1
    assert ledger["pushes"] == 1
    assert ledger["net"] == 100
    assert ledger["session_net"] == 100
    assert ledger["day_net"] == 100
    assert ledger["best_streak"] == 1
    assert ledger["worst_streak"] == -1


def test_reset_session_keeps_the_day_counters(cog):
    cog.record_result("loss", 300)

    ledger = cog.reset_session()

    assert ledger["bets"] == 0
    assert ledger["losses"] == 0
    assert ledger["session_net"] == 0
    assert ledger["day_net"] == -300
    assert ledger["net"] == -300
    assert cog.state()["streak"] == 0


def test_observe_reply_records_a_parsed_result(settings, cog):
    parsed = cog.observe_reply("You won 95 cowoncy", "coinflip")

    assert parsed == {"outcome": "win", "amount": 95}
    assert cog.ledger()["wins"] == 1
    assert cog.observe_reply("nothing here") is None




@pytest.mark.asyncio
async def test_state_route_reads_the_cog(settings, cog):
    response = await page.handle_state(FakeRequest({}))
    data = json.loads(response.text)

    assert response.status == 200
    assert data["enabled"] is True
    assert data["game"] == "coinflip"
    assert data["next_bet"] == 100
    assert data["stop_reason"] is None
    assert data["ledger"]["bets"] == 0


@pytest.mark.asyncio
async def test_state_route_survives_a_stub_bot(settings, monkeypatch):
    monkeypatch.setattr(page, "get_instance", lambda: None)

    response = await page.handle_state(FakeRequest({}), dashboard=None)
    data = json.loads(response.text)

    assert response.status == 200
    assert data["ledger"]["bets"] == 0
    assert data["next_bet"] == 100


def test_page_links_to_gambling_settings_without_old_controls():
    assert 'href="/config?section=Gambling"' in page._BODY
    for old_id in (
        "gb-enabled", "gb-dry", "gb-game", "gb-strategy", "gb-save",
    ):
        assert old_id not in page._BODY
        assert old_id not in page._SCRIPT
    assert "/api/gambling/toggle" not in page._SCRIPT
    assert not hasattr(page, "handle_toggle")


@pytest.mark.asyncio
async def test_run_route_returns_cog_not_loaded(settings, monkeypatch):
    monkeypatch.setattr(page, "get_instance", lambda: None)

    response = await page.handle_run(FakeRequest({"dry_run": True}))

    assert response.status == 503
    assert json.loads(response.text)["ok"] is False


@pytest.mark.asyncio
async def test_run_route_returns_the_result(settings, fake_main, cog):
    response = await page.handle_run(FakeRequest({"dry_run": True}))
    data = json.loads(response.text)

    assert response.status == 200
    assert data["result"]["command"] == "w coinflip 100"
    fake_main.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_request_cannot_turn_dry_run_off(settings, fake_main, cog):
    """A body may add safety, never remove it."""
    settings["gambling.dry_run"] = True

    response = await page.handle_run(FakeRequest({"dry_run": False}))
    data = json.loads(response.text)

    assert response.status == 200
    assert data["result"]["dry_run"] is True
    fake_main.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_reset_route_clears_the_session(settings, cog):
    cog.record_result("loss", 100)

    response = await page.handle_reset(FakeRequest({}))
    data = json.loads(response.text)

    assert response.status == 200
    assert data["ledger"]["bets"] == 0
    assert cog.ledger()["session_net"] == 0


def test_register_adds_page_and_guarded_routes(monkeypatch):
    monkeypatch.setattr(webui, "_PAGES", {})
    routes = []

    class Router:
        def add_get(self, path, handler):
            routes.append(("GET", path))

        def add_post(self, path, handler):
            routes.append(("POST", path))

    class FakeApp:
        router = Router()

    class FakeDashboard:
        def guard(self, handler):
            return handler

    page.register(FakeApp(), FakeDashboard())

    registered = webui.pages(admin_open=True)
    assert [item.slug for item in registered] == ["gambling"]
    assert registered[0].order == 55
    assert registered[0].nav == "Gambling"
    assert ("GET", "/api/gambling") in routes
    assert ("POST", "/api/gambling/toggle") not in routes
    assert ("POST", "/api/gambling/run") in routes
    assert ("POST", "/api/gambling/reset") in routes


def test_page_uses_shell_helpers_and_text_content():
    assert "api('/api/gambling')" in page._SCRIPT
    assert "toast(" in page._SCRIPT
    assert "textContent" in page._SCRIPT
    assert "innerHTML" not in page._SCRIPT


def test_settings_are_registered():
    schema = {field["path"]: field for field in config.schema()}

    assert schema["gambling.enabled"]["default"] is False
    assert schema["gambling.dry_run"]["default"] is True
    assert schema["gambling.game"]["choices"] == [
        {"value": "coinflip", "label": "Coinflip"},
        {"value": "slots", "label": "Slots"},
        {"value": "blackjack", "label": "Blackjack"},
    ]
    assert schema["gambling.strategy"]["choices"] == [
        {"value": "flat", "label": "Flat bet"},
        {"value": "martingale", "label": "Martingale"},
    ]
    assert schema["gambling.cooldown_secs"]["min"] == 30


def _bj_message(text):
    return types.SimpleNamespace(
        content="",
        embeds=[
            types.SimpleNamespace(
                title="", description=text, fields=[], author=None
            )
        ],
        components=[],
    )


def test_choose_blackjack_action_hits_below_seventeen():
    text = "Your hand (12). Hit, stand or double?"

    assert blackjack_total(text) == 12
    assert blackjack_actions(text) == ["hit", "stand", "double"]
    assert choose_blackjack_action(text) == "hit"


def test_choose_blackjack_action_stands_at_seventeen_or_more():
    text = "Total 19. Hit or stand?"

    assert choose_blackjack_action(text) == "stand"
    assert choose_blackjack_action("Hit or stand?") == "stand"
    assert choose_blackjack_action("Double or split?") == "double"
    assert choose_blackjack_action("You won 200 cowoncy") is None


@pytest.mark.asyncio
async def test_blackjack_hand_loop_sends_actions(settings, fake_main, cog):
    settings["gambling.game"] = "blackjack"
    fake_main.wait_for_owo_embed = mock.AsyncMock(side_effect=[
        _bj_message("Your hand (12). Hit, stand or double?"),
        _bj_message("Your hand (19). Hit or stand?"),
        _bj_message("You won 200 cowoncy"),
    ])
    channel = mock.sentinel.channel

    result = await cog.run_once(channel, dry_run=False)

    sent = [call.args[1] for call in fake_main.send.await_args_list]
    assert sent == [
        "w blackjack 100", "w blackjack hit", "w blackjack stand",
    ]
    assert result["blackjack_actions"] == ["hit", "stand"]


@pytest.mark.asyncio
async def test_blackjack_hand_loop_stops_without_a_reply(
    settings, fake_main, cog
):
    settings["gambling.game"] = "blackjack"
    fake_main.wait_for_owo_embed = mock.AsyncMock(side_effect=[
        _bj_message("Total 12. Hit or stand?"), None,
    ])

    result = await cog.run_once(mock.sentinel.channel, dry_run=False)

    assert result["blackjack_actions"] == ["hit"]


@pytest.mark.asyncio
async def test_blackjack_hand_loop_is_bounded(settings, fake_main, cog):
    settings["gambling.game"] = "blackjack"
    fake_main.wait_for_owo_embed = mock.AsyncMock(
        side_effect=[_bj_message("Total 12. Hit or stand?")] * 15
    )

    result = await cog.run_once(mock.sentinel.channel, dry_run=False)

    assert result["blackjack_actions"] == ["hit"] * 10
    assert fake_main.send.await_count == 11


@pytest.mark.asyncio
async def test_blackjack_dry_run_sends_no_actions(settings, fake_main, cog):
    settings["gambling.game"] = "blackjack"

    result = await cog.run_once(mock.sentinel.channel, dry_run=True)

    fake_main.send.assert_not_awaited()
    assert "blackjack_actions" not in result


@pytest.mark.asyncio
async def test_second_run_is_refused_on_cooldown(settings, fake_main, cog):
    first = await cog.run_once(mock.sentinel.channel, dry_run=True)
    second = await cog.run_once(mock.sentinel.channel, dry_run=True)

    assert first["busy"] is False
    assert second["busy"] is True
    assert "cooldown" in second["stop_reason"]
    assert second["sent"] is False
    fake_main.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_concurrent_run_is_refused_while_a_run_is_active(
    settings, fake_main, cog
):
    await cog._run_lock.acquire()
    try:
        result = await cog.run_once(
            mock.sentinel.channel, dry_run=False
        )
    finally:
        cog._run_lock.release()

    assert result["busy"] is True
    assert "already active" in result["stop_reason"]
    fake_main.send.assert_not_awaited()

    later = await cog.run_once(mock.sentinel.channel, dry_run=False)
    assert later["busy"] is False
    assert later["sent"] is True
