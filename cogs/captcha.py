# This file is part of owo-dusk.
#
# Copyright (c) 2024-present EchoQuill
#
# The YesCaptcha client in this file comes from owo-dusk by EchoQuill.
# Portions of this file are based on code by EchoQuill, licensed under the
# GNU General Public License v3.0 (GPL-3.0).
#
# This file is licensed under the GNU General Public License v3.0 (GPL-3.0).
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

"""Solve the OwO hcaptcha challenge with the YesCaptcha service.

This module is an adaptation for NoctOwo.
The client uses one event loop with aiohttp sessions.
The client does not use sync requests at startup.
The client does not call os._exit.
Callers own each client instance.
Callers close each OAuth session after use.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import logging
import re

import aiohttp

logger = logging.getLogger(__name__)

POINTS_PER_SOLVE = 30
HCAPTCHA_SITEKEY = "a6a1d5ce-612d-472d-8e37-7601408fbc09"
OWOBOT_ORIGIN = "https://owobot.com"
OWOBOT_CAPTCHA_URL = "https://owobot.com/captcha"
OWO_BOT_ID = 408785106942164992

_SNOWFLAKE_RE = re.compile(r"\d{17,20}")
_LETTERWORD_RE = re.compile(r"\d+\s*(?:letters?|chars?|characters?)\b", re.IGNORECASE)


def classify_captcha(
    content: str = "",
    has_image: bool = False,
    button_labels: list[str] | None = None,
) -> str:
    """Return the captcha type for one OwO message.

    The function checks hcaptcha signs first.
    The function checks letterword signs second.
    The function returns an empty string for other messages.
    """
    text = (content or "").lower()
    labels = button_labels or []
    if "owobot.com/captcha" in text or "hcaptcha" in text:
        return "hcaptcha"
    if any("verify" in str(label).lower() for label in labels):
        return "hcaptcha"
    if has_image and ("letterword" in text or _LETTERWORD_RE.search(text)):
        return "letterword"
    return ""


def button_labels_from_components(components) -> list[str]:
    """Collect label and custom_id strings from a component tree.

    The function walks dicts and lists.
    The function walks tuples as lists.
    The function ignores non-string values.
    """
    labels: list[str] = []

    def walk(node) -> None:
        if isinstance(node, dict):
            for key in ("label", "custom_id"):
                value = node.get(key)
                if isinstance(value, str) and value:
                    labels.append(value)
            for value in node.values():
                walk(value)
        elif isinstance(node, (list, tuple)):
            for item in node:
                walk(item)

    walk(components)
    return labels


def valid_snowflake(value) -> bool:
    """Return True for a string of 17 to 20 digits."""
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        value = str(value)
    if not isinstance(value, str):
        return False
    return _SNOWFLAKE_RE.fullmatch(value) is not None


def valid_webhook_url(value) -> bool:
    """Return True for a Discord webhook URL."""
    if not isinstance(value, str):
        return False
    return value.startswith("https://discord.com/") or value.startswith(
        "https://discordapp.com/"
    )


def build_alert_payload(
    event,
    *,
    account: str = "",
    username: str = "",
    user_id: str = "",
    kind: str = "",
    ping_user_id: str = "",
    jump_url: str = "",
) -> dict | None:
    """Build one Discord webhook payload for one captcha event.

    The function returns None for an unknown event.
    The function omits the content key for an invalid ping user.
    """
    events = {
        "on_captcha": ("OwO captcha detected", 0xCF5319),
        "on_captcha_solve": ("OwO captcha solved", 0x2ECC71),
        "on_captcha_solve_fail": ("OwO captcha solve failed", 0xE74C3C),
        "on_captcha_no_credits": ("OwO captcha: no credits", 0xF1C40F),
        "on_captcha_ban": ("OwO captcha: account ban risk", 0xE74C3C),
        "on_captcha_reminder": ("OwO captcha reminder", 0xF1C40F),
    }
    if event not in events:
        return None
    base_title, color = events[event]
    title = f"{base_title} - {username}" if username else base_title

    lines: list[str] = []
    if event == "on_captcha":
        url = OWOBOT_CAPTCHA_URL
        if (
            isinstance(jump_url, str)
            and jump_url.startswith("https://")
            and not any(char.isspace() for char in jump_url)
        ):
            url = jump_url
        lines.append(f"Solve the captcha here: [OwO Captcha]({url}).")
    elif event == "on_captcha_solve":
        lines.append("The captcha solve succeeded.")
    elif event == "on_captcha_solve_fail":
        lines.append("The captcha solve failed.")
    elif event == "on_captcha_no_credits":
        lines.append("The YesCaptcha balance is too low. Add credits to continue.")
    elif event == "on_captcha_ban":
        lines.append("The account hit a captcha ban risk. Act now.")
    elif event == "on_captcha_reminder":
        lines.append("A captcha is still open. Solve it soon.")
    if kind:
        lines.append(f"Captcha kind: {kind}.")
    if account:
        lines.append(f"Account: {account}.")
    if user_id:
        lines.append(f"User ID: {user_id}.")

    payload: dict = {
        "embeds": [
            {
                "title": title,
                "description": " ".join(lines),
                "color": color,
            }
        ]
    }
    if valid_snowflake(ping_user_id):
        payload["content"] = f"<@{ping_user_id}>"
    return payload


async def send_alert(session, webhook_url, payload) -> bool:
    """Post one alert payload to one webhook URL.

    The function returns True for a status below 400.
    The function logs the status or the error type only.
    """
    try:
        async with session.post(
            webhook_url, json=payload, timeout=10
        ) as response:
            status = int(response.status)
            if status < 400:
                return True
            logger.warning("Captcha alert failed with status %s", status)
            return False
    except Exception as exc:
        logger.warning(
            "Captcha alert failed with error type %s", type(exc).__name__
        )
        return False


class YesCaptchaClient:
    """Client for the YesCaptcha hcaptcha service.

    One instance holds one API key.
    One instance holds one balance value.
    One instance holds cookies per user id.
    """

    def __init__(self, api_key: str):
        self.api_key = api_key.strip() if isinstance(api_key, str) else ""
        self.api = self.api_key
        self.balance: int | None = None
        self.last_user_agent = ""
        self._cookie_cache: dict = {}
        self.cookie_cache = self._cookie_cache
        self._auth_url = r"https://discord.com/api/v9/oauth2/authorize?client_id=408785106942164992&response_type=code&redirect_uri=https://owobot.com/api/auth/discord/redirect&scope=identify guilds"
        self.auth_url = self._auth_url
        self._payload = {
            "authorize": True,
            "integration_type": 0,
            "permissions": "0",
            "location_context": {
                "guild_id": "10000",
                "channel_id": "10000",
                "channel_type": 10000,
            },
        }

    async def get_balance(self, session) -> int | None:
        """Return the YesCaptcha balance from one session.

        The function stores a successful balance on the client.
        The function returns the stored balance after a failure.
        """
        try:
            async with session.post(
                "https://api.yescaptcha.com/getBalance",
                json={"clientKey": self.api_key},
                timeout=10,
            ) as response:
                if response.status != 200:
                    logger.warning(
                        "YesCaptcha balance request failed with status %s",
                        response.status,
                    )
                    return self.balance
                data = await response.json()
                if not isinstance(data, dict) or data.get("errorId") != 0:
                    logger.warning(
                        "YesCaptcha balance request returned an API error."
                    )
                    return self.balance
                self.balance = int(data["balance"])
                return self.balance
        except Exception as exc:
            logger.warning(
                "YesCaptcha balance request failed with error type %s",
                type(exc).__name__,
            )
            return self.balance

    async def _solve_task(
        self,
        session,
        retries: int,
        sitekey: str = HCAPTCHA_SITEKEY,
        website_url: str = OWOBOT_ORIGIN,
        task_type: str = "HCaptchaTaskProxyless",
        want_agent: bool = False,
    ) -> str | tuple[str, str] | None:
        """Solve one captcha task with new tasks per attempt.

        The function polls the result every 2 seconds.
        The function polls at most 60 times per attempt.
        The function waits 1 second between attempts.
        """
        create_url = "https://api.yescaptcha.com/createTask"
        result_url = "https://api.yescaptcha.com/getTaskResult"
        payload = {
            "clientKey": self.api_key,
            "task": {
                "type": task_type,
                "websiteKey": sitekey,
                "websiteURL": website_url,
            },
            "softID": 94493,
        }
        attempts = retries if isinstance(retries, int) and retries > 0 else 0
        for attempt in range(attempts):
            try:
                async with session.post(create_url, json=payload) as resp:
                    if resp.status != 200:
                        raise RuntimeError(
                            f"create task status {resp.status}"
                        )
                    data = await resp.json()
                if not isinstance(data, dict) or data.get("errorId") != 0:
                    raise RuntimeError("create task API error")
                task_id = data.get("taskId")
                if not task_id:
                    raise RuntimeError("create task returned no task id")
                for _poll in range(60):
                    await asyncio.sleep(2)
                    async with session.post(
                        result_url,
                        json={"clientKey": self.api_key, "taskId": task_id},
                    ) as result_resp:
                        if result_resp.status != 200:
                            raise RuntimeError(
                                f"result check status {result_resp.status}"
                            )
                        res = await result_resp.json()
                    if not isinstance(res, dict) or res.get("errorId") != 0:
                        raise RuntimeError("poll API error")
                    if res.get("status") == "ready":
                        solution = res.get("solution") or {}
                        token = None
                        agent = ""
                        if isinstance(solution, dict):
                            token = solution.get("gRecaptchaResponse") or solution.get("token")
                            agent = str(solution.get("userAgent") or "")
                        if token:
                            if want_agent:
                                return str(token), agent
                            return str(token)
                        raise RuntimeError("ready result had no token")
                raise RuntimeError("task timed out")
            except Exception as exc:
                logger.warning(
                    "YesCaptcha solve attempt %s failed with error type %s",
                    attempt + 1,
                    type(exc).__name__,
                )
                if attempt + 1 < attempts:
                    await asyncio.sleep(1)
        return None

    async def _oauth_session(
        self, headers, user_id
    ) -> tuple[aiohttp.ClientSession | None, bool]:
        """Return one OAuth session and one status flag.

        The caller owns the session.
        The caller closes the session.
        """
        session: aiohttp.ClientSession | None = None
        try:
            cookie = self._cookie_cache.get(user_id)
            session = (
                aiohttp.ClientSession(cookies=cookie) if cookie else aiohttp.ClientSession()
            )
            if cookie:
                try:
                    async with session.get(
                        f"{OWOBOT_ORIGIN}/api/auth"
                    ) as auth_resp:
                        if auth_resp.status == 200 and await auth_resp.json():
                            logger.info("Using cached OAuth session.")
                            return session, True
                    self._cookie_cache.pop(user_id, None)
                except Exception as exc:
                    logger.warning(
                        "Cached OAuth check failed with error type %s",
                        type(exc).__name__,
                    )
                    self._cookie_cache.pop(user_id, None)
            with contextlib.suppress(Exception):
                session.cookie_jar.clear()
            request_headers = dict(headers) if isinstance(headers, dict) else {}
            request_headers["Referer"] = self._auth_url
            async with session.post(
                self._auth_url,
                json=self._payload,
                headers=request_headers,
                allow_redirects=True,
            ) as oauth_resp:
                if oauth_resp.status != 200:
                    logger.warning(
                        "OAuth request failed with status %s", oauth_resp.status
                    )
                    return session, False
                oauth_text = await oauth_resp.text()
            try:
                oauth_data = json.loads(oauth_text)
                redirect_url = None
                if isinstance(oauth_data, dict):
                    redirect_url = oauth_data.get("location")
            except Exception as exc:
                logger.warning(
                    "OAuth response parse failed with error type %s",
                    type(exc).__name__,
                )
                return session, False
            if redirect_url:
                async with session.get(redirect_url) as redirect_resp:
                    if redirect_resp.status != 200:
                        logger.warning(
                            "OAuth redirect failed with status %s",
                            redirect_resp.status,
                        )
                        return session, False
            async with session.get(OWOBOT_CAPTCHA_URL) as captcha_resp:
                if captcha_resp.status != 200:
                    logger.warning(
                        "Captcha page failed with status %s", captcha_resp.status
                    )
                    return session, False
            async with session.get(f"{OWOBOT_ORIGIN}/api/auth") as auth_resp:
                if auth_resp.status != 200:
                    logger.warning(
                        "Auth check failed with status %s", auth_resp.status
                    )
                    return session, False
                auth_data = await auth_resp.json()
            if not auth_data:
                logger.warning("Auth check returned no data.")
                return session, False
            try:
                self._cookie_cache[user_id] = session.cookie_jar.filter_cookies(
                    OWOBOT_ORIGIN
                )
            except Exception as exc:
                logger.warning(
                    "Cookie save failed with error type %s", type(exc).__name__
                )
            return session, True
        except Exception as exc:
            logger.warning(
                "OAuth session failed with error type %s", type(exc).__name__
            )
            return session, False

    async def _post_verify(self, session, token) -> bool:
        """Post one captcha token to the OwO verify endpoint."""
        headers = {
            "Referer": OWOBOT_CAPTCHA_URL,
            "Origin": OWOBOT_ORIGIN,
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json",
        }
        async with session.post(
            f"{OWOBOT_ORIGIN}/api/captcha/verify",
            json={"token": token},
            headers=headers,
        ) as verify_resp:
            if verify_resp.status == 200:
                return True
            logger.warning(
                "Captcha verify failed with status %s", verify_resp.status
            )
            return False

    @staticmethod
    async def _close_session(session) -> None:
        """Close one session. The function ignores close errors."""
        if session is None:
            return
        try:
            result = session.close()
            if inspect.isawaitable(result):
                await result
        except Exception as exc:
            logger.warning(
                "Session close failed with error type %s", type(exc).__name__
            )

    async def solve_owobot_captcha(
        self,
        headers,
        user_id,
        retries: int = 3,
        min_balance: int = POINTS_PER_SOLVE,
    ) -> bool:
        """Solve one OwO hcaptcha challenge. The function returns a flag."""
        session = None
        try:
            if self.balance is not None and self.balance < min_balance:
                logger.warning("YesCaptcha balance is too low.")
                return False
            session, ok = await self._oauth_session(headers, user_id)
            if not ok or session is None:
                return False
            solution = await self._solve_task(session, retries)
            if not solution:
                logger.warning("YesCaptcha returned no solution.")
                return False
            if not await self._post_verify(session, solution):
                return False
            if self.balance is not None:
                self.balance -= POINTS_PER_SOLVE
            await self.get_balance(session)
            return True
        except Exception as exc:
            logger.warning(
                "Captcha solve failed with error type %s", type(exc).__name__
            )
            return False
        finally:
            await self._close_session(session)

    async def solve_captcha_token(
        self,
        provider: str,
        website_key: str,
        website_url: str,
        retries: int = 3,
        min_balance: int = POINTS_PER_SOLVE,
    ) -> str | None:
        """Solve one generic captcha. The function returns the token or None."""
        provider_name = provider.strip().lower() if isinstance(provider, str) else ""
        if provider_name == "hcaptcha":
            task_type = "HCaptchaTaskProxyless"
        elif provider_name in ("cloudflare", "turnstile"):
            task_type = "TurnstileTaskProxylessM1"
        else:
            logger.warning("YesCaptcha solve failed. The provider is not known.")
            return None
        session = None
        try:
            self.last_user_agent = ""
            session = aiohttp.ClientSession()
            if self.balance is None:
                await self.get_balance(session)
            if self.balance is not None and self.balance < min_balance:
                logger.warning("YesCaptcha balance is too low.")
                return None
            solved = await self._solve_task(
                session,
                retries,
                sitekey=website_key,
                website_url=website_url,
                task_type=task_type,
                want_agent=True,
            )
            if isinstance(solved, tuple):
                token, agent = solved
                self.last_user_agent = agent
            else:
                token = solved
            if not token:
                logger.warning("YesCaptcha returned no token.")
                return None
            if self.balance is not None:
                self.balance -= POINTS_PER_SOLVE
            return str(token)
        except Exception as exc:
            logger.warning(
                "YesCaptcha captcha solve failed with error type %s",
                type(exc).__name__,
            )
            return None
        finally:
            await self._close_session(session)

    async def verify_token(self, headers, user_id, token) -> bool:
        """Verify one manual captcha token. The function returns a flag."""
        session = None
        try:
            if not token:
                return False
            session, ok = await self._oauth_session(headers, user_id)
            if not ok or session is None:
                return False
            if not await self._post_verify(session, token):
                return False
            if self.api:
                await self.get_balance(session)
            return True
        except Exception as exc:
            logger.warning(
                "Captcha verify failed with error type %s", type(exc).__name__
            )
            return False
        finally:
            await self._close_session(session)
