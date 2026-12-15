"""Tests for the captcha solver helpers and the YesCaptcha client."""

import pytest

from cogs.captcha import (
    HCAPTCHA_SITEKEY,
    OWOBOT_CAPTCHA_URL,
    POINTS_PER_SOLVE,
    YesCaptchaClient,
    build_alert_payload,
    button_labels_from_components,
    classify_captcha,
    send_alert,
    valid_snowflake,
    valid_webhook_url,
)


class FakeResponse:
    """One fake HTTP response with an async context manager."""

    def __init__(self, status=200, data=None, text_value=""):
        self.status = status
        self._data = {} if data is None else data
        self._text = text_value

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def json(self):
        return self._data

    async def text(self):
        return self._text


class FakeSession:
    """One fake session with queued responses."""

    def __init__(self, responses=()):
        self._responses = list(responses)
        self.calls = []

    def _next(self, method, url, kwargs):
        self.calls.append((method, url, kwargs))
        if self._responses:
            return self._responses.pop(0)
        return FakeResponse(200, {})

    def post(self, url, **kwargs):
        return self._next("POST", url, kwargs)

    def get(self, url, **kwargs):
        return self._next("GET", url, kwargs)


class RaisingSession:
    """One fake session. Each request raises an error."""

    def __init__(self):
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        raise RuntimeError("boom")

    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        raise RuntimeError("boom")


def test_classify_hcaptcha_by_link():
    text = "Solve it at https://owobot.com/captcha now"
    assert classify_captcha(text, False, []) == "hcaptcha"


def test_classify_hcaptcha_by_verify_label():
    assert classify_captcha("", False, ["Verify"]) == "hcaptcha"
    assert classify_captcha("hello", False, ["Click to verify"]) == "hcaptcha"


def test_classify_hcaptcha_by_word():
    assert classify_captcha("an hcaptcha challenge", False, []) == "hcaptcha"


def test_classify_hcaptcha_checks_first():
    text = "letterword 5 letters at owobot.com/captcha"
    assert classify_captcha(text, True, []) == "hcaptcha"


def test_classify_letterword():
    assert classify_captcha("type the letterword", True, []) == "letterword"
    assert classify_captcha("enter 5 letters", True, []) == "letterword"
    assert classify_captcha("enter 6 chars", True, []) == "letterword"


def test_classify_letterword_needs_image():
    assert classify_captcha("letterword 5 letters", False, []) == ""


def test_classify_empty():
    assert classify_captcha("", False, []) == ""
    assert classify_captcha("just chatting", False, ["Chat"]) == ""


def test_button_labels_from_components_nested():
    components = [
        {
            "type": 1,
            "components": [
                {"type": 2, "label": "Verify", "custom_id": "verify_btn"},
                {"type": 2, "label": "Cancel", "custom_id": 123},
            ],
        },
        {"label": "Outer", "extra": [{"custom_id": "deep_id"}]},
    ]
    labels = button_labels_from_components(components)
    assert "Verify" in labels
    assert "verify_btn" in labels
    assert "Cancel" in labels
    assert "Outer" in labels
    assert "deep_id" in labels
    assert 123 not in labels


def test_button_labels_from_components_empty():
    assert button_labels_from_components(None) == []
    assert button_labels_from_components([]) == []
    assert button_labels_from_components({}) == []


def test_valid_snowflake():
    assert valid_snowflake("12345678901234567") is True
    assert valid_snowflake("12345678901234567890") is True
    assert valid_snowflake("1234567890123456") is False
    assert valid_snowflake("123456789012345678901") is False
    assert valid_snowflake("abcdefghijklmnopq") is False
    assert valid_snowflake("") is False
    assert valid_snowflake(None) is False


def test_valid_webhook_url():
    assert valid_webhook_url("https://discord.com/api/webhooks/1/x") is True
    assert valid_webhook_url("https://discordapp.com/api/webhooks/1/x") is True
    assert valid_webhook_url("http://discord.com/api/webhooks/1/x") is False
    assert valid_webhook_url("https://example.com/api/webhooks/1/x") is False
    assert valid_webhook_url("") is False
    assert valid_webhook_url(None) is False


def test_build_alert_payload_valid_ping():
    payload = build_alert_payload(
        "on_captcha_solve",
        username="Lewazus",
        ping_user_id="12345678901234567",
    )
    assert payload["content"] == "<@12345678901234567>"
    embed = payload["embeds"][0]
    assert "Lewazus" in embed["title"]
    assert embed["color"] == 0x2ECC71


