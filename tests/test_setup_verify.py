"""Tests for the one-login token check."""

import asyncio
import sys

import pytest

from cogs import setup_verify


class LoginFailure(Exception):
    """Stand-in for discord.LoginFailure."""


class FakeUser:
    name = "tester"
    id = 123456789


class FakeChannel:
    name = "general"


class FakePermissions:
    def __init__(self, send_messages=True):
        self.send_messages = send_messages


class FakeCategory:
    def __init__(self, name):
        self.name = name


class FakeGuildChannel:
    """A sendable text channel with an id, a category, and a position."""

    def __init__(
        self,
        channel_id,
        name,
        category=None,
        position=0,
        send_messages=True,
    ):
        self.id = channel_id
        self.name = name
        self.category = FakeCategory(category) if category is not None else None
        self.position = position
        self._send_messages = send_messages

    def permissions_for(self, me):
        return FakePermissions(self._send_messages)


class FakeAnnouncementChannel(FakeGuildChannel):
    """An announcement channel. The class name holds no blocked word."""


class FakeVoiceChannel(FakeGuildChannel):
    """The class name holds "voice", so the check must drop it."""


class FakeStageChannel(FakeGuildChannel):
    """The class name holds "stage", so the check must drop it."""


class FakeCategoryChannel(FakeGuildChannel):
    """The class name holds "category", so the check must drop it."""


class FakeThread(FakeGuildChannel):
    """The class name holds "thread", so the check must drop it."""


class FakeGuild:
    def __init__(self, guild_id, name, channels=(), me=None):
        self.id = guild_id
        self.name = name
        self.me = object() if me is None else me
        self.channels = list(channels)


class FakeClient:
    def __init__(self, user=None, channel=None, fail=None, hang=False, guilds=()):
        self.user = user
        self._channel = channel
        self._fail = fail
        self._hang = hang
        self.guilds = tuple(guilds)
        self._handlers = {}
        self.closed = False

    def event(self, function):
        self._handlers[function.__name__] = function
        return function

    def get_channel(self, channel_id):
        return self._channel

    async def start(self, token):
        if self._fail is not None:
            raise self._fail
        if self._hang:
            await asyncio.Event().wait()
            return
        await self._handlers["on_ready"]()

    async def close(self):
        self.closed = True


class TestVerify:
    @pytest.mark.asyncio
    async def test_a_good_token_and_channel_pass(self):
        result = await setup_verify.verify_async(
            "token",
            "987654321098765432",
            client_factory=lambda: FakeClient(FakeUser(), FakeChannel()),
        )
        assert result.ok is True
        assert result.account == "tester"
        assert result.channel == "general"

    @pytest.mark.asyncio
    async def test_a_refused_token_is_reported(self):
        result = await setup_verify.verify_async(
            "token",
            "987654321098765432",
            client_factory=lambda: FakeClient(fail=LoginFailure()),
        )
        assert result.ok is False
        assert result.error == "Discord refused the token"

    @pytest.mark.asyncio
    async def test_a_missing_channel_is_reported(self):
        result = await setup_verify.verify_async(
            "token",
            "987654321098765432",
            client_factory=lambda: FakeClient(FakeUser()),
        )
        assert result.ok is False
        assert "cannot see that channel" in result.error

    @pytest.mark.asyncio
    async def test_a_silent_discord_times_out(self):
        result = await setup_verify.verify_async(
            "token",
            "987654321098765432",
            timeout=0.05,
            client_factory=lambda: FakeClient(hang=True),
        )
        assert result.ok is False
        assert "did not answer" in result.error

    @pytest.mark.asyncio
    async def test_a_missing_token_is_refused_before_login(self):
        def factory():
            raise AssertionError("the client must not start")

        result = await setup_verify.verify_async("", "987654321098765432", client_factory=factory)
        assert result.ok is False
        assert result.error == "a token is required"

    @pytest.mark.asyncio
    async def test_a_channel_with_letters_is_refused(self):
        result = await setup_verify.verify_async("token", "abc", client_factory=lambda: None)
        assert result.ok is False
        assert "digits only" in result.error

    @pytest.mark.asyncio
    async def test_a_missing_discord_module_is_reported(self, monkeypatch):
        monkeypatch.setitem(sys.modules, "discord", None)
        result = await setup_verify.verify_async("token", "987654321098765432")
        assert result.ok is False
        assert "not installed" in result.error

    @pytest.mark.asyncio
    async def test_the_client_closes_after_a_pass(self):
        client = FakeClient(FakeUser(), FakeChannel())
        await setup_verify.verify_async(
            "token", "987654321098765432", client_factory=lambda: client
        )
        assert client.closed is True

    @pytest.mark.asyncio
    async def test_the_result_never_holds_the_token(self):
        result = await setup_verify.verify_async(
            "super-secret-token",
            "987654321098765432",
            client_factory=lambda: FakeClient(FakeUser(), FakeChannel()),
        )
        assert "super-secret-token" not in repr(result)


