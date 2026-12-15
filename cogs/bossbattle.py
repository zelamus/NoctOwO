# This file is part of owo-dusk.
#
# Copyright (c) 2024-present EchoQuill
#
# Portions of this file are based on code by EchoQuill, licensed under the
# GNU General Public License v3.0 (GPL-3.0).
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

import asyncio
import contextlib
import datetime
import json
import os
import time

from discord.ext import commands

import components_v2 as comp
from core import config, shared_state

PLANNED_LIMIT = 20
BOSS_STATE_FILE = "boss_state.json"

SECTION = "Boss"
DRY_RUN_DEFAULT = True


def _payload_may_be_message_create(msg):
    """Return False only when the raw text rules out MESSAGE_CREATE."""
    if isinstance(msg, str):
        return "MESSAGE_CREATE" in msg
    if isinstance(msg, (bytes, bytearray)):
        return b"MESSAGE_CREATE" in msg
    return True


FIELDS = [
    dict(path="boss.dry_run", type="bool", default=DRY_RUN_DEFAULT,
         label="Dry run", section=SECTION,
         help="Log the join instead of spending a ticket."),
]

config.register_fields(FIELDS)


class Boss(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.boss_tickets = self._ticket_limit()
        self.sleeping = True
        self.joined_boss_ids = []
        self.planned_battles = []
        self._last_reset_ts = 0.0
        self._loop_task = None
        self._daily_reset_task = None
        self._reset_wait_task = None
        self._load_boss_state()

    def _ticket_limit(self):
        return config.get("boss.tickets", 3)

    def _dry_run(self):
        return bool(config.get("boss.dry_run", DRY_RUN_DEFAULT))

    def _pst_midnight_ts(self):
        fn = getattr(self.bot, "pst_midnight_timestamp", None)
        if callable(fn):
            with contextlib.suppress(Exception):
                return float(fn())
        with contextlib.suppress(Exception):
            import pytz

            tz = pytz.timezone("US/Pacific")
            now = datetime.datetime.now(tz)
            midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
            return float(midnight.timestamp())
        try:
            from zoneinfo import ZoneInfo

            now = datetime.datetime.now(ZoneInfo("US/Pacific"))
            midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
            return float(midnight.timestamp())
        except Exception:
            return float(time.time() - (time.time() % 86400))

    def _seconds_until_reset(self):
        fn = getattr(self.bot, "calc_time", None)
        if callable(fn):
            try:
                value = float(fn())
            except Exception:
                value = None
            if value is not None and value > 0:
                return value
        with contextlib.suppress(Exception):
            import pytz

            tz = pytz.timezone("US/Pacific")
            now = datetime.datetime.now(tz)
            midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
            return float(((midnight + datetime.timedelta(days=1)) - now).total_seconds())
        try:
            from zoneinfo import ZoneInfo

            now = datetime.datetime.now(ZoneInfo("US/Pacific"))
            midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
            return float(((midnight + datetime.timedelta(days=1)) - now).total_seconds())
        except Exception:
            return float(86400 - (time.time() % 86400))

    def _load_boss_state(self, only_if_present=False):
        limit = self._ticket_limit()
        try:
            with open(BOSS_STATE_FILE) as f:
                data = json.load(f)
        except (OSError, ValueError, TypeError):
            data = None
        if not isinstance(data, dict):
            if only_if_present:
                return False
            self.boss_tickets = limit
            if not self._last_reset_ts:
                self._last_reset_ts = self._pst_midnight_ts()
            return False
        if "tickets" in data:
            try:
                self.boss_tickets = max(0, min(limit, int(data.get("tickets"))))
            except (TypeError, ValueError):
                self.boss_tickets = limit
        if "last_reset_ts" in data:
            try:
                self._last_reset_ts = float(data.get("last_reset_ts") or 0)
            except (TypeError, ValueError):
                self._last_reset_ts = 0.0
        if not self._last_reset_ts:
            self._last_reset_ts = self._pst_midnight_ts()
        return True

    def _save_boss_state(self):
        limit = self._ticket_limit()
        try:
            tickets = max(0, min(limit, int(self.boss_tickets)))
        except (TypeError, ValueError):
            tickets = limit
        self.boss_tickets = tickets
        try:
            tmp_path = BOSS_STATE_FILE + ".tmp"
            with open(tmp_path, "w") as f:
                json.dump(
                    {"last_reset_ts": float(self._last_reset_ts or 0), "tickets": tickets},
                    f,
                )
            os.replace(tmp_path, BOSS_STATE_FILE)
        except (OSError, TypeError, ValueError) as e:
            log_fn = getattr(self.bot, "log", None)
            if callable(log_fn):
                with contextlib.suppress(Exception):
                    log_fn(f"Boss: could not save boss state — {e}", "#6F7C8A")

    def _call_bot_reset(self):
        fn = getattr(self.bot, "reset_boss_ticket", None)
        if callable(fn):
            with contextlib.suppress(Exception):
                fn()
        fn = getattr(self.bot, "update_stats_db", None)
        if callable(fn):
            with contextlib.suppress(Exception):
                fn("boss", self._last_reset_ts)

    def _apply_daily_reset(self):
        self.boss_tickets = self._ticket_limit()
        self.joined_boss_ids = []
        self._last_reset_ts = self._pst_midnight_ts()
        self._save_boss_state()
        self._call_bot_reset()
        self.sleeping = False

    def _schedule_daily_reset(self):
        task = getattr(self, "_daily_reset_task", None)
        if task is not None and not task.done():
            return task
        try:
            self._daily_reset_task = asyncio.create_task(self._daily_reset_loop())
        except RuntimeError:
            self._daily_reset_task = None
        return self._daily_reset_task

    async def _daily_reset_loop(self):
        while True:
            delay = self._seconds_until_reset()
            if delay <= 0:
                delay = 86400.0
            await asyncio.sleep(delay)
            self._apply_daily_reset()

    async def plan_join(self, battle_id):
        """Log a battle the dry run would join.  Spends nothing."""
        if battle_id in self.planned_battles:
            return
        self.planned_battles.append(battle_id)
        del self.planned_battles[:-PLANNED_LIMIT]
        self.bot.log(f"Dry run: would join boss battle {battle_id}", "#143B02")
        try:
            await shared_state.add_event(
                "boss",
                f"dry run - would join boss battle {battle_id}",
                "info",
                {"battle_id": battle_id},
            )
        except Exception:
            self.bot.log("Dry run: could not record the boss event", "#6F7C8A")

    def _settings(self):
        """Keep the legacy settings_dict view in sync with config."""
        settings = getattr(self.bot, "settings_dict", None)
        if not isinstance(settings, dict):
            settings = {}
            self.bot.settings_dict = settings
        boss_dict = settings.setdefault("bossBattle", {})
        boss_dict["enabled"] = config.get("boss.enabled", True)
        boss_dict["joinChancePercent"] = config.get("boss.join_chance_percent", 100)
        boss_dict["channelId"] = config.get("boss.channel_id", boss_dict.get("channelId", 0))
        return boss_dict

    def snapshot(self):
        """Return a read-only view of the live ticket state for the page."""
        joined = list(self.joined_boss_ids)
        try:
            tickets = int(self.boss_tickets)
        except (TypeError, ValueError):
            tickets = 0
        return {
            "tickets_left": max(0, tickets),
            "last_battle_id": joined[-1] if joined else None,
            "joined_count": len(joined),
            "planned": list(self.planned_battles[-PLANNED_LIMIT:]),
            "dry_run": self._dry_run(),
        }

    def should_join(self, percentage):
        random_num = self.bot.random.randint(1, 100)
        return random_num > (100 - percentage)

    async def cog_load(self):
        self._loop_task = asyncio.create_task(self.time_check())
        self._schedule_daily_reset()

    async def cog_unload(self):
        for task in (
            getattr(self, "_daily_reset_task", None),
            getattr(self, "_loop_task", None),
            getattr(self, "_reset_wait_task", None),
        ):
            if task is not None and not task.done():
                task.cancel()

    async def ensure_started(self):
        """Start the ticket loop after the dashboard enables the feature."""
        task = getattr(self, "_loop_task", None)
        if task is None or task.done():
            self._loop_task = asyncio.create_task(self.time_check())
        self._schedule_daily_reset()

    async def wait_till_reset_day(self):
        self.sleeping = True
        try:
            time_to_sleep = self._seconds_until_reset()
            log_fn = getattr(self.bot, "log", None)
            if callable(log_fn):
                log_fn(f"Sleeping boss battle till {time_to_sleep}", "#143B02")
            await asyncio.sleep(time_to_sleep)
            await self.time_check()
        finally:
            self.sleeping = False

    async def time_check(self):
        ticket_limit = self._ticket_limit()
        self._load_boss_state(only_if_present=True)
        try:
            current = int(self.boss_tickets)
        except (TypeError, ValueError):
            current = ticket_limit

        today_midnight_ts = self._pst_midnight_ts()
        last_reset_ts = float(self._last_reset_ts or 0)

        if current > ticket_limit or current < 0 or not last_reset_ts or last_reset_ts < today_midnight_ts:
            self.boss_tickets = ticket_limit
            self.joined_boss_ids = []
            self._last_reset_ts = today_midnight_ts
            self._save_boss_state()
            self._call_bot_reset()
        else:
            self.boss_tickets = current

        self.sleeping = False
        self._schedule_daily_reset()

    def consume_boss_ticket(self, revert=False):
        limit = self._ticket_limit()
        try:
            current = int(self.boss_tickets)
        except (TypeError, ValueError):
            current = limit
        if not revert:
            self.boss_tickets = max(0, current - 1)
        else:
            self.boss_tickets = min(limit, current + 1)
        fn = getattr(self.bot, "consume_boss_ticket", None)
        if callable(fn):
            fn(revert)
        self._save_boss_state()

    def return_battle_id(self, components):
        for component in components or []:
            if getattr(component, "component_name", None) != "media_gallery":
                continue
            for item in getattr(component, "items", None) or []:
                media_item = getattr(item, "media", None)
                url = getattr(media_item, "url", None) or ""
                if "reward" in url:
                    return getattr(media_item, "placeholder", None)
        return None

    def check_if_joined(self, battle_id):
        return not (battle_id and battle_id not in self.joined_boss_ids)

    @commands.Cog.listener()
    async def on_socket_raw_receive(self, msg):
        """
        https://discordpy-self.readthedocs.io/en/latest/api.html?highlight=on_socket_raw_receive#discord.on_socket_raw_receive
        For this to work enable_debug_events argument was passed as True in client.

        Right now we are getting the message object directly through on_socket_raw_receive
        we may want to consider getting message once and sharing them instead to reduce unneccesory parsing of raw input.
        """

        if not _payload_may_be_message_create(msg):
            return
        boss_dict = self._settings()
        if not boss_dict["enabled"]:
            return

        try:
            tickets_left = int(self.boss_tickets)
        except (TypeError, ValueError):
            tickets_left = self._ticket_limit()
        if tickets_left <= 0 or self.sleeping:
            if not self.sleeping:
                self.bot.log(
                    "Don't have enough boss tickets to join boss battle..", "#143B02"
                )
                self.sleeping = True
                try:
                    self._reset_wait_task = asyncio.create_task(
                        self.wait_till_reset_day()
                    )
                except RuntimeError:
                    self.sleeping = False
            return

        try:
            parsed_msg = json.loads(msg)
        except (TypeError, ValueError):
            return
        if not isinstance(parsed_msg, dict):
            return
        if parsed_msg.get("t") != "MESSAGE_CREATE":
            return
        target_channel_id = boss_dict.get("channelId")
        join_all = boss_dict.get("joinAllGuilds") or {}
        if not isinstance(join_all, dict):
            join_all = {}
        try:
            message = comp.message.get_message_obj(parsed_msg.get("d") or {})
        except Exception:
            return
        channel_id = getattr(message, "channel_id", None)
        if target_channel_id:
            if channel_id != target_channel_id:
                return
        elif not join_all.get("enabled"):
            cm_id = getattr(getattr(self.bot, "cm", None), "id", None)
            if cm_id is not None and channel_id != cm_id:
                return

        author_id = getattr(getattr(message, "author", None), "id", None)
        bot_id = getattr(self.bot, "owo_bot_id", None)
        if bot_id is not None and author_id == bot_id:
            components = getattr(message, "components", None) or []
            for component in components:
                if getattr(component, "component_name", None) == "section":
                    section_parts = getattr(component, "components", None) or []
                    first_content = ""
                    if section_parts:
                        first_content = getattr(section_parts[0], "content", "") or ""
                    if first_content and "runs away" in first_content:
                        battle_id = self.return_battle_id(components)
                        if not battle_id or self.check_if_joined(battle_id):
                            return
                        if not self.should_join(
                            boss_dict.get("joinChancePercent", 100)
                        ):
                            self.bot.log(
                                "Skipping boss battle..",
                                "#6F7C8A",
                            )
                            return

                        accessory = getattr(component, "accessory", None)
                        if (
                            accessory
                            and getattr(accessory, "component_name", None) == "button"
                            and getattr(accessory, "custom_id", None) == "guildboss_fight"
                        ):
                            boss_channel = await self.bot.fetch_channel(channel_id)

                            if boss_channel:
                                self.bot.boss_channel_id = boss_channel.id
                                cnf = join_all
                                if (
                                    cnf.get("enabled")
                                    and getattr(boss_channel.guild, "id", None)
                                    in (cnf.get("guildIdsToIgnore") or [])
                                ):
                                    return

                                if self._dry_run():
                                    await self.plan_join(battle_id)
                                    return

                                await asyncio.sleep(0.5)
                                captcha = False
                                handler = getattr(self.bot, "command_handler_status", None)
                                if isinstance(handler, dict):
                                    captcha = bool(handler.get("captcha"))
                                if shared_state.get_state_sync().captcha_detected:
                                    self.bot.log(
                                        "Boss battle skipped during captcha hold.",
                                        "#B5C1CE",
                                    )
                                elif not captcha:
                                    click_status = await accessory.click(
                                        self.bot.ws.session_id,
                                        self.bot.local_headers,
                                        getattr(boss_channel.guild, "id", None),
                                    )
                                    if click_status:
                                        self.joined_boss_ids.append(battle_id)
                                        self.bot.log(
                                            "Joined Boss battle!", "#B5C1CE"
                                        )
                                        self.consume_boss_ticket()

                if getattr(component, "component_name", None) == "text_display":
                    content = getattr(component, "content", "") or ""
                    if "Are you sure you want to use another boss ticket?" in content:
                        self.bot.log(
                            "Boss battle was already joined.", "#B5C1CE"
                        )
                        self.consume_boss_ticket(revert=True)

                    if "You don't have any boss tickets!" in content:
                        self.boss_tickets = 0
                        self.joined_boss_ids = []
                        reset_fn = getattr(self.bot, "reset_boss_ticket", None)
                        if callable(reset_fn):
                            try:
                                reset_fn(empty=True)
                            except TypeError:
                                reset_fn()
                        self._save_boss_state()


async def setup(bot):
    await bot.add_cog(Boss(bot))
