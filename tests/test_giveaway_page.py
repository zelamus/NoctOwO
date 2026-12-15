"""Tests for the Giveaway page and its API."""

import asyncio
import json
import sys
import types
from unittest import mock

import pytest

import webui
import webui.giveaway as page
from cogs.giveaway import (
    DEFAULT_CHANNEL_IDS,
    DEFAULT_CLICK_DELAY_MS,
    Giveaway,
    clean_channel_ids,
    click_delay_bounds,
    giveaway_title,
)
from core import config


class FakeRequest:
    """Minimal aiohttp request for a direct handler call."""

    def __init__(self, payload=None):
        self.payload = {} if payload is None else payload

    async def json(self):
        return self.payload


class FakeChannel:
    def __init__(self, name):
        self.name = name


@pytest.fixture
def settings(monkeypatch):
    """Patch config.get with an in-memory map."""
    values = {
        "giveaway.enabled": True,
        "giveaway.channel_ids": [111, 222],
        "giveaway.click_delay_ms": [20100, 240200],
        "giveaway.history_scan_limit": 30,
    }

    def fake_get(path, default=None):
        return values.get(path, default)

    monkeypatch.setattr(config, "get", fake_get)
    return values


@pytest.fixture
def fake_main(monkeypatch):
    """Install a fake main module with the hub channel id."""
    module = types.ModuleType("main")
    module.CAPTCHA_HOLD = False
    module.RUN_PAUSED = False
    module.CHANNEL_ID = 999
    module.send = mock.AsyncMock()
    monkeypatch.setitem(sys.modules, "main", module)
    return module


@pytest.fixture
def cog(monkeypatch, settings):
    """Build a cog with a fake db, so no file is read or written."""
    import cogs.giveaway as module

    saved = []
    monkeypatch.setattr(module, "_load_db", set)
    def _save(joined):
        saved.append(set(joined() if callable(joined) else joined))

    monkeypatch.setattr(module, "_save_db", _save)
    instance = Giveaway(bot=None)
    instance.saved = saved
    return instance


class Dashboard:
    """Dashboard stand-in that returns the test cog from get_cog."""

    def __init__(self, live_cog=None):
        self.bot = types.SimpleNamespace(
            get_cog=lambda name: live_cog if name == "Giveaway" else None
        )




def test_clean_channel_ids_keeps_valid_ids():
    assert clean_channel_ids([111, "222", 0, -5, True, "x"]) == [111, 222]


def test_clean_channel_ids_keeps_an_empty_list():
    assert clean_channel_ids([]) == []


def test_clean_channel_ids_falls_back_for_a_bad_value():
    assert clean_channel_ids("123") == DEFAULT_CHANNEL_IDS


def test_click_delay_bounds_reads_a_pair():
    assert click_delay_bounds([1000, 2000]) == (1000, 2000)


def test_click_delay_bounds_swaps_a_reversed_pair():
    assert click_delay_bounds([5000, 1000]) == (1000, 5000)


def test_click_delay_bounds_falls_back_for_a_bad_value():
    assert click_delay_bounds(["x"]) == DEFAULT_CLICK_DELAY_MS
    assert click_delay_bounds([]) == DEFAULT_CLICK_DELAY_MS


def test_giveaway_title_reads_the_embed_title():
    message = types.SimpleNamespace(
        embeds=[types.SimpleNamespace(title="Steam key", author=None)]
    )

    assert giveaway_title(message) == "Steam key"


def test_giveaway_title_falls_back_to_the_author_name():
    message = types.SimpleNamespace(embeds=[
        types.SimpleNamespace(
            title=None,
            author=types.SimpleNamespace(name="A New Giveaway Appeared!"),
        ),
    ])

    assert giveaway_title(message) == "A New Giveaway Appeared!"


def test_giveaway_title_is_empty_without_an_embed():
    assert giveaway_title(types.SimpleNamespace(embeds=[])) == ""




def test_snapshot_reports_the_join_state(cog, settings):
    cog.joined = {1, 2, 3}
    cog.last_joined_title = "Steam key"

    snap = cog.snapshot()

    assert snap["watched_channels"] == [111, 222]
    assert snap["joined_count"] == 3
    assert snap["last_joined_title"] == "Steam key"


def test_snapshot_reads_the_channels_from_config(cog, settings):
    settings["giveaway.channel_ids"] = [333]

    assert cog.snapshot()["watched_channels"] == [333]


@pytest.mark.asyncio
async def test_click_records_the_title(cog):
    button = types.SimpleNamespace(click=mock.AsyncMock())
    channel = types.SimpleNamespace(name="giveaways")
    message = types.SimpleNamespace(
        id=42,
        channel=channel,
        embeds=[types.SimpleNamespace(title="Steam key", author=None)],
    )

    await cog._click_and_record(button, message)

    assert cog.last_joined_title == "Steam key"
    assert 42 in cog.joined
    assert cog.saved
    assert 42 in cog.saved[-1]


def _giveaway_message(message_id=501, components=None):
    return types.SimpleNamespace(
        id=message_id,
        author=types.SimpleNamespace(id=408785106942164992),
        embeds=[
            types.SimpleNamespace(
                title="Prize",
                author=types.SimpleNamespace(name="A New Giveaway Appeared!"),
            )
        ],
        components=[] if components is None else components,
        channel=types.SimpleNamespace(id=111, name="giveaways"),
    )


@pytest.mark.asyncio
async def test_backfill_skips_a_missing_button_without_saving(cog, monkeypatch):
    import cogs.giveaway as module

    monkeypatch.setattr(module.random, "uniform", lambda low, high: 0)
    message = _giveaway_message(501)

    async def history():
        yield message

    channel = types.SimpleNamespace(
        name="giveaways", history=lambda limit=None: history()
    )
    cog.bot = types.SimpleNamespace(
        wait_until_ready=mock.AsyncMock(),
        get_channel=lambda cid: channel,
    )

    await cog._run_backfill()

    assert 501 not in cog.joined
    assert cog.saved == []


