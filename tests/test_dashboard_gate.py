"""The feature-route gate must refuse a write when full access is off."""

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


async def _start_cog(monkeypatch, local_full):
    monkeypatch.delenv("DASHBOARD_PASSWORD", raising=False)
    monkeypatch.delenv("DASHBOARD_ADMIN_IPS", raising=False)

    from core import config

    real_get = config.get

    def fake_get(path, default=None):
        if path == "dashboard.local_full_access":
            return local_full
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
async def test_feature_routes_refuse_a_local_client_when_full_access_is_off(
    monkeypatch,
):
    """A loopback client must not change settings without a way in."""
    cog = await _start_cog(monkeypatch, local_full=False)
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(BASE + "/api/gambling") as response:
                assert response.status == 403
            async with session.post(
                BASE + "/api/gambling/run",
                json={},
            ) as response:
                assert response.status == 403
            async with session.get(BASE + "/api/status") as response:
                assert response.status == 200
    finally:
        await cog.cog_unload()
