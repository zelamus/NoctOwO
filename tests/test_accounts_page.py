"""tests/test_accounts_page.py - the Accounts page keeps the stored pray token.

No network and no subprocess.  ``account.load`` returns one stored profile and
``account.save`` writes to ``tmp_path``, so a test can read the file back.  A
web edit must never clear ``pray_token`` by accident and no response may hold
a secret.
"""

from __future__ import annotations

import json

import pytest

import webui.accounts as page
from cogs.accounts import Accounts
from core import account

TOKEN = "A" * 60
PRAY = "P" * 60
NEW_PRAY = "N" * 60
PROXY = "socks5://127.0.0.1:9050"
NEW_PROXY = "socks5://127.0.0.1:9051"


class _Dashboard:
    """Stub dashboard: an optional bot and the gate passthrough."""

    def __init__(self, bot=None) -> None:
        self.bot = bot

    def guard(self, handler):
        return handler


class _JsonRequest:
    """Minimal request with a JSON body."""

    def __init__(self, payload) -> None:
        self._payload = payload
        self.match_info: dict = {}

    async def json(self):
        return self._payload


class _Bot:
    """Bot stub that already holds one supervisor cog."""

    def __init__(self, cog) -> None:
        self.cog = cog

    def get_cog(self, name):
        return self.cog if name == "Accounts" else None


def _profile(**values) -> account.Profile:
    data = dict(
        name="main",
        token=TOKEN,
        pray_token=PRAY,
        channel_id=111,
        dashboard_port=8080,
        proxy="",
        enabled=True,
        note="",
    )
    data.update(values)
    return account.Profile(**data)


def _body(**values) -> dict:
    """Return a save body without either token field."""
    data = dict(
        name="main",
        channel_id=111,
        dashboard_port=8080,
        proxy="",
        enabled=True,
        note="",
    )
    data.update(values)
    return data


@pytest.fixture
def store(tmp_path, monkeypatch):
    """Serve one stored profile and write the saved file under ``tmp_path``."""
    target = tmp_path / "accounts.json"
    monkeypatch.setattr(account, "load", lambda path=None: [_profile()])
    real_save = account.save
    monkeypatch.setattr(
        account, "save", lambda profiles, path=None: real_save(profiles, target)
    )
    return target


def _written(target) -> dict:
    """Return the saved profile from the file on disk."""
    return json.loads(target.read_text(encoding="utf-8"))[0]


@pytest.mark.asyncio
async def test_save_without_a_pray_token_keeps_the_stored_one(store):
    response = await page.handle_save(
        _JsonRequest(_body(note="new")), _Dashboard()
    )

    assert response.status == 200
    saved = _written(store)
    assert saved["pray_token"] == PRAY
    assert saved["token"] == TOKEN
    assert saved["note"] == "new"


@pytest.mark.asyncio
async def test_save_with_a_new_pray_token_stores_it(store):
    response = await page.handle_save(
        _JsonRequest(_body(pray_token=NEW_PRAY)), _Dashboard()
    )

    assert response.status == 200
    assert _written(store)["pray_token"] == NEW_PRAY


@pytest.mark.asyncio
async def test_response_never_holds_a_pray_token(store):
    response = await page.handle_save(
        _JsonRequest(_body(pray_token=NEW_PRAY)), _Dashboard()
    )
    listed = await page.handle_list(_JsonRequest({}), _Dashboard())

    for body in (response.text, listed.text):
        assert NEW_PRAY not in body
        assert TOKEN not in body
        assert PRAY not in body
    assert json.loads(response.text)["profile"]["pray_token"] == "set"
    assert json.loads(listed.text)["profiles"][0]["pray_token"] == "set"


@pytest.mark.asyncio
async def test_clear_request_removes_the_pray_token(store):
    response = await page.handle_save(
        _JsonRequest(_body(clear_pray_token=True)), _Dashboard()
    )

    assert response.status == 200
    assert _written(store)["pray_token"] == ""
    assert json.loads(response.text)["profile"]["pray_token"] == "unset"


@pytest.mark.asyncio
async def test_a_new_pray_token_and_a_clear_request_are_rejected(store):
    account.save([_profile()])
    response = await page.handle_save(
        _JsonRequest(_body(pray_token=NEW_PRAY, clear_pray_token=True)),
        _Dashboard(),
    )

    assert response.status == 400
    assert _written(store)["pray_token"] == PRAY


@pytest.mark.asyncio
async def test_clear_request_removes_the_stored_proxy(store, monkeypatch):
    monkeypatch.setattr(
        account, "load", lambda path=None: [_profile(proxy=PROXY)]
    )
    response = await page.handle_save(
        _JsonRequest(_body(clear_proxy=True)), _Dashboard()
    )

    assert response.status == 200
    assert _written(store)["proxy"] == ""


@pytest.mark.asyncio
async def test_a_new_proxy_and_a_clear_request_are_rejected(store, monkeypatch):
    monkeypatch.setattr(
        account, "load", lambda path=None: [_profile(proxy=PROXY)]
    )
    account.save([_profile(proxy=PROXY)])
    response = await page.handle_save(
        _JsonRequest(_body(proxy=NEW_PROXY, clear_proxy=True)),
        _Dashboard(),
    )

    assert response.status == 400
    assert _written(store)["proxy"] == PROXY


@pytest.mark.asyncio
async def test_start_failure_returns_fixed_text(monkeypatch):
    def boom(self, name):
        raise RuntimeError("OSError: [WinError 5] C:\\secret\\accounts.json")

    monkeypatch.setattr(Accounts, "start", boom)
    bot = _Bot(Accounts(object()))

    response = await page.handle_start(_JsonRequest({}), _Dashboard(bot))

    assert response.status == 500
    data = json.loads(response.text)
    assert data["error"] == "could not start the account"
    assert "secret" not in response.text


def test_page_has_an_add_account_button_that_opens_a_popup():
    assert 'id="ac-add"' in page._BODY
    assert "+ Add account" in page._BODY
    assert 'id="ac-modal" hidden' in page._BODY
    assert 'role="dialog"' in page._BODY
    assert 'aria-modal="true"' in page._BODY
    assert 'aria-labelledby="ac-form-title"' in page._BODY
    assert "openModal" in page._SCRIPT
    assert "closeModal" in page._SCRIPT


def test_page_has_no_risk_card():
    assert "More accounts raise the ban risk" not in page._BODY
    assert ">risk<" not in page._BODY
    assert "ac-warn" not in page._BODY


def test_page_secrets_card_points_account_keys_to_profiles():
    assert "belong to a profile" in page._BODY
    assert "server secrets" in page._BODY


@pytest.mark.asyncio
async def test_stop_failure_returns_fixed_text(monkeypatch):
    def boom(self, name):
        raise RuntimeError("Access is denied")

    monkeypatch.setattr(Accounts, "stop", boom)
    bot = _Bot(Accounts(object()))

    response = await page.handle_stop(_JsonRequest({}), _Dashboard(bot))

    assert response.status == 500
    data = json.loads(response.text)
    assert data["error"] == "could not stop the account"
    assert "denied" not in response.text
