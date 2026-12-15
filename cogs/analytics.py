"""analytics.py — persistent analytics history for the NoctOwo dashboard.

``shared_state`` keeps the live in-memory view of the bot. This module keeps
the history: command latency, cash snapshots, captcha results, quest results,
gamble results and events. The data lives in one SQLite file in WAL mode, so it
survives a restart and a dashboard read never touches the game loop.

Writes are buffered in memory and committed by a daemon worker thread every 20
rows or every 60 seconds. ``flush()`` forces a commit. A process that exits
without a flush loses at most one batch.

Timestamp format: integer epoch milliseconds, UTC, in every table. Query
results convert them to ISO-8601 strings with a ``Z`` suffix.

Every function is safe to call before ``configure()`` and after ``close()``:
the module degrades to a no-op and no call raises. Queries are synchronous
reads, so call them through ``asyncio.to_thread`` when the event loop runs.

A ``result`` value counts as a success when it is one of ``ok``, ``solved``,
``success``, ``done``, ``win`` or ``won`` (case-insensitive).
"""

from __future__ import annotations

import collections
import contextlib
import datetime
import json
import logging
import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from core import config

log = logging.getLogger(__name__)

SCHEMA_VERSION = 2
ACCOUNT_RE = re.compile(r"^[a-z0-9_-]{1,64}$")
BATCH_ROWS = 20
FLUSH_INTERVAL_S = 60.0
RETENTION_INTERVAL_S = 3600.0
BUFFER_MAX = 5000

BASE_DIR = Path(__file__).resolve().parent.parent

FIELDS: list[dict[str, Any]] = [
    dict(path="analytics.enabled", type="bool", default=True,
         label="Analytics", section="Analytics",
         help="Write history to the local SQLite database."),
    dict(path="analytics.db_path", type="str", default="analytics.db",
         label="Database path", section="Analytics",
         help="SQLite file. A relative path is resolved from the bot folder."),
    dict(path="analytics.retention_days", type="int", default=90,
         min=1, max=3650, label="Raw retention (days)", section="Analytics",
         help="Delete raw history rows older than this."),
    dict(path="analytics.daily_retention_days", type="int", default=365,
         min=7, max=3650, label="Daily retention (days)", section="Analytics",
         help="Keep the daily totals for this many days."),
]

try:
    config.register_fields(FIELDS)
