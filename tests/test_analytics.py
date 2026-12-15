"""Tests for analytics.py — persistent SQLite history.

Every test uses its own database under ``tmp_path``. ``flush()`` is
synchronous, so no test sleeps.
"""

from __future__ import annotations

import sqlite3
import time

import pytest

from cogs import analytics


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "analytics.db"
    analytics.configure(str(path))
    yield path
    analytics.close()


def _rows(path, sql, params=()):
    conn = sqlite3.connect(str(path))
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def _tables(path):
    return {row[0] for row in _rows(
        path, "SELECT name FROM sqlite_master WHERE type = 'table'")}




def test_schema_created(db):
    analytics.flush()

    tables = _tables(db)
    assert {"sessions", "commands", "cash_snapshots", "captchas", "quests",
            "gambles", "events", "daily", "meta"} <= tables
    assert analytics.schema_version() == analytics.SCHEMA_VERSION
    assert _rows(db, "PRAGMA journal_mode")[0][0].lower() == "wal"
    indexes = {row[0] for row in _rows(
        db, "SELECT name FROM sqlite_master WHERE type = 'index'")}
    for name in ("idx_commands_ts", "idx_cash_ts", "idx_captchas_ts",
                 "idx_quests_ts", "idx_gambles_ts", "idx_events_ts"):
        assert name in indexes




def test_every_record_writes_after_flush(db):
    analytics.record_command("wh", 120.5, True, channel="chan")
    analytics.record_cash(5000, 100)
    analytics.record_captcha("letterword", "onnx", "solved", 0.92)
    analytics.record_quest("gamble", "done", 1)
    analytics.record_gamble("coinflip", 500, "win", 500)
    analytics.record_event("system", "bot started", "info", {"k": "v"})
    session = analytics.start_session("main", "1.0")
    analytics.end_session(session)
    analytics.flush()

    assert _rows(db, "SELECT COUNT(*) FROM commands")[0][0] == 1
    assert _rows(db, "SELECT COUNT(*) FROM cash_snapshots")[0][0] == 1
    assert _rows(db, "SELECT COUNT(*) FROM captchas")[0][0] == 1
    assert _rows(db, "SELECT COUNT(*) FROM quests")[0][0] == 1
    assert _rows(db, "SELECT COUNT(*) FROM gambles")[0][0] == 1
    assert _rows(db, "SELECT COUNT(*) FROM events")[0][0] == 1
    assert session > 0

    row = _rows(db, "SELECT account, version, ended_at FROM sessions "
                    "WHERE id = ?", (session,))[0]
    assert row[0] == "main"
    assert row[1] == "1.0"
    assert row[2] is not None

    meta = _rows(db, "SELECT meta FROM events")[0][0]
    assert '"k"' in meta
    assert '"v"' in meta


def test_totals_after_flush(db):
    analytics.record_command("wh", 10.0, True)
    analytics.record_command("wb", 30.0, False)
    analytics.record_cash(900, 100)
    analytics.record_captcha("letterword", "onnx", "solved", 0.9)
    analytics.record_captcha("letterword", "onnx", "failed", 0.1)
    analytics.record_quest("gamble", "done")
    analytics.record_gamble("coinflip", 100, "win", 100)
    analytics.record_gamble("coinflip", 50, "loss", -50)
    analytics.start_session()
    analytics.flush()

    totals = analytics.totals()
    assert totals["sessions"] == 1
    assert totals["commands"] == 2
    assert totals["commands_ok"] == 1
    assert totals["avg_latency_ms"] == 20.0
    assert totals["cash_now"] == 900
    assert totals["cash_24h_delta"] == 0
    assert totals["captchas"] == 2
    assert totals["captcha_solved"] == 1
    assert totals["quests"] == 1
    assert totals["quests_done"] == 1
    assert totals["gambles"] == 2
    assert totals["gamble_net"] == 50
    assert totals["first_ts"].endswith("Z")
    assert totals["last_ts"].endswith("Z")
    assert totals["first_ts"] <= totals["last_ts"]


def test_cash_24h_delta(db, monkeypatch):
    now = analytics._now_ms()
    monkeypatch.setattr(analytics, "_now_ms", lambda: now - 25 * 3_600_000)
    analytics.record_cash(1000)
    monkeypatch.setattr(analytics, "_now_ms", lambda: now)
    analytics.record_cash(1500, 500)
    analytics.flush()

    totals = analytics.totals()
    assert totals["cash_now"] == 1500
    assert totals["cash_24h_delta"] == 500


