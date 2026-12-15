"""Focused tests for the review performance fixes."""

import asyncio
import json
import os
import types
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

import cogs.bossbattle as boss_module
import cogs.quest_ocr as quest_module
import components_v2 as comp
from cogs import huntBotSolver
from cogs.bossbattle import Boss
from core import config

BOSS_CHANNEL = 1412234015578132511
HUB_CHANNEL = 999
OWO_BOT_ID = 408785106942164992


class FakeBot:
    """Bot stand-in for the boss handler tests."""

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

    def log(self, message, color="#FFFFFF"):
        self.logs.append(message)

    async def fetch_channel(self, channel_id):
        return types.SimpleNamespace(
            id=BOSS_CHANNEL,
            guild=types.SimpleNamespace(id=4242),
        )

    def pst_midnight_timestamp(self):
        import datetime
        from zoneinfo import ZoneInfo

        now = datetime.datetime.now(ZoneInfo("US/Pacific"))
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        return midnight.timestamp()

    def calc_time(self):
        return 3600.0


@pytest.fixture
def boss_setup(monkeypatch):
    """Return boss config values and a per-path read counter."""
    values = {
        "boss.enabled": True,
        "boss.join_chance_percent": 100,
        "boss.tickets": 3,
        "boss.channel_id": BOSS_CHANNEL,
        "boss.dry_run": True,
    }
    counts = {}

    def fake_get(path, default=None):
        counts[path] = counts.get(path, 0) + 1
        return values.get(path, default)

    monkeypatch.setattr(config, "get", fake_get)
    return {"values": values, "counts": counts}


@pytest.fixture(autouse=True)
def boss_state_file(monkeypatch, tmp_path):
    """Keep the persisted boss state out of the repo."""
    path = tmp_path / "boss_state.json"
    monkeypatch.setattr(boss_module, "BOSS_STATE_FILE", str(path))
    return path


@pytest.fixture
def cog(boss_setup, monkeypatch):
    """Build one boss cog on the fake bot."""
    instance = Boss(FakeBot())
    instance.boss_tickets = 3
    instance.sleeping = False
    boss_setup["counts"].clear()
    message = types.SimpleNamespace(
        author=types.SimpleNamespace(id=OWO_BOT_ID),
        channel_id=BOSS_CHANNEL,
        components=[],
    )
    monkeypatch.setattr(comp.message, "get_message_obj", lambda data: message)
    return instance


def _payload(event="MESSAGE_CREATE"):
    return json.dumps({"t": event, "d": {"id": "1"}})


def test_payload_filter_accepts_and_rejects_raw_text():
    assert boss_module._payload_may_be_message_create(_payload()) is True
    assert boss_module._payload_may_be_message_create(_payload("MESSAGE_UPDATE")) is False
    assert boss_module._payload_may_be_message_create(_payload().encode()) is True
    assert boss_module._payload_may_be_message_create(b'{"t":"MESSAGE_UPDATE"}') is False
    assert boss_module._payload_may_be_message_create(123) is True
    assert boss_module._payload_may_be_message_create(None) is True


@pytest.mark.asyncio
async def test_handler_skips_update_without_reading_settings(cog, boss_setup, monkeypatch):
    calls = []
    monkeypatch.setattr(
        comp.message,
        "get_message_obj",
        calls.append,
    )

    await cog.on_socket_raw_receive(_payload("MESSAGE_UPDATE"))

    assert boss_setup["counts"].get("boss.enabled", 0) == 0
    assert calls == []
    assert cog.boss_tickets == 3


@pytest.mark.asyncio
async def test_handler_reads_enabled_setting_once(cog, boss_setup):
    await cog.on_socket_raw_receive(_payload())

    assert boss_setup["counts"]["boss.enabled"] == 1


@pytest.mark.asyncio
async def test_no_ticket_handler_creates_reset_task(cog):
    started = asyncio.Event()
    release = asyncio.Event()
    calls = []

    async def stub_wait():
        calls.append(1)
        started.set()
        await release.wait()

    cog.wait_till_reset_day = stub_wait
    cog.boss_tickets = 0
    cog.sleeping = False
    task = None
    try:
        await cog.on_socket_raw_receive(_payload())
        await asyncio.wait_for(started.wait(), timeout=1)
        task = cog._reset_wait_task
        assert cog.sleeping is True
        assert task is not None
        assert not task.done()
        assert calls == [1]
    finally:
        release.set()
        if task is not None:
            await asyncio.wait_for(task, timeout=1)


@pytest.mark.asyncio
async def test_sleeping_handler_creates_no_reset_task(cog):
    calls = []

    async def stub_wait():
        calls.append(1)

    cog.wait_till_reset_day = stub_wait
    cog.boss_tickets = 0
    cog.sleeping = True

    await cog.on_socket_raw_receive(_payload())
    await asyncio.sleep(0)

    assert calls == []
    assert cog._reset_wait_task is None


@pytest.fixture(autouse=True)
def clear_hunt_cache():
    """Clear the huntBot template cache around each test."""
    huntBotSolver._clear_checks_cache()
    yield
    huntBotSolver._clear_checks_cache()


