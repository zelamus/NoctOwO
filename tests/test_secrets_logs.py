"""Tests for the Secrets page, the Logs page and the log ring buffer."""

import json
import logging
import os

import pytest

import cogs.secrets as secret_store
import webui
import webui.logs as logs_page
import webui.accounts as secrets_page
from core import account, config, shared_state


class FakeRequest:
    """Minimal aiohttp request for a direct handler call."""

    def __init__(self, payload=None, query=None):
        self.payload = {} if payload is None else payload
        self.query = {} if query is None else query

    async def json(self):
        return self.payload


def _record(level, message, name="test.logs"):
    return logging.LogRecord(name, level, __file__, 1, message, None, None)


ENV_TEXT = """\
# Discord user token. Never commit this file.
TOKEN=old-token
PRAY_TOKEN=
"""


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Point the module at a temp `.env` and a fake environment."""
    path = tmp_path / ".env"
    path.write_text(ENV_TEXT, encoding="utf-8")
    monkeypatch.setattr(secret_store, "env_path", lambda: path)
    monkeypatch.setattr(config, "TOKENS_PATH", tmp_path / "tokens.txt")
    environ = {"TOKEN": "from-process", "CHANNEL_ID": "123"}
    monkeypatch.setattr(os, "environ", environ)
    return path, environ


@pytest.fixture
def buffer(monkeypatch):
    """Install a private ring buffer as the module buffer."""
    handler = logs_page.RingBuffer()
    handler.setFormatter(logging.Formatter("%(message)s"))
    monkeypatch.setattr(logs_page, "_HANDLER", handler)
    return handler




def test_mask_never_returns_a_part_of_the_value():
    for value in ("abc123", "Pq7-w", "XY9"):
        result = secret_store.mask(value)
        assert result in ("set", "unset")
        for char in value:
            assert char not in result


def test_mask_reports_empty_values():
    assert secret_store.mask("") == "unset"
    assert secret_store.mask("   ") == "unset"
    assert secret_store.mask(None) == "unset"


def test_status_reads_set_and_unset(env):
    states = secret_store.status()

    assert set(states) == set(secret_store.SECRET_KEYS)
    assert states["TOKEN"] == "set"
    assert states["CHANNEL_ID"] == "set"
    assert states["PRAY_TOKEN"] == "unset"
    assert states["DASHBOARD_PASSWORD"] == "unset"
    assert set(states.values()) == {"set", "unset"}


def test_status_falls_back_to_the_file(env):
    _path, environ = env
    environ.clear()

    states = secret_store.status()

    assert states["TOKEN"] == "set"
    assert states["PRAY_TOKEN"] == "unset"


def test_status_reads_an_unset_key_from_the_file(env, monkeypatch):
    path, _environ = env
    path.write_text("CHANNEL_ID=\n", encoding="utf-8")
    monkeypatch.setattr(os, "environ", {})

    assert secret_store.status()["CHANNEL_ID"] == "unset"


def test_set_value_replaces_one_line_and_keeps_the_rest(env):
    path, environ = env
    path.write_text(
        "# comment\nDASHBOARD_PASSWORD=old-pw\nTOKEN=old-token\n",
        encoding="utf-8",
    )

    secret_store.set_value("DASHBOARD_PASSWORD", "new-pw")

    text = path.read_text(encoding="utf-8")
    assert "DASHBOARD_PASSWORD=new-pw" in text
    assert "old-pw" not in text
    assert text.count("\nDASHBOARD_PASSWORD=") == 1
    assert "# comment" in text
    assert "TOKEN=old-token" in text
    assert environ["DASHBOARD_PASSWORD"] == "new-pw"


def test_set_value_appends_a_new_key(env):
    path, environ = env

    secret_store.set_value("DASHBOARD_PASSWORD", "pw-1234")

    lines = path.read_text(encoding="utf-8").splitlines()
    assert lines[-1] == "DASHBOARD_PASSWORD=pw-1234"
    assert "TOKEN=old-token" in lines
    assert environ["DASHBOARD_PASSWORD"] == "pw-1234"


def test_set_value_rejects_a_newline(env):
    path, environ = env
    before = path.read_text(encoding="utf-8")

    with pytest.raises(ValueError):
        secret_store.set_value("TOKEN", "abc\ndef")

    assert path.read_text(encoding="utf-8") == before
    assert environ["TOKEN"] == "from-process"


def test_set_value_rejects_an_unknown_key(env):
    path, _environ = env
    before = path.read_text(encoding="utf-8")

    with pytest.raises(ValueError):
        secret_store.set_value("NOT_A_SECRET", "value")

    assert path.read_text(encoding="utf-8") == before


def test_set_value_rejects_a_quote_and_an_oversized_value(env):
    with pytest.raises(ValueError):
        secret_store.set_value("TOKEN", "'quoted'")
    with pytest.raises(ValueError):
        secret_store.set_value("TOKEN", "x" * (secret_store.MAX_VALUE_LEN + 1))
    with pytest.raises(ValueError):
        secret_store.set_value("TOKEN", "   ")


def test_set_value_rejects_a_value_the_env_format_would_change(env):
    """A value with an inline comment marker reads back short on restart."""
    with pytest.raises(ValueError, match="read it back differently"):
        secret_store.set_value("TOKEN", "abc #def")

    stored = secret_store.env_path().read_text(encoding="utf-8")
    assert "#def" not in stored


def test_set_value_accepts_a_normal_token_and_a_url(env):
    secret_store.set_value("TOKEN", "sk-abcDEF123")
    secret_store.set_value(
        "CAPTCHA_WEBHOOK_URL", "https://hooks.example/abc/def?x=1"
    )

    text = secret_store.env_path().read_text(encoding="utf-8")
    assert "TOKEN=sk-abcDEF123" not in text
    assert "CAPTCHA_WEBHOOK_URL=https://hooks.example/abc/def?x=1" in text
    assert account.primary_values()["TOKEN"] == "sk-abcDEF123"


def test_set_value_error_does_not_hold_the_value(env):
    secret = "Zq8-secret-value"

    with pytest.raises(ValueError) as info:
        secret_store.set_value("TOKEN", secret + "\n")

    assert secret not in str(info.value)


def test_clear_value_empties_the_key(env):
    _path, environ = env

    secret_store.set_value("TOKEN", "new-token")
    secret_store.clear_value("TOKEN")

    assert account.primary_values()["TOKEN"] == ""
    assert secret_store.status()["TOKEN"] == "unset"
    assert "TOKEN" not in environ


def test_clear_value_rejects_an_unknown_key(env):
    with pytest.raises(ValueError):
        secret_store.clear_value("NOT_A_SECRET")


def test_a_duplicate_key_is_replaced_once(env):
    path, environ = env
    path.write_text(
        "DASHBOARD_PASSWORD=first\n# keep\nDASHBOARD_PASSWORD=second\n",
        encoding="utf-8",
    )

    secret_store.set_value("DASHBOARD_PASSWORD", "third")

    text = path.read_text(encoding="utf-8")
    assert text.count("DASHBOARD_PASSWORD=") == 1
    assert "DASHBOARD_PASSWORD=third" in text
    assert "first" not in text
    assert "second" not in text
    assert "# keep" in text
    assert secret_store._file_values()["DASHBOARD_PASSWORD"] == "third"
    assert environ["DASHBOARD_PASSWORD"] == "third"


def test_clear_value_removes_every_duplicate(env):
    path, environ = env
    path.write_text(
        "DASHBOARD_PASSWORD=first\nDASHBOARD_PASSWORD=second\n",
        encoding="utf-8",
    )

    secret_store.clear_value("DASHBOARD_PASSWORD")

    text = path.read_text(encoding="utf-8")
    assert text.count("DASHBOARD_PASSWORD=") == 1
    assert "first" not in text
    assert "second" not in text
    assert secret_store._file_values()["DASHBOARD_PASSWORD"] == ""
    assert "DASHBOARD_PASSWORD" not in environ


def test_an_export_line_is_replaced(env):
    path, environ = env
    path.write_text(
        "export DASHBOARD_PASSWORD=old-pw\nTOKEN=keep\n", encoding="utf-8"
    )

    secret_store.set_value("DASHBOARD_PASSWORD", "new-pw")

    text = path.read_text(encoding="utf-8")
    assert "export DASHBOARD_PASSWORD" not in text
    assert "old-pw" not in text
    assert "DASHBOARD_PASSWORD=new-pw" in text
    assert "TOKEN=keep" in text
    assert environ["DASHBOARD_PASSWORD"] == "new-pw"


def test_clear_value_removes_an_export_line(env):
    path, environ = env
    path.write_text("export DASHBOARD_PASSWORD=old-pw\n", encoding="utf-8")

    secret_store.clear_value("DASHBOARD_PASSWORD")

    text = path.read_text(encoding="utf-8")
    assert "old-pw" not in text
    assert "export DASHBOARD_PASSWORD" not in text
    assert "DASHBOARD_PASSWORD" not in environ


def test_a_utf8_bom_does_not_hide_a_set_key(env):
    path, environ = env
    environ.clear()
    path.write_bytes(b"\xef\xbb\xbfTOKEN=old-token\nCHANNEL_ID=123\n")

    assert secret_store.status()["TOKEN"] == "set"

    secret_store.set_value("TOKEN", "new-token")

    assert account.primary_values()["TOKEN"] == "new-token"
    assert secret_store.status()["TOKEN"] == "set"

    secret_store.set_value("DASHBOARD_PASSWORD", "new-pw")
    text = path.read_text(encoding="utf-8")
    assert "\ufeff" not in text
    assert "CHANNEL_ID=123" in text


def test_set_value_keeps_the_crlf_style(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    path.write_bytes(b"DASHBOARD_PASSWORD=old\r\n# keep me\r\n")
    monkeypatch.setattr(secret_store, "env_path", lambda: path)
    monkeypatch.setattr(os, "environ", {})

    secret_store.set_value("DASHBOARD_PASSWORD", "new")

    data = path.read_bytes()
    assert b"DASHBOARD_PASSWORD=new\r\n" in data
    assert b"# keep me\r\n" in data




def test_ring_buffer_keeps_the_newest_records():
    handler = logs_page.RingBuffer(capacity=3)

    for index in range(5):
        handler.emit(_record(logging.INFO, f"line {index}"))

    assert [item["text"] for item in handler.records] == [
        "line 2", "line 3", "line 4"
    ]
    assert set(handler.records[0]) == {"ts", "level", "name", "text"}


def test_ring_buffer_trims_a_long_message():
    handler = logs_page.RingBuffer()

    handler.emit(_record(logging.INFO, "x" * 5000))

    assert len(handler.records[0]["text"]) == logs_page.MAX_TEXT


def test_read_lines_respects_the_limit(buffer):
    for index in range(10):
        buffer.emit(_record(logging.INFO, f"line {index}"))

    lines = logs_page.read_lines(limit=3)

    assert [item["text"] for item in lines] == ["line 7", "line 8", "line 9"]


def test_read_lines_respects_the_level_filter(buffer):
    buffer.emit(_record(logging.INFO, "info line"))
    buffer.emit(_record(logging.WARNING, "warn line"))
    buffer.emit(_record(logging.ERROR, "error line"))

    lines = logs_page.read_lines(limit=10, level="WARNING")

    assert [item["level"] for item in lines] == ["WARNING", "ERROR"]


def test_read_lines_respects_the_search_filter(buffer):
    buffer.emit(_record(logging.INFO, "HuntBot captcha solved"))
    buffer.emit(_record(logging.INFO, "cash check ok"))

    lines = logs_page.read_lines(limit=10, search="CAPTCHA")

    assert [item["text"] for item in lines] == ["HuntBot captcha solved"]


def test_read_lines_falls_back_to_the_activity_log(monkeypatch):
    monkeypatch.setattr(logs_page, "_HANDLER", None)
    monkeypatch.setattr(
        shared_state,
        "get_snapshot",
        lambda: {"activity_log": ["[12:00:02] newest", "[12:00:01] older"]},
    )

    lines = logs_page.read_lines(limit=10)

    assert [item["text"] for item in lines] == [
        "[12:00:01] older", "[12:00:02] newest"
    ]


def test_install_handler_is_idempotent(monkeypatch):
    monkeypatch.setattr(logs_page, "_HANDLER", None)
    root = logging.getLogger()
    before = [h for h in root.handlers if isinstance(h, logs_page.RingBuffer)]
    for handler in before:
        root.removeHandler(handler)
    try:
        first = logs_page.install_handler()
        second = logs_page.install_handler()

        assert first is second
        assert [h for h in root.handlers if isinstance(h, logs_page.RingBuffer)] == [
            first
        ]
    finally:
        for handler in [h for h in root.handlers if isinstance(h, logs_page.RingBuffer)]:
            root.removeHandler(handler)
        for handler in before:
            root.addHandler(handler)


@pytest.mark.asyncio
async def test_logs_route_clamps_lines_to_500(buffer):
    wide = logs_page.RingBuffer(capacity=600)
    for index in range(600):
        wide.emit(_record(logging.INFO, f"line {index}"))
    logs_page._HANDLER = wide
    try:
        response = await logs_page.handle_logs(
            FakeRequest(query={"lines": "9999"})
        )
    finally:
        logs_page._HANDLER = buffer

    data = json.loads(response.text)
    assert response.status == 200
    assert data["count"] == 500
    assert data["matching"] == 600
    assert data["buffered"] == 600
    assert data["total"] == 600
    assert len(data["lines"]) == 500
    assert data["lines"][-1]["text"] == "line 599"


@pytest.mark.asyncio
async def test_logs_route_reads_the_filters(buffer):
    buffer.emit(_record(logging.INFO, "hunt cycle done"))
    buffer.emit(_record(logging.ERROR, "hunt failed"))

    response = await logs_page.handle_logs(
        FakeRequest(query={"lines": "100", "level": "ERROR", "search": "fail"})
    )

    data = json.loads(response.text)
    assert [item["text"] for item in data["lines"]] == ["hunt failed"]


@pytest.mark.asyncio
async def test_logs_route_ignores_a_bad_line_count(buffer):
    buffer.emit(_record(logging.INFO, "only line"))

    response = await logs_page.handle_logs(FakeRequest(query={"lines": "abc"}))

    data = json.loads(response.text)
    assert data["count"] == 1
    assert data["lines"][0]["text"] == "only line"




@pytest.mark.asyncio
async def test_secrets_get_contains_no_value(env):
    response = await secrets_page.handle_secrets_list(FakeRequest())

    data = json.loads(response.text)
    assert response.status == 200
    assert set(data) == {"keys", "env_path"}
    assert data["env_path"] == "accounts.json"
    states = {item["key"]: item["state"] for item in data["keys"]}
    assert set(states) == set(secret_store.SECRET_KEYS) - set(
        secret_store.ACCOUNT_KEYS
    )
    assert set(states.values()) <= {"set", "unset"}
    for secret in ("old-token", "from-process", "abc123"):
        assert secret not in response.text


@pytest.mark.asyncio
async def test_secrets_post_rejects_an_unknown_key(env):
    path, _environ = env
    before = path.read_text(encoding="utf-8")

    response = await secrets_page.handle_secrets_set(
        FakeRequest({"key": "NOT_A_SECRET", "value": "value"})
    )

    assert response.status == 400
    assert json.loads(response.text)["error"]
    assert path.read_text(encoding="utf-8") == before


@pytest.mark.asyncio
async def test_secrets_post_rejects_an_empty_value(env):
    response = await secrets_page.handle_secrets_set(
        FakeRequest({"key": "TOKEN", "value": "   "})
    )

    assert response.status == 400
    assert json.loads(response.text)["error"]


@pytest.mark.asyncio
async def test_secrets_post_sets_a_value(env):
    path, environ = env

    response = await secrets_page.handle_secrets_set(
        FakeRequest({"key": "DASHBOARD_PASSWORD", "value": "brand-new"})
    )

    assert response.status == 200
    assert json.loads(response.text) == {"ok": True, "state": "set"}
    assert "brand-new" in path.read_text(encoding="utf-8")
    assert "brand-new" not in response.text
    assert environ["DASHBOARD_PASSWORD"] == "brand-new"


@pytest.mark.asyncio
async def test_secrets_post_clears_a_value(env):
    path, environ = env
    secret_store.set_value("DASHBOARD_PASSWORD", "pw-to-clear")

    response = await secrets_page.handle_secrets_clear(
        FakeRequest({"key": "DASHBOARD_PASSWORD"})
    )

    assert response.status == 200
    assert json.loads(response.text) == {"ok": True, "state": "unset"}
    assert "DASHBOARD_PASSWORD=" in path.read_text(encoding="utf-8")
    assert "pw-to-clear" not in path.read_text(encoding="utf-8")
    assert secret_store.status()["DASHBOARD_PASSWORD"] == "unset"
    assert "DASHBOARD_PASSWORD" not in environ


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["TOKEN", "PRAY_TOKEN", "CHANNEL_ID"])
async def test_secrets_post_rejects_an_account_key(env, key):
    response = await secrets_page.handle_secrets_set(
        FakeRequest({"key": key, "value": "some-value"})
    )

    assert response.status == 400
    assert "profile" in json.loads(response.text)["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["TOKEN", "PRAY_TOKEN", "CHANNEL_ID"])
async def test_secrets_clear_rejects_an_account_key(env, key):
    response = await secrets_page.handle_secrets_clear(FakeRequest({"key": key}))

    assert response.status == 400
    assert "profile" in json.loads(response.text)["error"]


@pytest.mark.asyncio
async def test_secrets_clear_rejects_an_unknown_key(env):
    response = await secrets_page.handle_secrets_clear(
        FakeRequest({"key": "NOT_A_SECRET"})
    )

    assert response.status == 400




class FakeRouter:
    def __init__(self):
        self.routes = []

    def add_get(self, path, handler):
        self.routes.append(("GET", path))

    def add_post(self, path, handler):
        self.routes.append(("POST", path))

    def add_delete(self, path, handler):
        self.routes.append(("DELETE", path))


class FakeApp:
    def __init__(self):
        self.router = FakeRouter()


class FakeDashboard:
    def guard(self, handler):
        return handler


def test_register_adds_both_pages_and_routes(monkeypatch):
    monkeypatch.setattr(webui, "_PAGES", {})
    app = FakeApp()
    dashboard = FakeDashboard()

    secrets_page.register(app, dashboard)
    logs_page.register(app, dashboard)

    pages = {page.slug: page for page in webui.pages(admin_open=True)}
    assert pages["accounts"].order == 85
    assert pages["accounts"].admin is True
    assert pages["logs"].order == 75
    assert pages["logs"].admin is True
    assert ("GET", "/api/secrets") in app.router.routes
    assert ("POST", "/api/secrets") in app.router.routes
    assert ("POST", "/api/secrets/clear") in app.router.routes
    assert ("GET", "/api/logs") in app.router.routes


def test_pages_use_the_shell_helpers_and_text_content():
    assert "api('/api/secrets')" in secrets_page._SCRIPT
    assert "api('/api/logs?'" in logs_page._SCRIPT
    for script in (secrets_page._SCRIPT, logs_page._SCRIPT):
        assert "toast(" in script
        assert "textContent" in script
        assert "innerHTML" not in script
    assert "input.type = 'password'" in secrets_page._SCRIPT
    assert "restart may be needed" in secrets_page._BODY
    assert 'id="lg-auto"' in logs_page._BODY
    assert 'id="lg-copy"' in logs_page._BODY




def test_secrets_script_confirms_clear_and_overwrite():
    assert "sc-path" not in secrets_page._SCRIPT
    assert "window.confirmDialog" in secrets_page._SCRIPT
    assert "already has a value" in secrets_page._SCRIPT
    assert "A restart may be needed" in secrets_page._SCRIPT
    assert "paintLive('error'" in secrets_page._SCRIPT
    assert "paintLive('paused'" in secrets_page._SCRIPT
    assert "paintLive('polling'" in secrets_page._SCRIPT


def test_unknown_key_error_repeats_no_submitted_text():
    """A secret pasted into the key box must not travel back to the page."""
    with pytest.raises(ValueError) as excinfo:
        secret_store._check_key("TOKEN-leaked-value")
    assert "leaked" not in str(excinfo.value)
    assert "TOKEN" not in str(excinfo.value)


def test_profile_read_error_propagates_for_account_keys(env, monkeypatch):
    def boom():
        raise RuntimeError("accounts read failed")

    monkeypatch.setattr(secret_store.account, "selected_values", boom)

    with pytest.raises(RuntimeError, match="accounts read failed"):
        secret_store._profile_values()
    with pytest.raises(RuntimeError, match="accounts read failed"):
        secret_store._effective("TOKEN", {"TOKEN": "from-file"}, {})
    assert (
        secret_store._effective(
            "DASHBOARD_PASSWORD", {"DASHBOARD_PASSWORD": "from-file"}, {}
        )
        == "from-file"
    )


def test_a_read_error_is_not_treated_as_an_empty_file(tmp_path, monkeypatch):
    """A failed read must raise, or the next write would drop every key."""
    monkeypatch.setattr(secret_store, "env_path", lambda: tmp_path)
    with pytest.raises(OSError):
        secret_store._read_text()


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
def test_set_value_makes_env_owner_only(env):
    import stat

    path, _ = env
    os.chmod(path, 0o644)
    secret_store.set_value("DASHBOARD_PASSWORD", "new-pw")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