def test_account_stats_delta_uses_a_pre_window_sample(db, monkeypatch):
    now = analytics._now_ms()
    monkeypatch.setattr(analytics, "_now_ms", lambda: now - 25 * 3_600_000)
    analytics.record_cash(1000)
    monkeypatch.setattr(analytics, "_now_ms", lambda: now - 3_600_000)
    analytics.record_cash(1200, 200)
    monkeypatch.setattr(analytics, "_now_ms", lambda: now)
    analytics.record_cash(1500, 300)
    analytics.flush()

    rows = analytics.account_stats(24)

    assert len(rows) == 1
    assert rows[0]["cash_now"] == 1500
    assert rows[0]["cash_delta"] == 500


def test_cash_series_hour_buckets(db, monkeypatch):
    hour = 3_600_000
    base = 1_800_000_000_000
    assert base % hour == 0
    samples = [
        (base - 3 * hour, 1000),
        (base - 2 * hour + 60_000, 1001),
        (base - 2 * hour + 120_000, 1002),
        (base - 10 * 60_000, 1003),
    ]
    for ts, balance in samples:
        monkeypatch.setattr(analytics, "_now_ms", lambda ts=ts: ts)
        analytics.record_cash(balance)
    monkeypatch.setattr(analytics, "_now_ms", lambda: base)
    analytics.flush()

    series = analytics.cash_series(hours=24, bucket="hour")
    assert [row["t"] for row in series] == [
        analytics._iso(base - 3 * hour),
        analytics._iso(base - 2 * hour),
        analytics._iso(base - 1 * hour),
    ]
    assert [row["balance"] for row in series] == [1000, 1002, 1003]


def test_batch_writes_after_twenty_rows(db):
    assert analytics.schema_version() == analytics.SCHEMA_VERSION
    for index in range(20):
        analytics.record_command("wh", float(index), True)

    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        if _rows(db, "SELECT COUNT(*) FROM commands")[0][0] == 20:
            break
        time.sleep(0.01)
    assert _rows(db, "SELECT COUNT(*) FROM commands")[0][0] == 20


def test_command_stats_aggregation(db):
    for name, latency, ok in (("wh", 10.0, True), ("wh", 20.0, True),
                              ("wh", 30.0, False), ("wb", 50.0, True)):
        analytics.record_command(name, latency, ok)
    analytics.flush()

    stats = analytics.command_stats(hours=24)
    assert stats[0]["name"] == "wh"
    assert stats[0]["count"] == 3
    assert stats[0]["ok"] == 2
    assert stats[0]["avg_latency_ms"] == 20.0
    assert stats[1]["name"] == "wb"
    assert stats[1]["count"] == 1


def test_command_buckets_count_hunts_and_battles(db, monkeypatch):
    hour = 3_600_000
    base = 1_800_000_000_000
    assert base % hour == 0
    rows = [
        (base - 3 * hour + 60_000, "wh", True),
        (base - 2 * hour + 60_000, "wh", True),
        (base - 1 * hour + 60_000, "wb", False),
        (base - 1 * hour + 30_000, "wcl", True),
    ]
    for ts, name, ok in rows:
        monkeypatch.setattr(analytics, "_now_ms", lambda ts=ts: ts)
        analytics.record_command(name, 10.0, ok)
    monkeypatch.setattr(analytics, "_now_ms", lambda: base)
    analytics.flush()

    buckets = analytics.command_buckets(hours=24)
    assert [row["t"] for row in buckets] == [
        analytics._iso(base - 3 * hour),
        analytics._iso(base - 2 * hour),
        analytics._iso(base - 1 * hour),
    ]
    assert [row["commands"] for row in buckets] == [1, 1, 2]
    assert [row["hunts"] for row in buckets] == [1, 1, 0]
    assert [row["battles"] for row in buckets] == [0, 0, 1]
    assert [row["ok"] for row in buckets] == [1, 1, 1]


def test_other_stats_and_daily_totals(db):
    analytics.record_captcha("letterword", "onnx", "solved", 0.8)
    analytics.record_quest("gamble", "done", 2)
    analytics.record_gamble("coinflip", 100, "win", 100)
    analytics.record_event("system", "hello", "info")
    analytics.flush()

    captchas = analytics.captcha_stats(hours=24)
    assert captchas[0]["count"] == 1
    assert captchas[0]["solved"] == 1
    assert captchas[0]["avg_confidence"] == 0.8

    quests = analytics.quest_stats(hours=24)
    assert quests[0]["kind"] == "gamble"
    assert quests[0]["done"] == 1
    assert quests[0]["rerolls"] == 2

    gambles = analytics.gamble_stats(hours=24)
    assert gambles[0]["game"] == "coinflip"
    assert gambles[0]["wins"] == 1
    assert gambles[0]["net"] == 100

    daily = analytics.daily_totals(days=30)
    assert len(daily) == 1
    assert daily[0]["commands"] == 0
    assert daily[0]["captchas"] == 1
    assert daily[0]["captcha_solved"] == 1
    assert daily[0]["quests_done"] == 1
    assert daily[0]["gamble_net"] == 100
    assert daily[0]["events"] == 1




