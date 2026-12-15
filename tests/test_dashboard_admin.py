"""Admin-mode gate tests: IP allowlist + secret combo unlock, per-IP session."""

import asyncio
import socket
from unittest import mock

import aiohttp
import pytest

from tests.conftest import wait_listening


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


BASE = f"http://127.0.0.1:{_free_port()}"


async def _start_cog(monkeypatch, admin_ips, local_full=False):
    if admin_ips is None:
        monkeypatch.delenv("DASHBOARD_ADMIN_IPS", raising=False)
    else:
        monkeypatch.setenv("DASHBOARD_ADMIN_IPS", admin_ips)

    from core import config

    real_get = config.get

    def fake_get(path, default=None):
        if path == "dashboard.local_full_access":
            return local_full
        if path == "dashboard.admin_ips":
            return ""
        return real_get(path, default)

    monkeypatch.setattr(config, "get", fake_get)

    import cogs.dashboard as dash
    from cogs.dashboard import Dashboard

    monkeypatch.setattr(dash, "DASHBOARD_PORT", int(BASE.rsplit(":", 1)[1]))

    bot = mock.MagicMock()
    bot.user.id = 12345
    bot.add_cog = mock.AsyncMock()
    bot.get_channel = mock.MagicMock(return_value=None)

    cog = Dashboard(bot)
    await cog.cog_load()
    await wait_listening(dash.DASHBOARD_PORT)
    return cog


@pytest.mark.asyncio
async def test_local_client_reaches_feature_routes_without_combo(monkeypatch):
    """A client on this machine is the owner: no combo, no allowlist."""
    cog = await _start_cog(monkeypatch, admin_ips=None, local_full=True)
    try:
        async with aiohttp.ClientSession() as session, session.get(BASE + "/api/gambling") as r:
            assert r.status == 200
            async with session.get(BASE + "/api/admin/state") as r2:
                st = await r2.json()
                assert st["unlocked"] is True
    finally:
        await cog.cog_unload()


@pytest.mark.asyncio
async def test_admin_state_open_for_local_full_access(monkeypatch):
    """A loopback client with local full access already holds every route."""
    cog = await _start_cog(monkeypatch, admin_ips=None, local_full=True)
    try:
        async with aiohttp.ClientSession() as session, session.get(BASE + "/api/admin/state") as r:
            assert r.status == 200
            assert await r.json() == {"allowed": True, "unlocked": True}
    finally:
        await cog.cog_unload()


@pytest.mark.asyncio
async def test_admin_disabled_without_allowlist(monkeypatch):
    cog = await _start_cog(monkeypatch, admin_ips=None)
    try:
        from cogs.dashboard import ADMIN_COMBO
        async with aiohttp.ClientSession() as session, session.get(BASE + "/api/admin/state") as r:
            st = await r.json()
            assert st == {"allowed": False, "unlocked": False}

            async with session.post(
                BASE + "/api/admin/unlock",
                json={"combo": "|".join(ADMIN_COMBO)},
            ) as r2:
                assert r2.status == 403
    finally:
        await cog.cog_unload()


@pytest.mark.asyncio
async def test_admin_unlock_lock_flow(monkeypatch):
    cog = await _start_cog(monkeypatch, admin_ips="127.0.0.1")
    try:
        from cogs.dashboard import ADMIN_COMBO
        async with aiohttp.ClientSession() as session, session.get(BASE + "/api/admin/state") as r:
            st = await r.json()
            assert st == {"allowed": True, "unlocked": False}

            async with session.post(
                BASE + "/api/admin/unlock", json={"combo": "not-the-combo"}
            ) as r2:
                assert r2.status == 403

            async with session.post(
                BASE + "/api/admin/action", json={"action": "cash"}
            ) as r3:
                assert r3.status == 403

            async with session.post(
                BASE + "/api/admin/unlock",
                json={"combo": "|".join(ADMIN_COMBO)},
            ) as r4:
                assert r4.status == 200
                assert (await r4.json())["ok"] is True

            async with session.get(BASE + "/api/admin/state") as r5:
                st = await r5.json()
                assert st == {"allowed": True, "unlocked": True}

            async with session.post(BASE + "/api/admin/lock", json={}) as r6:
                assert (await r6.json())["ok"] is True

            async with session.get(BASE + "/api/admin/state") as r7:
                st = await r7.json()
                assert st == {"allowed": True, "unlocked": False}
    finally:
        await cog.cog_unload()


