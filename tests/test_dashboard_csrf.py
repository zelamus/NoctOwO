"""CSRF gate tests: a state change from another site never reaches a handler."""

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


async def _start_cog(monkeypatch, admin_ips="127.0.0.1", local_full=True):
    """Start the dashboard cog on a free loopback port."""
    if admin_ips is None:
        monkeypatch.delenv("DASHBOARD_ADMIN_IPS", raising=False)
    else:
        monkeypatch.setenv("DASHBOARD_ADMIN_IPS", admin_ips)

    from core import config

    real_get = config.get

    def fake_get(path, default=None):
        if path == "dashboard.local_full_access":
            return local_full
        return real_get(path, default)

    monkeypatch.setattr(config, "get", fake_get)

    import cogs.dashboard as dash
    from cogs.dashboard import Dashboard

    port = _free_port()
    monkeypatch.setattr(dash, "DASHBOARD_PORT", port)

    bot = mock.MagicMock()
    bot.user.id = 12345
    bot.add_cog = mock.AsyncMock()
    bot.get_channel = mock.MagicMock(return_value=None)
    bot.fetch_channel = mock.AsyncMock(return_value=None)

    cog = Dashboard(bot)
    await cog.cog_load()
    await wait_listening(dash.DASHBOARD_PORT)
    return cog, f"http://127.0.0.1:{port}"


@pytest.mark.asyncio
async def test_cross_site_post_is_refused(monkeypatch):
    """A cross-site post gets 403 and the handler never runs."""
    cog, base = await _start_cog(monkeypatch)
    try:
        async with aiohttp.ClientSession() as session, session.post(
            base + "/api/admin/unlock",
            json={"combo": "wrong"},
            headers={"Sec-Fetch-Site": "cross-site"},
        ) as r:
            assert r.status == 403
            assert (await r.json())["error"] == "cross-site request refused"
        assert cog._unlock_failures == {}
    finally:
        await cog.cog_unload()


@pytest.mark.asyncio
async def test_same_site_post_is_refused(monkeypatch):
    """A post from another port on this host still counts as cross-site."""
    cog, base = await _start_cog(monkeypatch)
    try:
        async with aiohttp.ClientSession() as session, session.post(
            base + "/api/admin/lock",
            json={},
            headers={"Sec-Fetch-Site": "same-site"},
        ) as r:
            assert r.status == 403
            assert (await r.json())["error"] == "cross-site request refused"
    finally:
        await cog.cog_unload()


@pytest.mark.asyncio
async def test_origin_host_mismatch_is_refused(monkeypatch):
    """An Origin header that names another host is refused."""
    cog, base = await _start_cog(monkeypatch)
    try:
        async with aiohttp.ClientSession() as session, session.post(
            base + "/api/admin/lock",
            json={},
            headers={"Origin": "http://evil.example"},
        ) as r:
            assert r.status == 403
            assert (await r.json())["error"] == "cross-site request refused"
    finally:
        await cog.cog_unload()


@pytest.mark.asyncio
async def test_same_origin_post_is_allowed(monkeypatch):
    """A post from this page passes the gate and reaches the handler."""
    cog, base = await _start_cog(monkeypatch)
    try:
        async with aiohttp.ClientSession() as session, session.post(
            base + "/api/admin/lock",
            json={},
            headers={"Sec-Fetch-Site": "same-origin", "Origin": base},
        ) as r:
            assert r.status == 200
            assert (await r.json())["ok"] is True
    finally:
        await cog.cog_unload()


@pytest.mark.asyncio
async def test_unknown_fetch_site_value_is_refused(monkeypatch):
    """Only same-origin and none pass when Sec-Fetch-Site is present."""
    cog, base = await _start_cog(monkeypatch)
    try:
        async with aiohttp.ClientSession() as session, session.post(
            base + "/api/admin/lock",
            json={},
            headers={"Sec-Fetch-Site": "evil-value"},
        ) as r:
            assert r.status == 403
            assert (await r.json())["error"] == "cross-site request refused"
    finally:
        await cog.cog_unload()


@pytest.mark.asyncio
async def test_cross_site_is_refused_even_with_matching_origin(monkeypatch):
    """A matching Origin does not rescue a cross-site fetch."""
    cog, base = await _start_cog(monkeypatch)
    try:
        async with aiohttp.ClientSession() as session, session.post(
            base + "/api/admin/lock",
            json={},
            headers={"Sec-Fetch-Site": "cross-site", "Origin": base},
        ) as r:
            assert r.status == 403
    finally:
        await cog.cog_unload()


@pytest.mark.asyncio
async def test_headerless_post_passes_for_non_browser_clients(monkeypatch):
    """No fetch labels and no Origin means no browser sent the request."""
    cog, base = await _start_cog(monkeypatch)
    try:
        async with aiohttp.ClientSession() as session, session.post(base + "/api/admin/lock", json={}) as r:
            assert r.status == 200
            assert (await r.json())["ok"] is True
    finally:
        await cog.cog_unload()


@pytest.mark.asyncio
async def test_get_is_not_blocked(monkeypatch):
    """A read-only request passes, whatever site started it."""
    cog, base = await _start_cog(monkeypatch)
    try:
        async with aiohttp.ClientSession() as session, session.get(
            base + "/api/status",
            headers={"Sec-Fetch-Site": "cross-site"},
        ) as r:
            assert r.status == 200
    finally:
        await cog.cog_unload()


@pytest.mark.asyncio
async def test_a_domain_host_header_is_refused(monkeypatch):
    """A DNS-rebinding request carries a domain name, not an IP or localhost."""
    cog, base = await _start_cog(monkeypatch)
    try:
        async with aiohttp.ClientSession() as session, session.get(base + "/", headers={"Host": "evil.example"}) as r:
            assert r.status == 403
            assert r.headers["X-Frame-Options"] == "DENY"
            assert r.headers["X-Content-Type-Options"] == "nosniff"
            async with session.get(base + "/") as r2:
                assert r2.status == 200
    finally:
        await cog.cog_unload()