except Exception:  # pragma: no cover - a config fault must not break import
    log.debug("analytics: could not register settings", exc_info=True)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at INTEGER NOT NULL,
    ended_at   INTEGER,
    account    TEXT    NOT NULL DEFAULT 'main',
    version    TEXT    NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS commands (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         INTEGER NOT NULL,
    name       TEXT    NOT NULL,
    latency_ms REAL    NOT NULL DEFAULT 0,
    ok         INTEGER NOT NULL DEFAULT 0,
    channel    TEXT    NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS cash_snapshots (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      INTEGER NOT NULL,
    balance INTEGER NOT NULL,
    delta   INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS captchas (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         INTEGER NOT NULL,
    kind       TEXT    NOT NULL,
    solver     TEXT    NOT NULL,
    result     TEXT    NOT NULL,
    confidence REAL
);
CREATE TABLE IF NOT EXISTS quests (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      INTEGER NOT NULL,
    kind    TEXT    NOT NULL,
    result  TEXT    NOT NULL,
    rerolls INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS gambles (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      INTEGER NOT NULL,
    game    TEXT    NOT NULL,
    bet     INTEGER NOT NULL DEFAULT 0,
    outcome TEXT    NOT NULL,
    net     INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS events (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    ts       INTEGER NOT NULL,
    kind     TEXT    NOT NULL,
    text     TEXT    NOT NULL,
    priority TEXT    NOT NULL,
    meta     TEXT    NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS daily (
    day            TEXT PRIMARY KEY,
    commands       INTEGER NOT NULL DEFAULT 0,
    commands_ok    INTEGER NOT NULL DEFAULT 0,
    latency_ms     REAL    NOT NULL DEFAULT 0,
    latency_count  INTEGER NOT NULL DEFAULT 0,
    cash_delta     INTEGER NOT NULL DEFAULT 0,
    cash_last      INTEGER,
    captchas       INTEGER NOT NULL DEFAULT 0,
    captcha_solved INTEGER NOT NULL DEFAULT 0,
    quests         INTEGER NOT NULL DEFAULT 0,
    quests_done    INTEGER NOT NULL DEFAULT 0,
    gambles        INTEGER NOT NULL DEFAULT 0,
    gamble_net     INTEGER NOT NULL DEFAULT 0,
    events         INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_started ON sessions(started_at);
CREATE INDEX IF NOT EXISTS idx_commands_ts ON commands(ts);
CREATE INDEX IF NOT EXISTS idx_cash_ts ON cash_snapshots(ts);
CREATE INDEX IF NOT EXISTS idx_captchas_ts ON captchas(ts);
CREATE INDEX IF NOT EXISTS idx_quests_ts ON quests(ts);
CREATE INDEX IF NOT EXISTS idx_gambles_ts ON gambles(ts);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);
"""

_INSERT = {
    "commands": "INSERT INTO commands(ts, name, latency_ms, ok, channel, account) "
                "VALUES(?, ?, ?, ?, ?, ?)",
    "cash_snapshots": "INSERT INTO cash_snapshots(ts, balance, delta, account) "
                      "VALUES(?, ?, ?, ?)",
    "captchas": "INSERT INTO captchas(ts, kind, solver, result, confidence, account) "
                "VALUES(?, ?, ?, ?, ?, ?)",
    "quests": "INSERT INTO quests(ts, kind, result, rerolls, account) "
              "VALUES(?, ?, ?, ?, ?)",
    "gambles": "INSERT INTO gambles(ts, game, bet, outcome, net, account) "
               "VALUES(?, ?, ?, ?, ?, ?)",
    "events": "INSERT INTO events(ts, kind, text, priority, meta, account) "
              "VALUES(?, ?, ?, ?, ?, ?)",
}

_DAILY_UPSERT = """
INSERT INTO daily(day, commands, commands_ok, latency_ms, latency_count,
                  cash_delta, cash_last, captchas, captcha_solved,
                  quests, quests_done, gambles, gamble_net, events)
VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(day) DO UPDATE SET
    commands       = daily.commands + excluded.commands,
    commands_ok    = daily.commands_ok + excluded.commands_ok,
    latency_ms     = daily.latency_ms + excluded.latency_ms,
    latency_count  = daily.latency_count + excluded.latency_count,
    cash_delta     = daily.cash_delta + excluded.cash_delta,
    cash_last      = COALESCE(excluded.cash_last, daily.cash_last),
    captchas       = daily.captchas + excluded.captchas,
    captcha_solved = daily.captcha_solved + excluded.captcha_solved,
    quests         = daily.quests + excluded.quests,
    quests_done    = daily.quests_done + excluded.quests_done,
    gambles        = daily.gambles + excluded.gambles,
    gamble_net     = daily.gamble_net + excluded.gamble_net,
    events         = daily.events + excluded.events
"""

_TS_TABLES = ("commands", "cash_snapshots", "captchas", "quests", "gambles",
              "events")
_OK_RESULTS = frozenset({"ok", "solved", "success", "done", "win", "won"})
_OK_SQL = "(" + ", ".join(f"'{value}'" for value in sorted(_OK_RESULTS)) + ")"
_BUCKETS = {"minute": 60_000, "hour": 3_600_000, "day": 86_400_000}


_lock = threading.RLock()
_flush_lock = threading.Lock()
_wake = threading.Event()
_conn: sqlite3.Connection | None = None
_path: str | None = None
_writer: threading.Thread | None = None
_buffer: collections.deque[tuple[str, tuple[Any, ...]]] = collections.deque()
_failed = False
_warned = False
_closed = True
_last_retention = 0.0
_account: str | None = None


def _env_account() -> str:
    """Return the account slug for new rows.

    The environment wins (child processes).  Without it, the selected
    profile names the primary process.  Last resort is ``main``.
    """
    name = str(os.getenv("OWO_ACCOUNT_NAME", "") or "").strip().lower()
    if ACCOUNT_RE.fullmatch(name):
        return name
    with contextlib.suppress(Exception):
        from core import account as account_module

        profile = account_module.select_profile()
        selected = str(getattr(profile, "name", "") or "").strip().lower()
        if ACCOUNT_RE.fullmatch(selected):
            return selected
    return "main"


def current_account() -> str:
    """Return the account slug for new rows."""
    return _account or _env_account()


def _resolve_account(value: Any) -> str:
    """Return one safe account slug for a new row."""
    text = str(value or "").strip().lower()
    if ACCOUNT_RE.fullmatch(text):
        return text
    return current_account()


def _account_filter(account: Any) -> tuple[str, tuple[Any, ...]]:
    """Return a WHERE fragment and params for one account filter."""
    text = str(account or "").strip().lower()
    if text in ("", "all"):
        return "", ()
    return " AND account = ?", (text,)




def _now_ms() -> int:
    """Current UTC time as epoch milliseconds. Tests monkeypatch this."""
    return int(time.time() * 1000)


def _iso(ts_ms: int) -> str:
    moment = datetime.datetime.fromtimestamp(ts_ms / 1000.0, tz=datetime.UTC)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _day_of(ts_ms: int) -> str:
    moment = datetime.datetime.fromtimestamp(ts_ms / 1000.0, tz=datetime.UTC)
    return moment.strftime("%Y-%m-%d")


def _text(value: Any, limit: int) -> str:
    try:
        out = "" if value is None else str(value)
    except Exception:
        return ""
    return out[:limit]


def _num(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _cfg(path: str, default: Any = None) -> Any:
    try:
        return config.get(path, default)
    except Exception:
        return default


def _active() -> bool:
    """True when the module should do work: configured, enabled, healthy."""
    if _closed or _failed:
        return False
    try:
        return bool(_cfg("analytics.enabled", True))
    except Exception:
        return True


def _resolve_path(raw: str) -> str:
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = BASE_DIR / candidate
        try:
            candidate.resolve().relative_to(BASE_DIR.resolve())
        except (OSError, ValueError):
            log.warning(
                "analytics: db_path escapes the bot folder; using analytics.db"
            )
            return str(BASE_DIR / "analytics.db")
    return str(candidate)


def _default_path() -> str:
    return _resolve_path(_text(_cfg("analytics.db_path", "analytics.db"), 500)
                         or "analytics.db")


def _window_start(hours: Any) -> int:
    try:
        span = int(hours)
    except (TypeError, ValueError):
        span = 24
    if span <= 0:
        span = 24
    return _now_ms() - span * 3_600_000




def _migrate_accounts(conn: sqlite3.Connection) -> None:
    """Add the account column to old tables. Rows before tracking read as main."""
    for table in _TS_TABLES:
        columns = [
            str(row[1])
            for row in conn.execute(f"PRAGMA table_info({table})").fetchall()
        ]
        if "account" not in columns:
            conn.execute(
                f"ALTER TABLE {table} "
                "ADD COLUMN account TEXT NOT NULL DEFAULT 'main'"
            )
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_{table}_account_ts "
            f"ON {table}(account, ts)"
        )


def _open_db(path: str) -> sqlite3.Connection:
    parent = Path(path).parent
    if str(parent):
        parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=5.0, check_same_thread=False)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.executescript(_SCHEMA)
        _migrate_accounts(conn)
        conn.execute(
            "INSERT INTO meta(key, value) VALUES('schema_version', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (str(SCHEMA_VERSION),),
        )
        conn.commit()
    except BaseException:
        conn.close()
        raise
    return conn


def _ensure_conn() -> sqlite3.Connection | None:
    """Return the open connection, or open it once. Never raises."""
    global _conn, _path, _failed, _warned
    with _lock:
        if _conn is not None:
            return _conn
        if _closed or _failed:
            return None
        target = _path or _default_path()
        _path = target
        try:
            _conn = _open_db(target)
        except (sqlite3.Error, OSError) as exc:
            _failed = True
            if not _warned:
                _warned = True
                log.warning(
                    "analytics: cannot open %s (%s); analytics disabled",
                    target, exc,
                )
            return None
        return _conn


def _degrade(exc: BaseException) -> None:
    """Stop writing after a database fault. Logs one warning."""
    global _conn, _failed, _warned
    with _lock:
        _failed = True
        conn, _conn = _conn, None
        if not _warned:
            _warned = True
            log.warning("analytics: %s; analytics disabled", exc)
        if conn is not None:
            with contextlib.suppress(sqlite3.Error):
                conn.close()


def _start_writer() -> None:
    global _writer
    with _lock:
        if _writer is not None and _writer.is_alive():
            return
        thread = threading.Thread(
            target=_writer_loop, name="analytics-writer", daemon=True,
        )
        _writer = thread
        thread.start()


def _writer_loop() -> None:
    while True:
        _wake.wait(FLUSH_INTERVAL_S)
        _wake.clear()
        with _lock:
            if _closed:
                return
            pending = bool(_buffer)
        if not pending:
            continue
        conn = _ensure_conn()
        if conn is not None:
            _write_pending(conn)


def _aggregate(rows: list[tuple[str, tuple[Any, ...]]]) -> dict[str, dict]:
    """Build per-day counters from one batch, for the daily table."""
    days: dict[str, dict] = {}
    for table, params in rows:
        day = _day_of(int(params[0]))
        agg = days.get(day)
        if agg is None:
            agg = days[day] = {
                "commands": 0, "commands_ok": 0, "latency_ms": 0.0,
                "latency_count": 0, "cash_delta": 0, "cash_last": None,
                "captchas": 0, "captcha_solved": 0, "quests": 0,
                "quests_done": 0, "gambles": 0, "gamble_net": 0, "events": 0,
            }
        if table == "commands":
            agg["commands"] += 1
            agg["commands_ok"] += 1 if int(params[3]) else 0
            agg["latency_ms"] += float(params[2])
            agg["latency_count"] += 1
        elif table == "cash_snapshots":
            agg["cash_delta"] += int(params[2])
            agg["cash_last"] = int(params[1])
        elif table == "captchas":
            agg["captchas"] += 1
            if _text(params[3], 64).lower() in _OK_RESULTS:
                agg["captcha_solved"] += 1
        elif table == "quests":
            agg["quests"] += 1
            if _text(params[2], 64).lower() in _OK_RESULTS:
                agg["quests_done"] += 1
        elif table == "gambles":
            agg["gambles"] += 1
            agg["gamble_net"] += int(params[4])
        elif table == "events":
            agg["events"] += 1
    return days


def _maybe_retention(conn: sqlite3.Connection) -> None:
    """Delete rows past retention. Runs at most once per hour."""
    global _last_retention
    now = time.time()
    if now - _last_retention < RETENTION_INTERVAL_S:
        return
    _last_retention = now
    try:
        days = max(1, int(_cfg("analytics.retention_days", 90) or 90))
        daily_days = max(1, int(_cfg("analytics.daily_retention_days", 365) or 365))
        now_ms = _now_ms()
        cutoff = now_ms - days * 86_400_000
        daily_cutoff = _day_of(now_ms - daily_days * 86_400_000)
        with conn:
            for table in _TS_TABLES:
                conn.execute(f"DELETE FROM {table} WHERE ts < ?", (cutoff,))
            conn.execute("DELETE FROM daily WHERE day < ?", (daily_cutoff,))
    except (sqlite3.Error, TypeError, ValueError) as exc:
        log.warning("analytics: retention failed (%s)", exc)


def _write_rows(conn: sqlite3.Connection,
                rows: list[tuple[str, tuple[Any, ...]]]) -> bool:
    """Write rows. Return True only after the commit succeeds."""
    global _warned
    try:
        with conn:
            for table, params in rows:
                conn.execute(_INSERT[table], params)
            for day, agg in _aggregate(rows).items():
                conn.execute(_DAILY_UPSERT, (
                    day, agg["commands"], agg["commands_ok"], agg["latency_ms"],
                    agg["latency_count"], agg["cash_delta"], agg["cash_last"],
                    agg["captchas"], agg["captcha_solved"], agg["quests"],
                    agg["quests_done"], agg["gambles"], agg["gamble_net"],
                    agg["events"],
                ))
    except sqlite3.OperationalError as exc:
        if not _warned:
            _warned = True
            log.warning("analytics: write failed (%s); rows kept for retry", exc)
        return False
    except sqlite3.Error as exc:
        _degrade(exc)
        return False
    _maybe_retention(conn)
    return True


def _write_pending(conn: sqlite3.Connection) -> None:
    """Write the whole buffer. Clear saved rows only after the write succeeds."""
    global _buffer
    with _flush_lock:
        with _lock:
            if _closed or _failed:
                return
            rows = list(_buffer)
        if not rows:
            return
        if not _write_rows(conn, rows):
            return
        saved = {id(row) for row in rows}
        with _lock:
            _buffer = collections.deque(
                row for row in _buffer if id(row) not in saved
            )


def _push(table: str, params: tuple[Any, ...]) -> None:
    """Append one row to the buffer. Never raises, never blocks."""
    try:
        if not _active():
            return
        with _lock:
            if len(_buffer) >= BUFFER_MAX:
                _buffer.popleft()
            _buffer.append((table, params))
            pending = len(_buffer)
        _start_writer()
        if pending >= BATCH_ROWS:
            _wake.set()
    except Exception:
        log.debug("analytics: dropped a %s row", table, exc_info=True)


def _read(sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
    if not _active():
        return []
    conn = _ensure_conn()
    if conn is None:
        return []
    with _lock:
        try:
            return conn.execute(sql, params).fetchall()
        except sqlite3.Error as exc:
            _degrade(exc)
            return []


def _read_one(sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Row | None:
    rows = _read(sql, params)
    return rows[0] if rows else None




def configure(path: str | None = None) -> None:
    """Select the database file. Opens it on the first write or read.

    A second call with the same path keeps the open connection. A different
    path flushes and closes the old one. Never raises.
    """
    global _path, _closed, _failed, _warned, _last_retention, _account
    _account = _env_account()
    try:
        raw = path if path is not None else _cfg("analytics.db_path",
                                                 "analytics.db")
        target = _resolve_path(_text(raw, 500) or "analytics.db")
    except Exception:
        target = _resolve_path("analytics.db")

    with _lock:
        if _path == target and _conn is not None and not _closed:
            return
        open_conn = _conn is not None
        changed = _path != target
    if open_conn:
        try:
            close()
        except Exception:
            log.debug("analytics: close before reconfigure failed",
                      exc_info=True)
    with _lock:
        if changed:
            _buffer.clear()
            _last_retention = 0.0
        _path = target
        _closed = False
        _failed = False
        _warned = False


def flush() -> None:
    """Force a write of the buffer. Blocking; bounded by one batch."""
    if not _active():
        return
    conn = _ensure_conn()
    if conn is None:
        return
    _write_pending(conn)


def close() -> None:
    """Flush, stop the writer and close the connection. Never raises."""
    global _conn, _closed, _writer
    try:
        flush()
    except Exception:
        log.debug("analytics: flush on close failed", exc_info=True)
    thread: threading.Thread | None
    with _flush_lock:
        with _lock:
            _closed = True
            _wake.set()
            conn, _conn = _conn, None
            thread, _writer = _writer, None
            _buffer.clear()
        if conn is not None:
            with contextlib.suppress(sqlite3.Error):
                conn.close()
    if thread is not None and thread is not threading.current_thread():
        thread.join(timeout=1.0)


def schema_version() -> int:
    """Return the schema version stored in the database, or 0."""
    row = _read_one("SELECT value FROM meta WHERE key = 'schema_version'")
    if row is None:
        return 0
    try:
        return int(row["value"])
    except (TypeError, ValueError):
        return 0




def record_command(name: str, latency_ms: float, ok: bool,
                   channel: str = "", account: str | None = None) -> None:
    """Record one sent command and its reply latency."""
    _push("commands", (
        _now_ms(), _text(name, 120), _num(latency_ms), 1 if ok else 0,
        _text(channel, 64), _resolve_account(account),
    ))


def record_cash(balance: int, delta: int = 0,
                account: str | None = None) -> None:
    """Record a cash balance and the change since the previous reading."""
    _push("cash_snapshots", (
        _now_ms(), _int(balance), _int(delta), _resolve_account(account),
    ))


def record_captcha(kind: str, solver: str, result: str,
                   confidence: float | None = None,
                   account: str | None = None) -> None:
    """Record one captcha attempt."""
    _push("captchas", (
        _now_ms(), _text(kind, 64), _text(solver, 64), _text(result, 64),
        None if confidence is None else _num(confidence),
        _resolve_account(account),
    ))


def record_quest(kind: str, result: str, rerolls: int = 0,
                 account: str | None = None) -> None:
    """Record one quest outcome and its reroll count."""
    _push("quests", (
        _now_ms(), _text(kind, 64), _text(result, 64), _int(rerolls),
        _resolve_account(account),
    ))


def record_gamble(game: str, bet: int, outcome: str, net: int,
                  account: str | None = None) -> None:
    """Record one gamble: game, stake, outcome word and net cowoncy."""
    _push("gambles", (
        _now_ms(), _text(game, 64), _int(bet), _text(outcome, 32), _int(net),
        _resolve_account(account),
    ))


def record_event(kind: str, text: str, priority: str,
                 meta: dict | None = None,
                 account: str | None = None) -> None:
    """Record one dashboard event. ``meta`` is stored as JSON."""
    payload = "{}"
    if meta:
        try:
            payload = json.dumps(meta, default=str, ensure_ascii=False)
        except (TypeError, ValueError):
            payload = "{}"
    _push("events", (
        _now_ms(), _text(kind, 64), _text(text, 2000), _text(priority, 16),
        payload[:4000], _resolve_account(account),
    ))


def start_session(account: str = "main", version: str = "") -> int:
    """Open a session row and return its id, or 0 on failure."""
    if not _active():
        return 0
    conn = _ensure_conn()
    if conn is None:
        return 0
    with _flush_lock, _lock:
        try:
            cursor = conn.execute(
                "INSERT INTO sessions(started_at, account, version) "
                "VALUES(?, ?, ?)",
                (_now_ms(), _resolve_account(account), _text(version, 32)),
            )
            conn.commit()
            return int(cursor.lastrowid or 0)
        except sqlite3.Error as exc:
            _degrade(exc)
            return 0


def end_session(session_id: int) -> None:
    """Stamp the end time of a session. A missing or zero id is ignored."""
    try:
        if not _active() or not session_id:
            return
        conn = _ensure_conn()
        if conn is None:
            return
        with _flush_lock, _lock:
            conn.execute(
                "UPDATE sessions SET ended_at = ? "
                "WHERE id = ? AND ended_at IS NULL",
                (_now_ms(), int(session_id)),
            )
            conn.commit()
    except (sqlite3.Error, TypeError, ValueError) as exc:
        if isinstance(exc, sqlite3.Error):
            _degrade(exc)
        else:
            log.debug("analytics: end_session ignored %r", session_id)




def cash_series(hours: int = 24, bucket: str = "hour",
                account: str | None = None) -> list[dict]:
    """Balance of the last snapshot in each bucket: [{"t": iso, "balance": n}]."""
    size = _BUCKETS.get(_text(bucket, 16).lower(), _BUCKETS["hour"])
    fragment, params = _account_filter(account)
    rows = _read(
        "SELECT ts, balance, account FROM cash_snapshots WHERE ts >= ?"
        + fragment + " "
        "ORDER BY ts ASC, id ASC",
        (_window_start(hours), *params),
    )
    if params:
        latest: dict[int, int] = {}
        for row in rows:
            latest[int(row["ts"]) // size] = int(row["balance"])
        return [
            {"t": _iso(key * size), "balance": balance}
            for key, balance in sorted(latest.items())
        ]
    by_account: dict[str, list[tuple[int, int]]] = {}
    for row in rows:
        name = str(row["account"] or "main")
        by_account.setdefault(name, []).append(
            (int(row["ts"]), int(row["balance"]))
        )
    if not by_account:
        return []
    first_ts = min(points[0][0] for points in by_account.values())
    last_ts = max(points[-1][0] for points in by_account.values())
    out: list[dict] = []
    bucket_key = first_ts // size
    while bucket_key * size <= last_ts:
        bucket_end = (bucket_key + 1) * size - 1
        total = 0
        seen = False
        for points in by_account.values():
            balance = None
            for ts_ms, value in points:
                if ts_ms <= bucket_end:
                    balance = value
                else:
                    break
            if balance is not None:
                total += balance
                seen = True
        if seen:
            out.append({"t": _iso(bucket_key * size), "balance": total})
        bucket_key += 1
    return out


def command_buckets(hours: int = 24, account: str | None = None) -> list[dict]:
    """Per time bucket: commands, ok, hunts (wh) and battles (wb).

    Buckets are one hour for a window up to 72 hours, one day above that.
    """
    try:
        span = int(hours)
    except (TypeError, ValueError):
        span = 24
    if span <= 0:
        span = 24
    span = min(span, 8760)
    size = _BUCKETS["hour"] if span <= 72 else _BUCKETS["day"]
    fragment, params = _account_filter(account)
    rows = _read(
        "SELECT ts, name, ok FROM commands WHERE ts >= ?" + fragment
        + " ORDER BY ts ASC",
        (_window_start(span), *params),
    )
    buckets: dict[int, dict] = {}
    for row in rows:
        key = int(row["ts"]) // size
        bucket = buckets.get(key)
        if bucket is None:
            bucket = buckets[key] = {
                "t": _iso(key * size),
                "commands": 0,
                "ok": 0,
                "hunts": 0,
                "battles": 0,
            }
        bucket["commands"] += 1
        bucket["ok"] += int(row["ok"] or 0)
        name = str(row["name"]).lower()
        if name == "wh":
            bucket["hunts"] += 1
        elif name == "wb":
            bucket["battles"] += 1
    return [buckets[key] for key in sorted(buckets)]


def command_stats(hours: int = 24, account: str | None = None) -> list[dict]:
    """Per command name: count, ok, avg latency. Ordered by count, limit 50."""
    fragment, params = _account_filter(account)
    rows = _read(
        "SELECT name, COUNT(*) AS n, COALESCE(SUM(ok), 0) AS ok, "
        "COALESCE(AVG(latency_ms), 0) AS lat FROM commands WHERE ts >= ?"
        + fragment +
        " GROUP BY name ORDER BY n DESC, name ASC LIMIT 50",
        (_window_start(hours), *params),
    )
    return [
        {
            "name": row["name"],
            "count": int(row["n"]),
            "ok": int(row["ok"]),
            "avg_latency_ms": round(float(row["lat"]), 3),
        }
        for row in rows
    ]


def captcha_stats(hours: int = 24, account: str | None = None) -> list[dict]:
    """Per kind and solver: count, solved, avg confidence."""
    fragment, params = _account_filter(account)
    rows = _read(
        "SELECT kind, solver, COUNT(*) AS n, "
        f"COALESCE(SUM(CASE WHEN lower(result) IN {_OK_SQL} THEN 1 ELSE 0 END), 0) AS solved, "
        "AVG(confidence) AS conf FROM captchas WHERE ts >= ?" + fragment + " "
        "GROUP BY kind, solver ORDER BY n DESC, kind ASC, solver ASC",
        (_window_start(hours), *params),
    )
    return [
        {
            "kind": row["kind"],
            "solver": row["solver"],
            "count": int(row["n"]),
            "solved": int(row["solved"]),
            "avg_confidence": (None if row["conf"] is None
                               else round(float(row["conf"]), 3)),
        }
        for row in rows
    ]


def captcha_totals(hours: int = 168, account: str | None = None) -> dict:
    """Return total, solved, and per-kind and per-solver counts."""
    fragment, params = _account_filter(account)
    start = _window_start(hours)
    row = _read_one(
        "SELECT COUNT(*) AS n, "
        f"COALESCE(SUM(CASE WHEN lower(result) IN {_OK_SQL} THEN 1 ELSE 0 END), 0) AS solved "
        "FROM captchas WHERE ts >= ?" + fragment,
        (start, *params),
    )
    total = int(row["n"]) if row else 0
    solved = int(row["solved"]) if row else 0
    by_kind_rows = _read(
        "SELECT kind, COUNT(*) AS n, "
        f"COALESCE(SUM(CASE WHEN lower(result) IN {_OK_SQL} THEN 1 ELSE 0 END), 0) AS solved "
        "FROM captchas WHERE ts >= ?" + fragment + " "
        "GROUP BY kind ORDER BY n DESC, kind ASC",
        (start, *params),
    )
    by_solver_rows = _read(
        "SELECT solver, COUNT(*) AS n, "
        f"COALESCE(SUM(CASE WHEN lower(result) IN {_OK_SQL} THEN 1 ELSE 0 END), 0) AS solved "
        "FROM captchas WHERE ts >= ?" + fragment + " "
        "GROUP BY solver ORDER BY n DESC, solver ASC",
        (start, *params),
    )
    return {
        "total": total,
        "solved": solved,
        "by_kind": [
            {"kind": r["kind"], "count": int(r["n"]), "solved": int(r["solved"])}
            for r in by_kind_rows
        ],
        "by_solver": [
            {"solver": r["solver"], "count": int(r["n"]), "solved": int(r["solved"])}
            for r in by_solver_rows
        ],
    }


def captcha_account_stats(hours: int = 168) -> list[dict]:
    """Per account: count, solved, and avg confidence."""
    rows = _read(
        "SELECT account, COUNT(*) AS n, "
        f"COALESCE(SUM(CASE WHEN lower(result) IN {_OK_SQL} THEN 1 ELSE 0 END), 0) AS solved, "
        "AVG(confidence) AS conf FROM captchas WHERE ts >= ? "
        "GROUP BY account ORDER BY n DESC, account ASC",
        (_window_start(hours),),
    )
    return [
        {
            "account": row["account"],
            "count": int(row["n"]),
            "solved": int(row["solved"]),
            "avg_confidence": (None if row["conf"] is None
                               else round(float(row["conf"]), 3)),
        }
        for row in rows
    ]


def captcha_recent(
    limit: int = 20, account: str | None = None, hours: int | None = None
) -> list[dict]:
    """Return the most recent captcha rows, newest first."""
    try:
        cap = int(limit)
    except (TypeError, ValueError):
        cap = 20
    cap = max(1, min(cap, 500))
    fragment, params = _account_filter(account)
    if hours is None:
        where = "WHERE 1=1"
        where_params: tuple = ()
    else:
        where = "WHERE ts >= ?"
        where_params = (_window_start(hours),)
    rows = _read(
        "SELECT ts, kind, solver, result, confidence, account FROM captchas "
        + where + fragment + " ORDER BY ts DESC, id DESC LIMIT ?",
        (*where_params, *params, cap),
    )
    return [
        {
            "ts": int(row["ts"]),
            "kind": row["kind"],
            "solver": row["solver"],
            "result": row["result"],
            "confidence": (None if row["confidence"] is None
                           else round(float(row["confidence"]), 3)),
            "account": row["account"],
        }
        for row in rows
    ]


def captcha_hourly(hours: int = 24, account: str | None = None) -> list[dict]:
    """Per hour bucket: count and solved. Hour is the bucket start in epoch ms."""
    fragment, params = _account_filter(account)
    start = _window_start(hours)
    rows = _read(
        "SELECT (ts / 3600000) * 3600000 AS hour, COUNT(*) AS n, "
        f"COALESCE(SUM(CASE WHEN lower(result) IN {_OK_SQL} THEN 1 ELSE 0 END), 0) AS solved "
        "FROM captchas WHERE ts >= ?" + fragment + " "
        "GROUP BY hour ORDER BY hour ASC",
        (start, *params),
    )
    by_hour = {
        int(row["hour"]): {
            "hour": int(row["hour"]),
            "count": int(row["n"]),
            "solved": int(row["solved"]),
        }
        for row in rows
    }
    now = _now_ms()
    last = now - now % 3_600_000
    filled: list[dict] = []
    hour = start - start % 3_600_000
    while hour <= last:
        filled.append(by_hour.get(hour, {"hour": hour, "count": 0, "solved": 0}))
        hour += 3_600_000
    return filled


def quest_stats(hours: int = 24, account: str | None = None) -> list[dict]:
    """Per quest kind: count, done, total rerolls."""
    fragment, params = _account_filter(account)
    rows = _read(
        "SELECT kind, COUNT(*) AS n, "
        f"COALESCE(SUM(CASE WHEN lower(result) IN {_OK_SQL} THEN 1 ELSE 0 END), 0) AS done, "
        "COALESCE(SUM(rerolls), 0) AS rerolls FROM quests WHERE ts >= ?"
        + fragment + " "
        "GROUP BY kind ORDER BY n DESC, kind ASC",
        (_window_start(hours), *params),
    )
    return [
        {
            "kind": row["kind"],
            "count": int(row["n"]),
            "done": int(row["done"]),
            "rerolls": int(row["rerolls"]),
        }
        for row in rows
    ]


def gamble_stats(hours: int = 24, account: str | None = None) -> list[dict]:
    """Per game: count, wins, total stake, net cowoncy."""
    fragment, params = _account_filter(account)
    rows = _read(
        "SELECT game, COUNT(*) AS n, "
        f"COALESCE(SUM(CASE WHEN lower(outcome) IN {_OK_SQL} THEN 1 ELSE 0 END), 0) AS wins, "
        "COALESCE(SUM(bet), 0) AS bet, COALESCE(SUM(net), 0) AS net "
        "FROM gambles WHERE ts >= ?" + fragment + " "
        "GROUP BY game ORDER BY n DESC, game ASC",
        (_window_start(hours), *params),
    )
    return [
        {
            "game": row["game"],
            "count": int(row["n"]),
            "wins": int(row["wins"]),
            "bet": int(row["bet"]),
            "net": int(row["net"]),
        }
        for row in rows
    ]


def totals(account: str | None = None) -> dict:
    """Lifetime counters for the dashboard header."""
    fragment, fparams = _account_filter(account)
    where = " WHERE 1=1" + fragment
    result: dict[str, Any] = {
        "sessions": 0, "commands": 0, "commands_ok": 0, "avg_latency_ms": 0.0,
        "cash_now": 0, "cash_24h_delta": 0,
        "captchas": 0, "captcha_solved": 0,
        "quests": 0, "quests_done": 0,
        "gambles": 0, "gamble_net": 0,
        "first_ts": None, "last_ts": None,
    }

    if str(account or "").strip().lower() in ("", "all"):
        sessions = _read_one("SELECT COUNT(*) AS n FROM sessions")
    else:
        sessions = _read_one(
            "SELECT COUNT(*) AS n FROM sessions" + where, fparams,
        )
    if sessions is not None:
        result["sessions"] = int(sessions["n"])

    commands = _read_one(
        "SELECT COUNT(*) AS n, COALESCE(SUM(ok), 0) AS ok, "
        "COALESCE(AVG(latency_ms), 0) AS lat FROM commands" + where,
        fparams,
    )
    if commands is not None:
        result["commands"] = int(commands["n"])
        result["commands_ok"] = int(commands["ok"])
        result["avg_latency_ms"] = round(float(commands["lat"]), 3)

    captchas = _read_one(
        "SELECT COUNT(*) AS n, "
        f"COALESCE(SUM(CASE WHEN lower(result) IN {_OK_SQL} THEN 1 ELSE 0 END), 0) AS ok "
        "FROM captchas" + where,
        fparams,
    )
    if captchas is not None:
        result["captchas"] = int(captchas["n"])
        result["captcha_solved"] = int(captchas["ok"])

    quests = _read_one(
        "SELECT COUNT(*) AS n, "
        f"COALESCE(SUM(CASE WHEN lower(result) IN {_OK_SQL} THEN 1 ELSE 0 END), 0) AS ok "
        "FROM quests" + where,
        fparams,
    )
    if quests is not None:
        result["quests"] = int(quests["n"])
        result["quests_done"] = int(quests["ok"])

    gambles = _read_one(
        "SELECT COUNT(*) AS n, COALESCE(SUM(net), 0) AS net FROM gambles" + where,
        fparams,
    )
    if gambles is not None:
        result["gambles"] = int(gambles["n"])
        result["gamble_net"] = int(gambles["net"])

    cutoff = _now_ms() - 86_400_000
    if fparams:
        last = _read_one(
            "SELECT balance FROM cash_snapshots" + where
            + " ORDER BY ts DESC, id DESC LIMIT 1",
            fparams,
        )
        if last is not None:
            result["cash_now"] = int(last["balance"])
        base = _read_one(
            "SELECT balance FROM cash_snapshots WHERE ts <= ?" + fragment + " "
            "ORDER BY ts DESC, id DESC LIMIT 1",
            (cutoff, *fparams),
        )
        if base is None:
            base = _read_one(
                "SELECT balance FROM cash_snapshots WHERE ts >= ?" + fragment + " "
                "ORDER BY ts ASC, id ASC LIMIT 1",
                (cutoff, *fparams),
            )
        if base is not None:
            result["cash_24h_delta"] = int(result["cash_now"]) - int(base["balance"])
    else:
        latest_by_account: dict[str, int] = {}
        for row in _read(
            "SELECT account, balance FROM cash_snapshots "
            "ORDER BY ts ASC, id ASC"
        ):
            latest_by_account[str(row["account"] or "main")] = int(row["balance"])
        result["cash_now"] = sum(latest_by_account.values())
        delta_total = 0
        for name, latest_balance in latest_by_account.items():
            base = _read_one(
                "SELECT balance FROM cash_snapshots WHERE ts <= ? AND account = ? "
                "ORDER BY ts DESC, id DESC LIMIT 1",
                (cutoff, name),
            )
            if base is None:
                base = _read_one(
                    "SELECT balance FROM cash_snapshots WHERE ts >= ? AND account = ? "
                    "ORDER BY ts ASC, id ASC LIMIT 1",
                    (cutoff, name),
                )
            if base is not None:
                delta_total += latest_balance - int(base["balance"])
        result["cash_24h_delta"] = delta_total

    firsts: list[int] = []
    lasts: list[int] = []
    for table in _TS_TABLES:
        row = _read_one(
            f"SELECT MIN(ts) AS a, MAX(ts) AS b FROM {table}" + where, fparams,
        )
        if row is not None and row["a"] is not None:
            firsts.append(int(row["a"]))
            lasts.append(int(row["b"]))
    if firsts:
        result["first_ts"] = _iso(min(firsts))
        result["last_ts"] = _iso(max(lasts))
    return result


def _daily_from_raw(days: int, account: str) -> list[dict]:
    """Build per-day counters from raw rows for one account."""
    cutoff = _now_ms() - days * 86_400_000
    params = (cutoff, account)
    grouped: dict[str, dict] = {}

    def slot(day: str) -> dict:
        return grouped.setdefault(day, {
            "commands": 0, "commands_ok": 0, "latency_ms": 0.0,
            "latency_count": 0, "cash_delta": 0, "cash_last": None,
            "captchas": 0, "captcha_solved": 0, "quests": 0,
            "quests_done": 0, "gambles": 0, "gamble_net": 0, "events": 0,
        })

    for row in _read(
        "SELECT ts, latency_ms, ok FROM commands WHERE ts >= ? AND account = ? "
        "ORDER BY ts ASC", params,
    ):
        agg = slot(_day_of(int(row["ts"])))
        agg["commands"] += 1
        agg["commands_ok"] += int(row["ok"] or 0)
        agg["latency_ms"] += float(row["latency_ms"] or 0)
        agg["latency_count"] += 1
    for row in _read(
        "SELECT ts, balance, delta FROM cash_snapshots "
        "WHERE ts >= ? AND account = ? ORDER BY ts ASC, id ASC", params,
    ):
        agg = slot(_day_of(int(row["ts"])))
        agg["cash_delta"] += int(row["delta"] or 0)
        agg["cash_last"] = int(row["balance"])
    for row in _read(
        "SELECT ts, result FROM captchas WHERE ts >= ? AND account = ? "
        "ORDER BY ts ASC", params,
    ):
        agg = slot(_day_of(int(row["ts"])))
        agg["captchas"] += 1
        if _text(row["result"], 64).lower() in _OK_RESULTS:
            agg["captcha_solved"] += 1
    for row in _read(
        "SELECT ts, result FROM quests WHERE ts >= ? AND account = ? "
        "ORDER BY ts ASC", params,
    ):
        agg = slot(_day_of(int(row["ts"])))
        agg["quests"] += 1
        if _text(row["result"], 64).lower() in _OK_RESULTS:
            agg["quests_done"] += 1
    for row in _read(
        "SELECT ts, net FROM gambles WHERE ts >= ? AND account = ? "
        "ORDER BY ts ASC", params,
    ):
        agg = slot(_day_of(int(row["ts"])))
        agg["gambles"] += 1
        agg["gamble_net"] += int(row["net"] or 0)
    for row in _read(
        "SELECT ts FROM events WHERE ts >= ? AND account = ? ORDER BY ts ASC",
        params,
    ):
        slot(_day_of(int(row["ts"])))["events"] += 1

    out: list[dict] = []
    for day in sorted(grouped)[-days:]:
        agg = grouped[day]
        count = agg["latency_count"]
        out.append({
            "day": day,
            "commands": agg["commands"],
            "commands_ok": agg["commands_ok"],
            "avg_latency_ms": (round(float(agg["latency_ms"]) / count, 3)
                               if count else 0.0),
            "cash_delta": agg["cash_delta"],
            "cash_last": agg["cash_last"],
            "captchas": agg["captchas"],
            "captcha_solved": agg["captcha_solved"],
            "quests": agg["quests"],
            "quests_done": agg["quests_done"],
            "gambles": agg["gambles"],
            "gamble_net": agg["gamble_net"],
            "events": agg["events"],
        })
    return out


def daily_totals(days: int = 30, account: str | None = None) -> list[dict]:
    """Per-day counters, oldest first. One account reads raw rows."""
    try:
        span = max(1, int(days))
    except (TypeError, ValueError):
        span = 30
    cleaned = str(account or "").strip().lower()
    if cleaned and cleaned != "all":
        return _daily_from_raw(span, cleaned)
    rows = _read("SELECT * FROM daily ORDER BY day DESC LIMIT ?", (span,))
    out: list[dict] = []
    for row in reversed(rows):
        count = int(row["latency_count"])
        out.append({
            "day": row["day"],
            "commands": int(row["commands"]),
            "commands_ok": int(row["commands_ok"]),
            "avg_latency_ms": (round(float(row["latency_ms"]) / count, 3)
                               if count else 0.0),
            "cash_delta": int(row["cash_delta"]),
            "cash_last": (None if row["cash_last"] is None
                          else int(row["cash_last"])),
            "captchas": int(row["captchas"]),
            "captcha_solved": int(row["captcha_solved"]),
            "quests": int(row["quests"]),
            "quests_done": int(row["quests_done"]),
            "gambles": int(row["gambles"]),
            "gamble_net": int(row["gamble_net"]),
            "events": int(row["events"]),
        })
    return out


def known_accounts() -> list[str]:
    """Return sorted account slugs that appear in history rows."""
    names: set[str] = set()
    for sql in (
        "SELECT DISTINCT account FROM sessions",
        "SELECT DISTINCT account FROM commands",
        "SELECT DISTINCT account FROM cash_snapshots",
    ):
        for row in _read(sql):
            text = str(row["account"] or "").strip().lower()
            if ACCOUNT_RE.fullmatch(text):
                names.add(text)
    return sorted(names)


def account_stats(hours: int = 24) -> list[dict]:
    """Return window counters for each known account, richest first."""
    start = _window_start(hours)
    rows: list[dict] = []

    def _as_dict(row) -> dict:
        return dict(row) if row is not None else {}

    for name in known_accounts():
        commands = _as_dict(_read_one(
            "SELECT COUNT(*) AS n, COALESCE(SUM(ok), 0) AS ok FROM commands "
            "WHERE ts >= ? AND account = ?", (start, name),
        ))
        hunts = _as_dict(_read_one(
            "SELECT COUNT(*) AS n FROM commands "
            "WHERE ts >= ? AND account = ? AND lower(name) = 'wh'",
            (start, name),
        ))
        battles = _as_dict(_read_one(
            "SELECT COUNT(*) AS n FROM commands "
            "WHERE ts >= ? AND account = ? AND lower(name) = 'wb'",
            (start, name),
        ))
        last_cash = _read_one(
            "SELECT balance FROM cash_snapshots WHERE account = ? "
            "ORDER BY ts DESC, id DESC LIMIT 1", (name,),
        )
        series = _read(
            "SELECT balance FROM cash_snapshots WHERE ts >= ? AND account = ? "
            "ORDER BY ts ASC, id ASC", (start, name),
        )
        base_cash = _read_one(
            "SELECT balance FROM cash_snapshots WHERE ts <= ? AND account = ? "
            "ORDER BY ts DESC, id DESC LIMIT 1", (start, name),
        )
        captchas = _as_dict(_read_one(
            "SELECT COUNT(*) AS n, "
            f"COALESCE(SUM(CASE WHEN lower(result) IN {_OK_SQL} THEN 1 ELSE 0 END), 0) AS ok "
            "FROM captchas WHERE ts >= ? AND account = ?", (start, name),
        ))
        quests = _as_dict(_read_one(
            "SELECT COUNT(*) AS n, "
            f"COALESCE(SUM(CASE WHEN lower(result) IN {_OK_SQL} THEN 1 ELSE 0 END), 0) AS done "
            "FROM quests WHERE ts >= ? AND account = ?", (start, name),
        ))
        gambles = _as_dict(_read_one(
            "SELECT COUNT(*) AS n, COALESCE(SUM(net), 0) AS net FROM gambles "
            "WHERE ts >= ? AND account = ?", (start, name),
        ))
        cash_now = int(last_cash["balance"]) if last_cash is not None else 0
        cash_delta = 0
        if base_cash is not None and last_cash is not None:
            cash_delta = cash_now - int(base_cash["balance"])
        elif len(series) >= 2:
            cash_delta = int(series[-1]["balance"]) - int(series[0]["balance"])
        rows.append({
            "account": name,
            "commands": int(commands.get("n") or 0),
            "commands_ok": int(commands.get("ok") or 0),
            "hunts": int(hunts.get("n") or 0),
            "battles": int(battles.get("n") or 0),
            "cash_now": cash_now,
            "cash_delta": cash_delta,
            "captchas": int(captchas.get("n") or 0),
            "captcha_solved": int(captchas.get("ok") or 0),
            "quests": int(quests.get("n") or 0),
            "quests_done": int(quests.get("done") or 0),
            "gambles": int(gambles.get("n") or 0),
            "gamble_net": int(gambles.get("net") or 0),
        })
    rows.sort(key=lambda row: (-row["cash_now"], row["account"]))
    return rows