@pytest.mark.asyncio
async def test_unlock_attempt_limit_returns_429(monkeypatch):
    """Five wrong combos from one IP block that IP for the window."""
    cog = await _start_cog(monkeypatch, admin_ips="127.0.0.1")
    try:
        from cogs.dashboard import ADMIN_COMBO
        async with aiohttp.ClientSession() as session:
            for _ in range(5):
                async with session.post(
                    BASE + "/api/admin/unlock", json={"combo": "wrong"}
                ) as r:
                    assert r.status == 403
            async with session.post(
                BASE + "/api/admin/unlock",
                json={"combo": "|".join(ADMIN_COMBO)},
            ) as r:
                assert r.status == 429
                assert "retry in" in (await r.json())["error"]
    finally:
        await cog.cog_unload()


@pytest.mark.asyncio
async def test_config_save_reports_changed_count(monkeypatch):
    """The route reports the paths it wrote, not the whole schema."""
    from core import config

    seen: dict = {}

    def fake_apply_patch(patch):
        seen.update(patch)
        return list(patch)

    monkeypatch.setattr(config, "apply_patch", fake_apply_patch)
    cog = await _start_cog(monkeypatch, admin_ips="127.0.0.1", local_full=True)
    try:
        async with aiohttp.ClientSession() as session, session.post(
            BASE + "/api/config",
            json={"patch": {"dashboard.refresh_secs": 7}},
        ) as r:
            assert r.status == 200
            assert (await r.json())["changed"] == ["dashboard.refresh_secs"]
        assert seen == {"dashboard.refresh_secs": 7}
    finally:
        await cog.cog_unload()


@pytest.mark.asyncio
async def test_config_json_is_gated(monkeypatch):
    """No access gets 403. Access gets the schema, allowlist included."""
    from core import config

    monkeypatch.setattr(
        config, "snapshot", lambda: {"dashboard": {"admin_ips": "10.0.0.5"}}
    )

    closed = await _start_cog(monkeypatch, admin_ips=None, local_full=False)
    try:
        async with aiohttp.ClientSession() as session, session.get(BASE + "/api/config") as r:
            assert r.status == 403
    finally:
        await closed.cog_unload()

    opened = await _start_cog(monkeypatch, admin_ips=None, local_full=True)
    try:
        async with aiohttp.ClientSession() as session, session.get(BASE + "/api/config") as r:
            assert r.status == 200
            body = await r.json()
        assert body["values"]["dashboard"]["admin_ips"] == "10.0.0.5"
    finally:
        await opened.cog_unload()


@pytest.mark.asyncio
async def test_status_304_refreshes_timestamp(monkeypatch):
    """A 304 still carries a fresh snapshot time, so the page is not stale."""
    cog = await _start_cog(monkeypatch, admin_ips=None, local_full=True)
    try:
        async with aiohttp.ClientSession() as session, session.get(BASE + "/api/status") as r:
            assert r.status == 200
            etag = r.headers["ETag"]
            first = float(r.headers["X-Snapshot-Timestamp"])
            await asyncio.sleep(0.05)
            async with session.get(
                BASE + "/api/status", headers={"If-None-Match": etag}
            ) as r2:
                assert r2.status == 304
                fresh = float(r2.headers["X-Snapshot-Timestamp"])
        assert fresh > first
    finally:
        await cog.cog_unload()


@pytest.mark.asyncio
async def test_admin_command_refuses_during_a_captcha_hold(monkeypatch):
    """main.send waits on a hold, so a command route must not start."""
    import main

    cog = await _start_cog(monkeypatch, admin_ips="127.0.0.1")
    monkeypatch.setattr(main, "CAPTCHA_HOLD", True, raising=False)
    try:
        from cogs.dashboard import ADMIN_COMBO
        async with aiohttp.ClientSession() as session:
            async with session.post(
                BASE + "/api/admin/unlock",
                json={"combo": "|".join(ADMIN_COMBO)},
            ) as r:
                assert r.status == 200
            async with session.post(
                BASE + "/api/admin/command", json={"command": "wh"}
            ) as r:
                assert r.status == 409
                assert "captcha" in (await r.json())["error"]
            async with session.post(
                BASE + "/api/admin/action", json={"action": "cash"}
            ) as r:
                assert r.status == 409
    finally:
        await cog.cog_unload()


