"""E2E smoke test: start the dashboard server, verify HTML + API + ETag."""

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


@pytest.mark.asyncio
async def test_dashboard_e2e(monkeypatch):
    import cogs.dashboard as dash
    from cogs.dashboard import DASHBOARD_HOST, Dashboard

    monkeypatch.setattr(dash, "DASHBOARD_PORT", _free_port())
    DASHBOARD_PORT = dash.DASHBOARD_PORT

    bot = mock.MagicMock()
    bot.user.id = 12345
    bot.add_cog = mock.AsyncMock()

    cog = Dashboard(bot)
    await cog.cog_load()
    await wait_listening(DASHBOARD_PORT)

    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(f"http://{DASHBOARD_HOST}:{DASHBOARD_PORT}/") as resp:
                html = await resp.text()
                assert resp.status == 200
                assert "<!DOCTYPE html>" in html
                assert "class=\"glass\"" in html
                assert len(html) > 5000

            async with session.get(
                f"http://{DASHBOARD_HOST}:{DASHBOARD_PORT}/api/status"
            ) as resp:
                data = await resp.json()
                assert resp.status == 200
                assert "events" in data
                assert "cash_history" in data
                assert "cycle" in data
                assert "cash_balance" in data
                etag = resp.headers.get("ETag")
                assert etag is not None

            async with session.get(
                f"http://{DASHBOARD_HOST}:{DASHBOARD_PORT}/api/status",
                headers={"If-None-Match": etag},
            ) as resp2:
                assert resp2.status == 304

            async with session.get(
                f"http://{DASHBOARD_HOST}:{DASHBOARD_PORT}/nonexistent"
            ) as resp3:
                assert resp3.status == 404

    finally:
        await cog.cog_unload()


@pytest.mark.asyncio
async def test_brand_png_serves_logo(monkeypatch):
    """GET /brand.png returns the owl logo with a cache header."""
    from pathlib import Path

    import cogs.dashboard as dash
    from cogs.dashboard import DASHBOARD_HOST, Dashboard

    monkeypatch.setattr(dash, "DASHBOARD_PORT", _free_port())
    port = dash.DASHBOARD_PORT

    bot = mock.MagicMock()
    bot.user.id = 12345
    bot.add_cog = mock.AsyncMock()

    cog = Dashboard(bot)
    await cog.cog_load()
    await wait_listening(port)

    try:
        logo = (
            Path(__file__).resolve().parent.parent / "imgs" / "logo.png"
        ).read_bytes()
        async with aiohttp.ClientSession() as session:
            async with session.get(
                f"http://{DASHBOARD_HOST}:{port}/brand.png"
            ) as resp:
                assert resp.status == 200
                assert resp.content_type == "image/png"
                assert "max-age=86400" in resp.headers.get(
                    "Cache-Control", ""
                )
                assert await resp.read() == logo
    finally:
        await cog.cog_unload()
