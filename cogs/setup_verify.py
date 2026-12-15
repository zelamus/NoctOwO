"""setup_verify.py — check a token and read the servers and channels.

The welcome page calls this module after the user enters a token. One login
returns the account name and every server channel that the account can post
in. A channel ID is optional, so the page can check a typed ID as a fallback.

No function here logs or returns the token. The result holds the account
name, the account id, channel names, and channel ids only.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

DEFAULT_TIMEOUT_S = 90.0
MAX_GUILDS = 300
MAX_CHANNELS_PER_GUILD = 500


@dataclass(frozen=True)
class ChannelInfo:
    """One channel that the account can post in."""

    id: str
    name: str
    category: str = ""
    position: int = 0


@dataclass(frozen=True)
class GuildInfo:
    """One server with at least one sendable text channel."""

    id: str
    name: str
    channels: tuple[ChannelInfo, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class VerifyResult:
    """The outcome of one login check. ``ok`` is True only on a full pass."""

    ok: bool
    account: str = ""
    user_id: str = ""
    channel: str = ""
    error: str = ""
    guilds: tuple[GuildInfo, ...] = field(default_factory=tuple)


def _fail(message: str, account: str = "", user_id: str = "") -> VerifyResult:
    return VerifyResult(False, account=account, user_id=user_id, error=message)


def _is_sendable_text(channel: object, guild_me: object, discord_module) -> bool:
    """True for a text or announcement channel that accepts a message."""
    if discord_module is not None:

        def _kind(name):
            kind = getattr(discord_module, name, None)
            return kind if isinstance(kind, type) else None

        blocked = tuple(
            kind
            for kind in (
                _kind("Thread"),
                _kind("VoiceChannel"),
                _kind("StageChannel"),
                _kind("CategoryChannel"),
            )
            if kind is not None
        )
        if blocked and isinstance(channel, blocked):
            return False
        allowed = tuple(
            kind
            for kind in (_kind("TextChannel"), _kind("NewsChannel"))
            if kind is not None
        )
        if not allowed or not isinstance(channel, allowed):
            return False
    else:
        kind = type(channel).__name__.lower()
        if any(word in kind for word in ("voice", "stage", "category", "thread")):
            return False
    if guild_me is None:
        return True
    permissions_for = getattr(channel, "permissions_for", None)
    if not callable(permissions_for):
        return True
    try:
        return bool(permissions_for(guild_me).send_messages)
    except Exception:
        return False


def _collect_guilds(guilds: object, discord_module) -> tuple[GuildInfo, ...]:
    """Turn the client guild cache into sorted, sendable channels."""
    result: list[GuildInfo] = []
    for guild in guilds or ():
        if len(result) >= MAX_GUILDS:
            break
        name = str(getattr(guild, "name", "") or "").strip()
        guild_id = str(getattr(guild, "id", "") or "")
        if not guild_id:
            continue
        guild_me = getattr(guild, "me", None)
        channels: list[ChannelInfo] = []
        for channel in getattr(guild, "channels", ()) or ():
            if len(channels) >= MAX_CHANNELS_PER_GUILD:
                break
            if not _is_sendable_text(channel, guild_me, discord_module):
                continue
            channel_id = str(getattr(channel, "id", "") or "")
            channel_name = str(getattr(channel, "name", "") or "").strip()
            if not channel_id or not channel_name:
                continue
            category = getattr(channel, "category", None)
            category_name = str(getattr(category, "name", "") or "").strip()
            channels.append(
                ChannelInfo(
                    id=channel_id,
                    name=channel_name,
                    category=category_name,
                    position=int(getattr(channel, "position", 0) or 0),
                )
            )
        if not channels:
            continue
        channels.sort(key=lambda item: (item.category.casefold(), item.position, item.name.casefold()))
        result.append(GuildInfo(id=guild_id, name=name or guild_id, channels=tuple(channels)))
    result.sort(key=lambda item: item.name.casefold())
    return tuple(result)


def _find_channel(guilds: tuple[GuildInfo, ...], channel_number: int) -> ChannelInfo | None:
    wanted = str(channel_number)
    for guild in guilds:
        for channel in guild.channels:
            if channel.id == wanted:
                return channel
    return None


def _fallback_guild_me(client: object, channel: object):
    """Return the guild member object for a fallback channel, when known."""
    guild = getattr(channel, "guild", None)
    guild_me = getattr(guild, "me", None)
    if guild_me is not None:
        return guild_me
    try:
        wanted_id = str(getattr(channel, "id", "") or "")
        wanted_guild = getattr(channel, "guild_id", None)
        if wanted_guild is None and guild is not None:
            wanted_guild = getattr(guild, "id", None)
        for candidate in getattr(client, "guilds", ()) or ():
            if wanted_guild is not None and str(getattr(candidate, "id", "") or "") == str(wanted_guild):
                return getattr(candidate, "me", None)
            if wanted_id:
                for member_channel in getattr(candidate, "channels", ()) or ():
                    if str(getattr(member_channel, "id", "") or "") == wanted_id:
                        return getattr(candidate, "me", None)
    except Exception:
        return None
    return None


async def verify_async(
    token: str,
    channel_id: str = "",
    timeout: float = DEFAULT_TIMEOUT_S,
    client_factory: object | None = None,
) -> VerifyResult:
    """Sign in with ``token`` and read the sendable channels.

    ``channel_id`` is optional. When it is set, the result fails unless the
    account can post in that channel. ``client_factory`` exists for tests.
    """
    token = str(token or "").strip()
    channel_text = str(channel_id or "").strip()
    if not token:
        return _fail("a token is required")
    channel_number = 0
    if channel_text:
        try:
            channel_number = int(channel_text)
        except ValueError:
            return _fail("the channel id must hold digits only")
        if channel_number <= 0:
            return _fail("the channel id must be a positive number")

    discord_module = None
    if client_factory is None:
        try:
            import discord
        except ImportError:
            return _fail("discord.py-self is not installed")
        client_factory = discord.Client
        discord_module = discord

    client = client_factory()
    seen: dict[str, object] = {}
    ready = asyncio.Event()

    @client.event
    async def on_ready() -> None:
        user = client.user
        if user is not None:
            seen["account"] = getattr(user, "name", "") or ""
            seen["user_id"] = str(getattr(user, "id", "") or "")
        try:
            guilds = _collect_guilds(getattr(client, "guilds", ()) or (), discord_module)
            seen["guilds"] = guilds
            if channel_number:
                channel = _find_channel(guilds, channel_number)
                if channel is not None:
                    seen["channel"] = channel.name
                else:
                    channel = client.get_channel(channel_number)
                    if channel is None:
                        fetch = getattr(client, "fetch_channel", None)
                        if fetch is not None:
                            try:
                                channel = await fetch(channel_number)
                            except Exception:
                                channel = None
                    if channel is not None and _is_sendable_text(
                        channel,
                        _fallback_guild_me(client, channel),
                        discord_module,
                    ):
                        seen["channel"] = getattr(channel, "name", "") or ""
        finally:
            ready.set()

    start_task = asyncio.ensure_future(client.start(token))
    ready_task = asyncio.ensure_future(ready.wait())
    try:
        done, _ = await asyncio.wait(
            {start_task, ready_task},
            timeout=timeout,
            return_when=asyncio.FIRST_COMPLETED,
        )
        if not done:
            return _fail(f"Discord did not answer within {timeout:.0f} s")
        if start_task in done and not ready_task.done():
            start_task.result()
    except Exception as exc:
        if type(exc).__name__ == "LoginFailure":
            return _fail("Discord refused the token")
        return _fail(f"the check failed: {type(exc).__name__}")
    finally:
        await client.close()
        for task in (start_task, ready_task):
            task.cancel()
        await asyncio.gather(start_task, ready_task, return_exceptions=True)

    account = str(seen.get("account", "") or "")
    user_id = str(seen.get("user_id", "") or "")
    guilds = seen.get("guilds") or ()
    if channel_number and not seen.get("channel"):
        return _fail(
            "the token works, but the account cannot see that channel",
            account=account,
            user_id=user_id,
        )
    return VerifyResult(
        True,
        account=account,
        user_id=user_id,
        channel=str(seen.get("channel", "") or ""),
        guilds=guilds,
    )


def verify_sync(
    token: str,
    channel_id: str = "",
    timeout: float = DEFAULT_TIMEOUT_S,
) -> VerifyResult:
    """Run :func:`verify_async` from synchronous code."""
    return asyncio.run(verify_async(token, channel_id, timeout=timeout))