class FetchOnlyClient(FakeClient):
    """The channel is not in the cache, so the check must fetch it."""

    def get_channel(self, channel_id):
        return None

    async def fetch_channel(self, channel_id):
        return self._channel


class TestVerifyFetch:
    @pytest.mark.asyncio
    async def test_a_channel_outside_the_cache_is_fetched(self):
        result = await setup_verify.verify_async(
            "token",
            "987654321098765432",
            client_factory=lambda: FetchOnlyClient(FakeUser(), FakeChannel()),
        )
        assert result.ok is True
        assert result.channel == "general"


class GuildOnlyClient(FakeClient):
    """The guild cache holds the channel, so no lookup is allowed."""

    def get_channel(self, channel_id):
        raise AssertionError("the guild cache already holds that channel")


class TestVerifyGuilds:
    def test_the_result_defaults_to_no_guilds(self):
        result = setup_verify.VerifyResult(True)

        assert result.guilds == ()

    @pytest.mark.asyncio
    async def test_an_empty_channel_returns_the_sorted_guilds(self):
        guilds = [
            FakeGuild("2", "Beta", [FakeGuildChannel("20", "beta-chat")]),
            FakeGuild("1", "Alpha", [FakeGuildChannel("10", "alpha-chat")]),
        ]

        result = await setup_verify.verify_async(
            "token",
            "",
            client_factory=lambda: FakeClient(FakeUser(), guilds=guilds),
        )

        assert result.ok is True
        assert result.channel == ""
        assert [guild.name for guild in result.guilds] == ["Alpha", "Beta"]
        assert result.guilds[0].channels[0].name == "alpha-chat"

    @pytest.mark.asyncio
    async def test_a_listed_channel_passes_without_a_lookup(self):
        guild = FakeGuild(
            "1",
            "Alpha",
            [FakeGuildChannel("987654321098765432", "general")],
        )

        result = await setup_verify.verify_async(
            "token",
            "987654321098765432",
            client_factory=lambda: GuildOnlyClient(FakeUser(), guilds=[guild]),
        )

        assert result.ok is True
        assert result.channel == "general"

    @pytest.mark.asyncio
    async def test_a_channel_absent_from_the_guild_list_fails(self):
        guild = FakeGuild("1", "Alpha", [FakeGuildChannel("111", "general")])

        result = await setup_verify.verify_async(
            "token",
            "987654321098765432",
            client_factory=lambda: FakeClient(FakeUser(), guilds=[guild]),
        )

        assert result.ok is False
        assert "cannot see that channel" in result.error

    @pytest.mark.asyncio
    async def test_blocked_channel_types_are_excluded(self):
        guild = FakeGuild(
            "1",
            "Alpha",
            [
                FakeGuildChannel("1", "general"),
                FakeVoiceChannel("2", "voice"),
                FakeStageChannel("3", "stage"),
                FakeCategoryChannel("4", "category"),
                FakeThread("5", "thread"),
            ],
        )

        result = await setup_verify.verify_async(
            "token",
            "",
            client_factory=lambda: FakeClient(FakeUser(), guilds=[guild]),
        )

        assert [channel.id for channel in result.guilds[0].channels] == ["1"]

    @pytest.mark.asyncio
    async def test_a_channel_without_send_permission_is_excluded(self):
        guild = FakeGuild(
            "1",
            "Alpha",
            [
                FakeGuildChannel("1", "open"),
                FakeGuildChannel("2", "read-only", send_messages=False),
            ],
        )

        result = await setup_verify.verify_async(
            "token",
            "",
            client_factory=lambda: FakeClient(FakeUser(), guilds=[guild]),
        )

        assert [channel.id for channel in result.guilds[0].channels] == ["1"]

    @pytest.mark.asyncio
    async def test_an_announcement_channel_is_included(self):
        guild = FakeGuild("1", "Alpha", [FakeAnnouncementChannel("1", "news")])

        result = await setup_verify.verify_async(
            "token",
            "",
            client_factory=lambda: FakeClient(FakeUser(), guilds=[guild]),
        )

        assert [channel.name for channel in result.guilds[0].channels] == ["news"]

    @pytest.mark.asyncio
    async def test_a_guild_with_no_sendable_channel_is_omitted(self):
        guild = FakeGuild(
            "1",
            "Empty",
            [
                FakeVoiceChannel("1", "voice"),
                FakeGuildChannel("2", "read-only", send_messages=False),
            ],
        )

        result = await setup_verify.verify_async(
            "token",
            "",
            client_factory=lambda: FakeClient(FakeUser(), guilds=[guild]),
        )

        assert result.guilds == ()

    @pytest.mark.asyncio
    async def test_guilds_and_channels_are_sorted(self):
        guilds = [
            FakeGuild(
                "2",
                "beta",
                [
                    FakeGuildChannel("1", "zeta", category="General", position=2),
                    FakeGuildChannel("2", "Beta", category="General", position=1),
                    FakeGuildChannel(
                        "3", "news", category="Announcements", position=5
                    ),
                    FakeGuildChannel("4", "root"),
                ],
            ),
            FakeGuild("1", "Alpha", [FakeGuildChannel("5", "chat")]),
        ]

        result = await setup_verify.verify_async(
            "token",
            "",
            client_factory=lambda: FakeClient(FakeUser(), guilds=guilds),
        )

        assert [guild.name for guild in result.guilds] == ["Alpha", "beta"]
        assert [
            (channel.category, channel.position, channel.name)
            for channel in result.guilds[1].channels
        ] == [
            ("", 0, "root"),
            ("Announcements", 5, "news"),
            ("General", 1, "Beta"),
            ("General", 2, "zeta"),
        ]

    @pytest.mark.asyncio
    async def test_the_token_never_reaches_the_guild_result(self):
        guild = FakeGuild("1", "Alpha", [FakeGuildChannel("1", "general")])

        result = await setup_verify.verify_async(
            "super-secret-token",
            "",
            client_factory=lambda: FakeClient(FakeUser(), guilds=[guild]),
        )

        assert "super-secret-token" not in repr(result)

    def test_a_module_without_news_channel_still_collects(self):
        class FakeDiscordModule:
            Thread = FakeThread
            VoiceChannel = FakeVoiceChannel
            StageChannel = FakeStageChannel
            CategoryChannel = FakeCategoryChannel
            TextChannel = FakeGuildChannel

        guild = FakeGuild(
            "1",
            "Alpha",
            [FakeGuildChannel("1", "general"), FakeVoiceChannel("2", "voice")],
        )

        guilds = setup_verify._collect_guilds([guild], FakeDiscordModule())

        assert [channel.id for channel in guilds[0].channels] == ["1"]

    @pytest.mark.asyncio
    async def test_a_guild_failure_still_signals_ready(self):
        class ExplodingGuild:
            id = "1"
            name = "Alpha"
            me = object()

            @property
            def channels(self):
                raise RuntimeError("boom")

        result = await setup_verify.verify_async(
            "token",
            "",
            timeout=2,
            client_factory=lambda: FakeClient(
                FakeUser(), guilds=[ExplodingGuild()]
            ),
        )

        assert result.ok is True
        assert result.account == "tester"
        assert result.guilds == ()