def test_build_alert_payload_invalid_ping_omits_content():
    payload = build_alert_payload("on_captcha_solve_fail", ping_user_id="nope")
    assert "content" not in payload
    assert payload["embeds"][0]["color"] == 0xE74C3C


def test_build_alert_payload_unknown_event():
    assert build_alert_payload("on_something_else") is None
    assert build_alert_payload("") is None


def test_build_alert_payload_colors():
    assert build_alert_payload("on_captcha")["embeds"][0]["color"] == 0xCF5319
    assert build_alert_payload("on_captcha_solve")["embeds"][0]["color"] == 0x2ECC71
    assert build_alert_payload("on_captcha_ban")["embeds"][0]["color"] == 0xE74C3C
    assert (
        build_alert_payload("on_captcha_no_credits")["embeds"][0]["color"]
        == 0xF1C40F
    )
    assert (
        build_alert_payload("on_captcha_reminder")["embeds"][0]["color"]
        == 0xF1C40F
    )


def test_build_alert_payload_captcha_jump_link():
    payload = build_alert_payload("on_captcha", username="Lewazus")
    desc = payload["embeds"][0]["description"]
    assert f"[OwO Captcha]({OWOBOT_CAPTCHA_URL})" in desc
    assert "Lewazus" in payload["embeds"][0]["title"]
    jump = "https://discord.com/channels/1/2/3"
    payload = build_alert_payload("on_captcha", jump_url=jump)
    assert f"[OwO Captcha]({jump})" in payload["embeds"][0]["description"]


def test_client_init():
    client = YesCaptchaClient("  secret-key  ")
    assert client.api_key == "secret-key"
    assert client.balance is None
    assert client._cookie_cache == {}
    assert "client_id=408785106942164992" in client._auth_url
    assert client._payload["authorize"] is True
    assert client._payload["location_context"]["guild_id"] == "10000"
    assert POINTS_PER_SOLVE == 30
    assert HCAPTCHA_SITEKEY == "a6a1d5ce-612d-472d-8e37-7601408fbc09"


@pytest.mark.asyncio
async def test_get_balance_success():
    client = YesCaptchaClient("secret-key")
    session = FakeSession([FakeResponse(200, {"errorId": 0, "balance": 123})])
    result = await client.get_balance(session)
    assert result == 123
    assert client.balance == 123
    method, url, kwargs = session.calls[0]
    assert method == "POST"
    assert url == "https://api.yescaptcha.com/getBalance"
    assert kwargs["json"] == {"clientKey": "secret-key"}
    assert kwargs["timeout"] == 10


@pytest.mark.asyncio
async def test_get_balance_api_error_keeps_old_balance():
    client = YesCaptchaClient("secret-key")
    client.balance = 77
    session = FakeSession(
        [FakeResponse(200, {"errorId": 1, "errorCode": "BAD_KEY"})]
    )
    result = await client.get_balance(session)
    assert result == 77
    assert client.balance == 77


@pytest.mark.asyncio
async def test_get_balance_http_500_keeps_old_balance():
    client = YesCaptchaClient("secret-key")
    client.balance = 55
    session = FakeSession([FakeResponse(500, {})])
    result = await client.get_balance(session)
    assert result == 55
    assert client.balance == 55


@pytest.mark.asyncio
async def test_get_balance_exception_keeps_old_balance():
    client = YesCaptchaClient("secret-key")
    client.balance = 9
    result = await client.get_balance(RaisingSession())
    assert result == 9
    assert client.balance == 9


@pytest.mark.asyncio
async def test_send_alert_success():
    payload = build_alert_payload("on_captcha_solve_fail")
    session = FakeSession([FakeResponse(204, {})])
    ok = await send_alert(session, "https://discord.com/api/webhooks/1/x", payload)
    assert ok is True
    method, _url, kwargs = session.calls[0]
    assert method == "POST"
    assert kwargs["json"] == payload
    assert kwargs["timeout"] == 10


@pytest.mark.asyncio
async def test_send_alert_failure_status_and_exception():
    payload = build_alert_payload("on_captcha")
    url = "https://discord.com/api/webhooks/1/x"
    session = FakeSession([FakeResponse(500, {})])
    assert await send_alert(session, url, payload) is False
    assert await send_alert(RaisingSession(), url, payload) is False
