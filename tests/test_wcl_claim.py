"""Tests for the WCL 'Claim Rewards' button (checklist:claim) click path in main.py."""

from unittest import mock

import pytest

from main import _find_checklist_claim_button, click_checklist_claim


class TestFindChecklistClaimButton:
    """Recursive custom_id lookup for the checklist:claim button."""

    def test_finds_button_in_nested_action_row(self):
        """Button nested inside an ActionRow inside a Container is found."""
        components = [
            {
                "type": 8,
                "components": [
                    {
                        "type": 9,
                        "components": [
                            {"type": 2, "custom_id": "quest_tabs_checklist", "label": "Daily"},
                            {"type": 2, "custom_id": "quest_tabs_weekly", "label": "Weekly"},
                            {"type": 2, "custom_id": "quest_tabs_quests", "label": "Quests"},
                        ],
                    },
                    {
                        "type": 9,
                        "components": [
                            {"type": 2, "custom_id": "checklist:claim", "label": "Claim Rewards", "disabled": False},
                        ],
                    },
                ],
            },
        ]
        btn = _find_checklist_claim_button(components)
        assert btn is not None
        assert btn["custom_id"] == "checklist:claim"
        assert btn["disabled"] is False

    def test_returns_none_when_absent(self):
        """No checklist:claim button → None, no crash."""
        components = [
            {"type": 9, "components": [{"type": 2, "custom_id": "quest_tabs_weekly", "label": "Weekly"}]},
        ]
        assert _find_checklist_claim_button(components) is None

    def test_returns_none_on_empty(self):
        assert _find_checklist_claim_button([]) is None


class TestClickChecklistClaim:
    """The /interactions POST payload and guards."""

    @pytest.fixture
    def bot_mock(self):
        bot = mock.MagicMock()
        bot.ws.session_id = "fake_session_id"
        bot.local_headers = {"Authorization": "token", "Content-Type": "application/json"}
        return bot

    def _channel(self):
        ch = mock.MagicMock()
        ch.id = 123456
        ch.guild.id = 654321
        return ch

    def _message(self):
        msg = mock.MagicMock()
        msg.id = 98765
        msg.flags.value = 32768
        return msg

    @pytest.mark.asyncio
    async def test_payload_matches_autoquest_interact(self, bot_mock, monkeypatch):
        """POST body mirrors AutoQuest._interact: type 3, component_type 2, custom_id."""
        captured = {}

        class FakeResp:
            status = 204

            async def text(self):
                return ""

        class FakePost:
            def __init__(self, url, json=None, headers=None):
                captured["url"] = url
                captured["json"] = json
                captured["headers"] = headers

            async def __aenter__(self):
                return FakeResp()

            async def __aexit__(self, *a):
                return False

        class FakeSession:
            def post(self, url, json=None, headers=None):
                return FakePost(url, json=json, headers=headers)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

        monkeypatch.setattr("main.aiohttp.ClientSession", FakeSession)

        ok = await click_checklist_claim(bot_mock, self._channel(), self._message())

        assert ok is True
        assert captured["url"] == "https://discord.com/api/v9/interactions"
        payload = captured["json"]
        assert payload["type"] == 3
        assert payload["application_id"] == "408785106942164992"
        assert payload["channel_id"] == "123456"
        assert payload["message_id"] == "98765"
        assert payload["guild_id"] == "654321"
        assert payload["session_id"] == "fake_session_id"
        assert payload["message_flags"] == 32768
        assert payload["data"] == {"component_type": 2, "custom_id": "checklist:claim"}
        assert captured["headers"] == bot_mock.local_headers

    @pytest.mark.asyncio
    async def test_returns_false_without_session_id(self, bot_mock, monkeypatch):
        """No gateway session_id → no POST attempted, returns False."""
        bot_mock.ws.session_id = None
        post_called = []

        class FakeSession:
            def post(self, *a, **k):
                post_called.append(a)
                raise AssertionError("should not POST without session_id")

        monkeypatch.setattr("main.aiohttp.ClientSession", FakeSession)
        ok = await click_checklist_claim(bot_mock, self._channel(), self._message())
        assert ok is False
        assert post_called == []

    @pytest.mark.asyncio
    async def test_returns_false_on_http_error(self, bot_mock, monkeypatch):
        """Non-204 response → False."""

        class FakeResp:
            status = 400

            async def text(self):
                return "bad request"

        class FakePost:
            def __init__(self, *a, **k):
                pass

            async def __aenter__(self):
                return FakeResp()

            async def __aexit__(self, *a):
                return False

        class FakeSession:
            def post(self, *a, **k):
                return FakePost()

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

        monkeypatch.setattr("main.aiohttp.ClientSession", FakeSession)
        ok = await click_checklist_claim(bot_mock, self._channel(), self._message())
        assert ok is False