def _write_hunt_template(path, color):
    image = Image.new("RGBA", (2, 2), color)
    image.save(path)


def test_load_checks_reuses_cache(tmp_path):
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    _write_hunt_template(corpus / "a.png", (255, 0, 0, 255))

    first = huntBotSolver._load_checks(str(corpus))
    second = huntBotSolver._load_checks(str(corpus))

    assert second is first
    assert [letter for _arr, _size, letter in first] == ["a"]


def test_load_checks_reloads_on_mtime_change(tmp_path):
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    path = corpus / "a.png"
    _write_hunt_template(path, (255, 0, 0, 255))
    first = huntBotSolver._load_checks(str(corpus))
    first_array = first[0][0].copy()

    _write_hunt_template(path, (0, 255, 0, 255))
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    second = huntBotSolver._load_checks(str(corpus))

    assert second is not first
    assert [letter for _arr, _size, letter in second] == ["a"]
    assert not np.array_equal(first_array, second[0][0])


def test_solve_sync_uses_explicit_checks(monkeypatch):
    def fail_load(*args, **kwargs):
        raise AssertionError("explicit checks must skip the corpus load")

    monkeypatch.setattr(huntBotSolver, "_load_checks", fail_load)
    template = np.array([[[255, 0, 0, 255]]], dtype=np.uint8)
    checks = [(template, (1, 1), "x")]
    image = Image.new("RGBA", (3, 2), (0, 0, 0, 0))
    image.putpixel((1, 0), (255, 0, 0, 255))

    assert huntBotSolver.solveHbCaptchaSync(image, checks=checks) == "x"


@pytest.fixture(autouse=True)
def clear_quest_caches():
    """Clear the quest template caches around each test."""
    quest_module._TEMPLATE_CACHE.clear()
    quest_module._CORPUS_LISTING_CACHE.clear()
    quest_module._CLASS_ORDER_CACHE.clear()
    yield
    quest_module._TEMPLATE_CACHE.clear()
    quest_module._CORPUS_LISTING_CACHE.clear()
    quest_module._CLASS_ORDER_CACHE.clear()


def _write_quest_template(path, vertical=True):
    arr = np.zeros((20, 20), dtype=np.uint8)
    if vertical:
        arr[:, 9:11] = 255
    else:
        arr[9:11, :] = 255
    Image.fromarray(arr).save(path)


def test_load_templates_reuses_cache_and_keys_by_directory(tmp_path):
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    _write_quest_template(corpus / "U+0061_1.png", vertical=True)

    first = quest_module.load_templates(corpus)
    second = quest_module.load_templates(corpus)
    key_one = quest_module._template_cache_key(corpus)
    key_two = quest_module._template_cache_key(corpus)

    assert second is first
    assert set(first) == {"a"}
    assert key_one == key_two
    assert key_one[0] == str(corpus.resolve())
    st = (corpus / "U+0061_1.png").stat()
    assert key_one[1] == (("U+0061_1.png", st.st_mtime_ns, st.st_size),)
    assert key_one[2] == tuple(sorted(corpus.resolve().glob("*.png")))


def test_load_templates_reloads_on_directory_mtime_change(tmp_path):
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    _write_quest_template(corpus / "U+0061_1.png", vertical=True)
    first = quest_module.load_templates(corpus)

    _write_quest_template(corpus / "U+0062_1.png", vertical=False)
    st = corpus.stat()
    os.utime(corpus, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    second = quest_module.load_templates(corpus)

    assert second is not first
    assert set(second) == {"a", "b"}


def test_sorted_template_classes_are_cached():
    templates = {"B": [], "a": [], "1": [], "A": []}

    first = quest_module._sorted_template_classes(templates)
    second = quest_module._sorted_template_classes(templates)

    assert first == ["a", "1", "A", "B"]
    assert second is first

    templates["b"] = []
    third = quest_module._sorted_template_classes(templates)

    assert third == ["a", "b", "1", "A", "B"]
    assert third is not first


def test_classify_glyph_picks_the_exact_template():
    bitmap = np.zeros((20, 20), dtype=bool)
    bitmap[5:15, 9:11] = True
    vec, ar = quest_module.normalize_glyph(bitmap)
    templates = {
        "y": [(np.zeros(len(vec), dtype=np.float32), ar)],
        "x": [(vec, ar)],
    }

    ch, score = quest_module.classify_glyph(bitmap, templates)
    ch_again, score_again = quest_module.classify_glyph(bitmap, templates)

    assert ch == "x"
    assert score == pytest.approx(1.0)
    assert (ch_again, score_again) == (ch, score)


def test_corpus_listing_helper_uses_path_objects(tmp_path):
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    _write_quest_template(corpus / "U+0061_1.png", vertical=True)

    paths, signature = quest_module._corpus_listing(corpus.resolve())

    st = (corpus / "U+0061_1.png").stat()
    assert signature == (("U+0061_1.png", st.st_mtime_ns, st.st_size),)
    assert paths == tuple(sorted(corpus.resolve().glob("*.png")))
    assert all(isinstance(p, Path) for p in paths)