@pytest.mark.asyncio
async def test_live_giveaway_without_a_button_is_not_saved(cog, monkeypatch):
    import cogs.giveaway as module

    monkeypatch.setattr(module, "click_delay_bounds", lambda value=None: (0, 0))
    channel = types.SimpleNamespace(
        id=111, name="giveaways", fetch_message=mock.AsyncMock()
    )
    fetched = _giveaway_message(502)
    fetched.channel = channel
    channel.fetch_message.return_value = fetched
    message = _giveaway_message(502)
    message.channel = channel
    cog._pending.add(502)

    await cog._handle_giveaway(message)

    assert 502 not in cog.joined
    assert cog.saved == []
    assert 502 not in cog._pending


@pytest.mark.asyncio
async def test_live_handler_reserves_the_id_before_scheduling(cog, settings):
    message = _giveaway_message(503)

    await cog.on_message(message)
    await cog.on_message(message)

    assert len(cog._join_tasks) == 1
    assert 503 in cog._pending
    for task in list(cog._join_tasks):
        task.cancel()
    await asyncio.gather(*list(cog._join_tasks), return_exceptions=True)


@pytest.mark.asyncio
async def test_unload_cancels_pending_join_tasks(cog):
    task = asyncio.create_task(asyncio.sleep(60))
    cog._join_tasks.add(task)
    cog._pending.add(504)

    await cog.cog_unload()
    await asyncio.gather(task, return_exceptions=True)

    assert task.cancelled()




def test_page_links_to_giveaway_settings():
    assert 'href="/config?section=Giveaway"' in page._BODY


def test_page_has_no_settings_form_inputs():
    old_ids = (
        "gw-enabled", "gw-min", "gw-max", "gw-channels", "gw-save",
        "gw-result",
    )
    for old_id in old_ids:
        assert f'id="{old_id}"' not in page._BODY
        assert f"'{old_id}'" not in page._SCRIPT
    assert "Save changes" not in page._BODY
    assert "Save settings" not in page._BODY
    assert "/api/giveaway/toggle" not in page._SCRIPT
    assert "/api/giveaway/save" not in page._SCRIPT
    assert not hasattr(page, "handle_toggle")
    assert not hasattr(page, "handle_save")


@pytest.mark.asyncio
async def test_state_returns_defaults_without_a_cog(settings):
    response = await page.handle_state(FakeRequest())

    data = json.loads(response.text)
    assert response.status == 200
    assert data["enabled"] is True
    assert data["channel_ids"] == ["111", "222"]
    assert data["click_delay_ms"] == [20100, 240200]
    assert data["watched_channels"] == [111, 222]
    assert data["joined_count"] == 0
    assert data["last_joined_title"] == ""


@pytest.mark.asyncio
async def test_state_reads_the_live_cog(settings, cog):
    cog.joined = {7}
    cog.last_joined_title = "Steam key"

    response = await page.handle_state(FakeRequest(), Dashboard(cog))

    data = json.loads(response.text)
    assert data["joined_count"] == 1
    assert data["last_joined_title"] == "Steam key"


@pytest.mark.asyncio
async def test_verify_returns_503_when_no_channel_resolves(
    settings, fake_main
):
    class Dashboard:
        bot = types.SimpleNamespace(get_channel=lambda cid: None)

    response = await page.handle_verify(FakeRequest(), Dashboard())

    assert response.status == 503
    assert "resolved" in json.loads(response.text)["error"]


@pytest.mark.asyncio
async def test_verify_returns_503_without_a_watched_channel(
    settings, fake_main
):
    settings["giveaway.channel_ids"] = []

    class Dashboard:
        bot = types.SimpleNamespace(get_channel=lambda cid: FakeChannel("x"))

    response = await page.handle_verify(FakeRequest(), Dashboard())

    assert response.status == 503


@pytest.mark.asyncio
async def test_verify_lists_the_resolved_channels(settings, fake_main):
    class Dashboard:
        bot = types.SimpleNamespace(
            get_channel=lambda cid: FakeChannel(f"ch-{cid}")
        )

    response = await page.handle_verify(FakeRequest(), Dashboard())

    data = json.loads(response.text)
    assert response.status == 200
    assert [row["channel_id"] for row in data["resolved"]] == [111, 222]
    assert [row["name"] for row in data["resolved"]] == ["ch-111", "ch-222"]
    assert data["missing"] == []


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
    assert [item.slug for item in registered] == ["giveaway"]
    assert registered[0].order == 65
    assert ("GET", "/api/giveaway") in routes
    assert ("POST", "/api/giveaway/toggle") not in routes
    assert ("POST", "/api/giveaway/save") not in routes
    assert ("POST", "/api/giveaway/verify") in routes


def test_page_uses_text_content_and_no_inner_html():
    assert "api('/api/giveaway')" in page._SCRIPT
    assert "toast(" in page._SCRIPT
    assert "textContent" in page._SCRIPT
    assert "innerHTML" not in page._SCRIPT
    assert "innerHTML" not in page._BODY


def test_settings_are_registered():
    schema = {field["path"]: field for field in config.schema()}

    assert schema["giveaway.enabled"]["default"] is True
    assert schema["giveaway.channel_ids"]["default"] == list(DEFAULT_CHANNEL_IDS)
    assert schema["giveaway.click_delay_ms"]["default"] == list(
        DEFAULT_CLICK_DELAY_MS
    )