def test_retention_deletes_old_rows_but_keeps_daily_totals(db, monkeypatch):
    now = analytics._now_ms()
    old = now - 200 * 86_400_000

    monkeypatch.setattr(analytics, "_now_ms", lambda: old)
    analytics._last_retention = time.time()
    analytics.record_command("wh", 5.0, True)
    analytics.record_event("system", "old", "info")
    analytics.flush()
    assert _rows(db, "SELECT COUNT(*) FROM commands")[0][0] == 1
    assert _rows(db, "SELECT COUNT(*) FROM events")[0][0] == 1

    monkeypatch.setattr(analytics, "_now_ms", lambda: now)
    analytics._last_retention = 0.0
    analytics.record_command("wb", 5.0, True)
    analytics.flush()

    assert _rows(db, "SELECT COUNT(*) FROM commands")[0][0] == 1
    assert _rows(db, "SELECT COUNT(*) FROM events")[0][0] == 0
    days = [row[0] for row in _rows(db, "SELECT day FROM daily ORDER BY day")]
    assert analytics._day_of(old) in days
    assert analytics._day_of(now) in days
    assert len(analytics.daily_totals(days=400)) == 2

    stamp = analytics._last_retention
    analytics.record_command("wh", 1.0, True)
    analytics.flush()
    assert analytics._last_retention == stamp




def test_disabled_mode_is_a_noop(tmp_path, monkeypatch):
    path = tmp_path / "off.db"
    monkeypatch.setattr(
        analytics, "_cfg",
        lambda key, default=None: (
            False if key == "analytics.enabled" else default),
    )
    analytics.configure(str(path))

    analytics.record_command("wh", 1.0, True)
    analytics.record_cash(10)
    analytics.record_event("system", "x", "info")
    assert analytics.start_session() == 0
    analytics.flush()

    assert not path.exists()
    assert analytics.totals()["commands"] == 0
    assert analytics.cash_series(24) == []
    assert analytics.command_stats(24) == []
    assert analytics.schema_version() == 0
    analytics.close()


def test_configure_default_path_from_config(tmp_path, monkeypatch):
    path = tmp_path / "default.db"
    monkeypatch.setattr(
        analytics, "_cfg",
        lambda key, default=None: (
            str(path) if key == "analytics.db_path" else default),
    )
    analytics.configure()
    analytics.record_cash(7)
    analytics.flush()
    assert path.exists()
    assert analytics.totals()["cash_now"] == 7
    analytics.close()


def test_configure_same_path_reuses_connection(db, monkeypatch):
    hour = 3_600_000
    base = 1_800_000_000_000
    monkeypatch.setattr(analytics, "_now_ms", lambda: base)
    analytics.record_cash(100)
    analytics.flush()
    conn = analytics._conn
    assert conn is not None

    analytics.configure(str(db))
    assert analytics._conn is conn

    monkeypatch.setattr(analytics, "_now_ms", lambda: base + hour)
    analytics.record_cash(200)
    analytics.flush()
    assert [row["balance"] for row in analytics.cash_series(24)] == [100, 200]


def test_corrupt_path_degrades_without_raising(tmp_path):
    path = tmp_path / "broken.db"
    path.write_bytes(b"this is not a sqlite database" * 64)
    analytics.configure(str(path))

    analytics.record_command("wh", 1.0, True)
    analytics.flush()

    assert analytics._failed is True
    assert analytics.totals()["commands"] == 0
    assert analytics.command_stats(24) == []
    assert analytics.cash_series(24) == []

    good = tmp_path / "good.db"
    analytics.configure(str(good))
    analytics.record_command("wh", 1.0, True)
    analytics.flush()
    assert analytics.totals()["commands"] == 1
    analytics.close()


def test_directory_path_degrades_without_raising(tmp_path):
    analytics.configure(str(tmp_path))
    analytics.record_cash(1)
    analytics.flush()
    assert analytics._failed is True
    assert analytics.totals()["cash_now"] == 0
    analytics.close()


def test_calls_after_close_are_safe(tmp_path):
    analytics.configure(str(tmp_path / "closed.db"))
    analytics.close()
    analytics.record_command("wh", 1.0, True)
    analytics.record_cash(5)
    analytics.flush()
    assert analytics.totals()["commands"] == 0


def test_combined_cash_series_sums_latest_per_account(db, monkeypatch):
    monkeypatch.setattr(analytics, "_now_ms", lambda: 1_700_000_000_000)
    analytics.record_cash(1000, account="main")
    analytics.record_cash(500, account="alt")
    analytics.flush()
    combined = analytics.cash_series(24)
    single = analytics.cash_series(24, account="main")
    assert combined[-1]["balance"] == 1500
    assert single[-1]["balance"] == 1000
    assert analytics.totals()["cash_now"] == 1500
    assert analytics.totals("alt")["cash_now"] == 500
