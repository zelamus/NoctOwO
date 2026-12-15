"""pytest conftest — shared fixtures for NoctOwo tests."""

import asyncio

import pytest


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture(autouse=True)
def accounts_store(tmp_path_factory, monkeypatch):
    """Point ``account.paths`` at a fresh temp store for every test.

    Account values live in ``accounts.json`` now.  A real store on the
    test machine must never leak a token or channel into a test.
    """
    try:
        from core import account
    except Exception:
        return None
    store = tmp_path_factory.mktemp("accounts-store") / "accounts.json"
    monkeypatch.setattr(account, "paths", lambda: store, raising=False)
    monkeypatch.delenv("OWO_ACCOUNT_NAME", raising=False)
    return store


@pytest.fixture(autouse=True)
def dashboard_loopback(monkeypatch):
    """Ignore a real dashboard.host so a test can reach its own server.

    ``cogs.dashboard`` reads the bind host from ``config/settings.json``.  A
    machine that serves the dashboard on a LAN address must not make the suite
    connect to 127.0.0.1 while the server listens somewhere else.
    """
    try:
        from cogs import dashboard
    except Exception:
        return
    monkeypatch.setattr(dashboard, "DASHBOARD_BIND_HOST", "127.0.0.1", raising=False)
    monkeypatch.setattr(dashboard, "DASHBOARD_HOST", "127.0.0.1", raising=False)
    for key in ("DASHBOARD_PASSWORD", "DASHBOARD_ADMIN_IPS"):
        monkeypatch.delenv(key, raising=False)


async def wait_listening(port: int, timeout: float = 10.0) -> None:
    """Wait until a TCP port accepts a connection.

    ``Dashboard.cog_load`` starts the server in a background task, so the
    socket may not be open when a test sends its first request.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        try:
            _, writer = await asyncio.open_connection("127.0.0.1", port)
        except OSError:
            if loop.time() >= deadline:
                raise AssertionError(f"nothing is listening on port {port}") from None
            await asyncio.sleep(0.02)
            continue
        writer.close()
        await writer.wait_closed()
        return