@pytest.mark.asyncio
async def test_admin_command_routes_through_main_send(monkeypatch):
    """The route must use main.send, so the retry and the hold apply."""
    import main

    sent: list[str] = []

    async def fake_send(channel, text, retries=5):
        sent.append(text)
        return True

    monkeypatch.setattr(main, "send", fake_send)
    monkeypatch.setattr(main, "CAPTCHA_HOLD", False, raising=False)
    monkeypatch.setattr(main, "RUN_PAUSED", False, raising=False)
    cog = await _start_cog(monkeypatch, admin_ips="127.0.0.1")
    channel = mock.MagicMock()
    channel.send = mock.AsyncMock()
    cog._channel = channel
    try:
        from cogs.dashboard import ADMIN_COMBO
        async with aiohttp.ClientSession() as session:
            async with session.post(
                BASE + "/api/admin/unlock",
                json={"combo": "|".join(ADMIN_COMBO)},
            ) as r:
                assert r.status == 200
            async with session.post(
                BASE + "/api/admin/command", json={"command": "wh"}
            ) as r:
                assert r.status == 200
                assert (await r.json())["ok"] is True
    finally:
        await cog.cog_unload()
    assert sent == ["wh"]
    channel.send.assert_not_called()


@pytest.mark.asyncio
async def test_status_has_first_run_alias_and_security_headers(monkeypatch):
    """The snapshot carries first_run. Responses carry framing headers."""
    cog = await _start_cog(monkeypatch, admin_ips=None, local_full=True)
    try:
        async with aiohttp.ClientSession() as session, session.get(BASE + "/api/status") as r:
            assert r.status == 200
            assert r.headers["X-Frame-Options"] == "DENY"
            assert r.headers["X-Content-Type-Options"] == "nosniff"
            body = await r.json()
            async with session.get(BASE + "/") as r2:
                assert r2.status == 200
                assert r2.headers["X-Frame-Options"] == "DENY"
                assert r2.headers["X-Content-Type-Options"] == "nosniff"
    finally:
        await cog.cog_unload()
    assert body["first_run"] == (not body["configured"])


@pytest.mark.asyncio
async def test_overview_account_strips_captcha_url_for_readers(monkeypatch):
    """A reader without access must not get the captcha image URL."""
    from core import shared_state

    await shared_state.update(
        captcha_image_url="http://127.0.0.1/captcha.png", captcha_detected=True
    )
    cog = await _start_cog(monkeypatch, admin_ips=None, local_full=False)
    try:
        async with aiohttp.ClientSession() as session, session.get(BASE + "/api/overview/accounts/self") as r:
            assert r.status == 200
            assert "captcha_image_url" not in await r.json()
            async with session.get(BASE + "/api/status") as r2:
                assert r2.status == 200
                assert "captcha_image_url" not in await r2.json()
    finally:
        await cog.cog_unload()
        await shared_state.update(captcha_image_url="", captcha_detected=False)


def test_password_change_drops_every_admin_unlock(monkeypatch):
    """A new password ends the combo unlock, not only the login sessions."""
    import time

    monkeypatch.setenv("DASHBOARD_ADMIN_IPS", "127.0.0.1")
    monkeypatch.setenv("DASHBOARD_PASSWORD", "first-password")
    from cogs.dashboard import Dashboard

    cog = Dashboard(mock.MagicMock())
    request = mock.MagicMock()
    request.remote = "127.0.0.1"
    cog._admin_until["127.0.0.1"] = time.time() + 3600
    assert cog._admin_open(request) is True

    monkeypatch.setenv("DASHBOARD_PASSWORD", "second-password")
    assert cog._admin_open(request) is False
    assert cog._admin_until == {}
