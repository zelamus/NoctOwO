"""Tests for the dashboard and atomic write review fixes."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
from types import SimpleNamespace
from unittest import mock

import pytest

from cogs import analytics, schedule, secrets
from core import account
from core.atomic import write_atomic


def test_write_atomic_writes_content_and_syncs(tmp_path, monkeypatch):
    syncs: list[int] = []

    def record_fsync(handle):
        syncs.append(handle)

    monkeypatch.setattr("core.atomic.os.fsync", record_fsync)
    target = tmp_path / "note.txt"

    def write_content(handle):
        handle.write("hello\n")

    result = write_atomic(target, write_content)

    assert result == target
    assert target.read_text(encoding="utf-8") == "hello\n"
    assert len(syncs) >= 2


def test_write_atomic_failure_keeps_old_target(tmp_path):
    target = tmp_path / "note.txt"
    target.write_text("old\n", encoding="utf-8")

    def write_partial(handle):
        handle.write("partial\n")
        raise RuntimeError("write failed")

    with pytest.raises(RuntimeError):
        write_atomic(target, write_partial)

    assert target.read_text(encoding="utf-8") == "old\n"
    assert [item.name for item in tmp_path.iterdir()] == ["note.txt"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX mode check")
def test_write_atomic_sets_file_mode(tmp_path):
    target = tmp_path / "secret.txt"
    write_atomic(target, "secret\n", file_mode=0o600)
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert target.read_text(encoding="utf-8") == "secret\n"


def test_schedule_save_round_trip(tmp_path):
    target = tmp_path / "schedule.json"
    week = schedule.Week(enabled=True, color="#2F9E8F")
    schedule.save({"acct": week}, target)
    loaded = schedule.load(target)
    assert loaded["acct"].enabled is True
    assert loaded["acct"].color == "#2F9E8F"
    assert [item.suffix for item in tmp_path.iterdir()] == [".json"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX mode check")
def test_account_save_sets_owner_only_mode(tmp_path):
    target = tmp_path / "accounts.json"
    profile = account.Profile(
        name="primary",
        token="x" * 60,
        channel_id=123,
        dashboard_port=8080,
    )
    account.save([profile], target)
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data[0]["name"] == "primary"
    assert data[0]["channel_id"] == 123


@pytest.mark.skipif(os.name != "posix", reason="POSIX mode check")
def test_secrets_write_lines_uses_atomic_helper(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    monkeypatch.setattr(secrets, "env_path", lambda: env_file)
    secrets._write_lines(["A=1", "B=2"], False)
    assert env_file.read_text(encoding="utf-8") == "A=1\nB=2\n"
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600


@pytest.mark.asyncio
async def test_status_serializes_once_and_keeps_304(monkeypatch):
    import cogs.dashboard as dash
    from cogs.dashboard import DashboardServer

    cog = DashboardServer(mock.MagicMock(), require_setup=False)

    async def fake_snapshot():
        return {"cycle": 7, "configured": True}

    cog._local_snapshot = fake_snapshot
    cog.access_open = lambda request: True

    real_dumps = dash.json.dumps
    call_count = 0

    def counting_dumps(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        return real_dumps(*args, **kwargs)

    monkeypatch.setattr(dash.json, "dumps", counting_dumps)

    first = await cog.handle_status_json(SimpleNamespace(headers={}))
    assert first.status == 200
    assert call_count == 1
    body = json.loads(first.text)
    assert body["cycle"] == 7
    assert "_timestamp" in body
    stamp = float(first.headers["X-Snapshot-Timestamp"])
    assert abs(body["_timestamp"] - stamp) < 0.002

    expected_body = real_dumps(
        {"cycle": 7, "configured": True}, default=str, separators=(",", ":")
    )
    expected_etag = hashlib.sha1(
        expected_body.encode(), usedforsecurity=False
    ).hexdigest()
    assert first.headers["ETag"] == expected_etag

    second = await cog.handle_status_json(
        SimpleNamespace(headers={"If-None-Match": expected_etag})
    )
    assert second.status == 304
    assert call_count == 2
    assert second.headers["ETag"] == expected_etag
    assert second.headers["Cache-Control"] == "no-cache"
    assert "X-Snapshot-Timestamp" in second.headers


@pytest.mark.asyncio
async def test_admin_middleware_blocks_gated_paths():
    import cogs.dashboard as dash
    from cogs.dashboard import DashboardServer

    cog = DashboardServer(mock.MagicMock(), require_setup=False)
    called: list[str] = []

    async def handler(request):
        from aiohttp import web

        called.append(request.path)
        return web.Response(text="ok")

    def fake_request(path):
        return SimpleNamespace(
            path=path, app={dash._DASHBOARD_APP_KEY: cog}
        )

    cog.access_open = lambda request: False
    denied = await dash._admin_middleware(
        fake_request("/api/admin/action"), handler
    )
    assert denied.status == 403
    assert json.loads(denied.text) == {"error": "not allowed"}
    assert called == []

    for path in ("/api/admin/state", "/api/admin/unlock", "/api/status"):
        allowed = await dash._admin_middleware(fake_request(path), handler)
        assert allowed.status == 200
    assert called == ["/api/admin/state", "/api/admin/unlock", "/api/status"]

    cog.access_open = lambda request: True
    opened = await dash._admin_middleware(
        fake_request("/api/admin/action"), handler
    )
    assert opened.status == 200


def test_analytics_keeps_rows_until_write_succeeds(tmp_path):
    db_path = tmp_path / "analytics.db"
    analytics.configure(str(db_path))
    try:
        analytics.record_command("wh", 1.0, True)
        conn = analytics._ensure_conn()
        assert conn is not None
        assert len(analytics._buffer) == 1

        real_write_rows = analytics._write_rows
        analytics._write_rows = lambda conn_arg, rows: False
        try:
            analytics._write_pending(conn)
        finally:
            analytics._write_rows = real_write_rows

        assert len(analytics._buffer) == 1

        analytics.flush()
        assert len(analytics._buffer) == 0
    finally:
        analytics.close()

    check = sqlite3.connect(str(db_path))
    try:
        count = check.execute("SELECT COUNT(*) FROM commands").fetchone()[0]
    finally:
        check.close()
    assert count == 1


def test_analytics_retries_after_transient_write_fault(tmp_path):
    db_path = tmp_path / "analytics.db"
    analytics.configure(str(db_path))
    try:
        analytics.record_command("wh", 1.0, True)
        assert len(analytics._buffer) == 1

        class FaultConn:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def execute(self, *args):
                raise sqlite3.OperationalError("database is locked")

        analytics._write_pending(FaultConn())

        assert analytics._failed is False
        assert len(analytics._buffer) == 1

        analytics.flush()
        assert len(analytics._buffer) == 0
    finally:
        analytics.close()

    check = sqlite3.connect(str(db_path))
    try:
        count = check.execute("SELECT COUNT(*) FROM commands").fetchone()[0]
    finally:
        check.close()
    assert count == 1
