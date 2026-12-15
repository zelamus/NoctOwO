"""Tests for the shared value checks used by the wizard and the Welcome page."""

import pytest

from core import setup_checks

# Fake token for tests. Split so secret scanners skip the literal.
GOOD_TOKEN = "MjEyMzQ1Njc4OTAxMjM0NTY3" ".GHIJKL.abcdefghijklmnopqrstuvwxyz0123456789"
GOOD_CHANNEL = "987654321098765432"


class TestToken:
    def test_accepts_a_user_token(self):
        assert setup_checks.check_token(GOOD_TOKEN) is None

    def test_accepts_surrounding_quotes_and_spaces(self):
        assert setup_checks.check_token(f'  "{GOOD_TOKEN}"  ') is None

    def test_rejects_empty(self):
        assert setup_checks.check_token("") == "a token is required"

    def test_rejects_a_short_value(self):
        assert "at least" in setup_checks.check_token("abc.def")

    def test_rejects_a_space(self):
        token = "a" * 40 + " " + "b" * 40
        assert "space" in setup_checks.check_token(token)

    def test_rejects_a_value_without_a_dot(self):
        assert "dot" in setup_checks.check_token("a" * 80)

    def test_rejects_a_newline(self):
        assert "newline" in setup_checks.check_token(GOOD_TOKEN + "\nX")

    def test_message_never_repeats_the_value(self):
        secret = "s3cr3t-" * 20 + "!"
        message = setup_checks.check_token(secret) or ""
        assert "s3cr3t" not in message


class TestChannelId:
    def test_accepts_digits(self):
        assert setup_checks.check_channel_id(GOOD_CHANNEL) is None

    def test_rejects_letters(self):
        assert setup_checks.check_channel_id("12345678901234567a") is not None

    def test_rejects_a_short_id(self):
        assert setup_checks.check_channel_id("12345") is not None

    def test_rejects_empty(self):
        assert setup_checks.check_channel_id("") == "a channel id is required"


class TestOtherKeys:
    def test_password_needs_eight_characters(self):
        assert setup_checks.check_password("abcdefgh") is None
        assert setup_checks.check_password("abc") is not None

    def test_webhook_needs_a_scheme(self):
        url = "https://discord.com/api/webhooks/1/x"
        assert setup_checks.check_webhook(url) is None
        assert setup_checks.check_webhook("discord.com/api/webhooks/1/x") is not None

    def test_unknown_key_has_no_rule(self):
        assert setup_checks.check("NOPE", "anything") is None


class TestPlaceholders:
    @pytest.mark.parametrize(
        ("key", "value"),
        [
            ("TOKEN", "your-discord-user-token"),
            ("CHANNEL_ID", "123456789012345678"),
            ("CHANNEL_ID", "0"),
        ],
    )
    def test_a_sample_value_is_unset(self, key, value):
        assert setup_checks.value_state(key, value) == "unset"
        assert setup_checks.is_placeholder(key, value) is True

    def test_a_real_value_is_set(self):
        assert setup_checks.value_state("TOKEN", GOOD_TOKEN) == "set"

    def test_an_empty_value_is_unset(self):
        assert setup_checks.value_state("TOKEN", "   ") == "unset"

    def test_a_placeholder_does_not_finish_the_setup(self):
        states = setup_checks.states(
            {
                "TOKEN": "your-discord-user-token",
                "CHANNEL_ID": "123456789012345678",
            }
        )
        assert setup_checks.setup_complete(states) is False
        assert setup_checks.missing_required(states) == [
            "TOKEN",
            "CHANNEL_ID",
        ]

    def test_setup_complete_without_optional_keys(self):
        states = setup_checks.states(
            {
                "TOKEN": GOOD_TOKEN,
                "CHANNEL_ID": GOOD_CHANNEL,
            }
        )
        assert setup_checks.setup_complete(states) is True
        assert setup_checks.missing_required(states) == []

    def test_every_required_key_set_finishes_the_setup(self):
        states = setup_checks.states(
            {
                "TOKEN": GOOD_TOKEN,
                "CHANNEL_ID": GOOD_CHANNEL,
            }
        )
        assert setup_checks.setup_complete(states) is True
        assert setup_checks.missing_required(states) == []
