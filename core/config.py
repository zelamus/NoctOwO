"""Central configuration for NoctOwo.

The dashboard edits ``config/settings.json`` through :func:`apply_patch`.
Secrets stay in the environment or in ``config/tokens.txt``. They are never
written to the settings file. Each module reads values through :func:`get` so
changes take effect on the next cycle without a restart.

Reference design: owo-dusk ``config/settings.json`` and
``config/global_settings.json`` (https://github.com/owo-dusk/owo-dusk).
"""

from __future__ import annotations

import contextlib
import copy
import json
import math
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"
SETTINGS_PATH = CONFIG_DIR / "settings.json"
GLOBAL_PATH = CONFIG_DIR / "global_settings.json"
TOKENS_PATH = CONFIG_DIR / "tokens.txt"
LEGACY_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.json"
CONFIG_PATH = SETTINGS_PATH

MAX_LIST_ITEMS = 500

_CONTROL_CHARS = ("\r", "\n", "\t", "\0")

FIELDS: list[dict[str, Any]] = [
    dict(path="general.command_prefix", type="str", default="!",
         label="Command prefix", section="General", restart=True,
         help="Prefix for owner commands."),
    dict(path="general.startup_delay_secs", type="int", default=2,
         min=0, max=120, label="Startup delay (s)", section="General",
         restart=True,
         help="Pause before the first hunt cycle."),
    dict(path="general.log_level", type="choice", default="INFO",
         choices=[
             {"value": "DEBUG", "label": "Debug"},
             {"value": "INFO", "label": "Information"},
             {"value": "WARNING", "label": "Warning"},
             {"value": "ERROR", "label": "Error"},
         ], label="Log level",
         section="General", restart=True,
         help="How much detail goes to the console log."),
    dict(path="general.channel_id", type="int", default=0, min=0,
         label="Channel override", section="General", restart=True,
         hidden=True,
         help="0 = use the account profile channel from Accounts."),
    dict(path="general.timezone", type="str", default="",
         label="Timezone", section="General", zone=True,
         help="One clock for the daily window and the schedule. "
              "Empty uses server time."),

    dict(path="hunting.enabled", type="bool", default=True,
         label="Hunt and battle", section="Hunting",
         help="Send wh and wb each cycle."),
    dict(path="hunting.wh_wb_gaps_ms", type="int_list",
         default=[687, 793, 366, 569, 419, 580, 670, 628, 443, 470],
         label="wh/wb gaps (ms)", section="Hunting",
         help="Random gap between a hunt and a battle."),
    dict(path="hunting.cycle_gaps_ms", type="int_list",
         default=[21646, 12434, 22896, 18699, 17011, 16162, 16676, 18923,
                  19587, 20345, 21012, 17543, 18234, 19987, 22011, 15876,
                  16789, 34052, 95032],
         label="Cycle gaps (ms)", section="Hunting",
         help="Random pause between full cycles."),
    dict(path="hunting.extra_commands_enabled", type="bool", default=True,
         label="Extra commands", section="Hunting",
         help="Occasionally send ww, w, w zoo, wcl or w pray."),
    dict(path="hunting.extra_commands", type="extras",
         default=[["ww", 0.01], ["w", 0.03], ["w zoo", 0.03],
                  ["wcl", 0.01], ["w pray", 0.01]],
         label="Extra command weights", section="Hunting",
         help="One command per line: name, chance. "
              "Example: w zoo, 0.03 (a 3% chance)."),
    dict(path="hunting.autohunt_enabled", type="bool", default=True,
         label="Autohunt", section="Hunting",
         help="Run wah and solve its captcha."),
    dict(path="hunting.autohunt_buffer_secs", type="pair_int",
         default=[7200, 14400], label="Autohunt buffer (s)", section="Hunting",
         help="Random wait added to the 'I will be back' timer."),
    dict(path="hunting.autohunt_post_delay_secs", type="pair_int",
         default=[1800, 10800], label="Post-autohunt delay (s)",
         section="Hunting", help="Random wait after an autohunt run."),
    dict(path="hunting.captcha_timeout_secs", type="int", default=20,
         min=1, max=600, label="Captcha image timeout (s)", section="Hunting",
         help="How long to wait for the wah password image."),
    dict(path="hunting.captcha_retry_secs", type="int", default=60,
         min=1, max=3600, label="Captcha retry delay (s)", section="Hunting",
         help="Wait after a failed or missing captcha."),

    dict(path="captcha.letterword_enabled", type="bool", default=False,
         label="Letterword solver", section="Captcha", restart=True,
         help="Auto-solve the OwO letterword captcha with the local letter model."),
    dict(path="captcha.letterword_min_confidence", type="float", default=0.3,
         min=0.0, max=1.0, label="Minimum letter confidence", section="Captcha",
         help="Reject a letter below this model confidence."),
    dict(path="captcha.letterword_mean_confidence", type="float", default=0.5,
         min=0.0, max=1.0, label="Mean word confidence", section="Captcha",
         help="Reject a word below this mean confidence."),
    dict(path="captcha.max_retries", type="int", default=2,
         min=0, max=10, label="Maximum solver retries", section="Captcha",
         help="Number of solver attempts before manual action."),
    dict(path="captcha.model_path", type="str", default="models/best.onnx",
         label="Letter model path", section="Captcha",
         help="File path of the local letter model, for example models/best.onnx."),
    dict(path="captcha.panel_enabled", type="bool", default=True,
         label="Manual panel", section="Captcha",
         help="Show the manual solving panel on a human check."),
    dict(path="captcha.panel_expire_secs", type="int", default=600,
         min=60, max=3600, label="Panel lifetime (s)", section="Captcha",
         help="Keep a manual panel open for this time."),
    dict(path="captcha.remind_secs", type="int", default=600,
         min=60, max=3600, label="Reminder delay (s)", section="Captcha",
         help="Wait this long before reminding the owner."),
    dict(path="captcha.desktop_alerts", type="bool", default=True,
         label="Desktop alerts", section="Captcha",
         help="Send a desktop alert when manual action is needed."),
    dict(path="captcha.webhook_env", type="str", default="CAPTCHA_WEBHOOK_URL",
         label="Webhook env var", section="Captcha", hidden=True,
         help="Name of the environment variable that holds the webhook URL."),
    dict(path="captcha.hcaptcha_enabled", type="bool", default=False,
         label="hCaptcha solver", section="Captcha", restart=True,
         help="Solve the owobot.com hCaptcha with YesCaptcha. Needs YESCAPTCHA_API_KEY."),
    dict(path="captcha.hcaptcha_retries", type="int", default=3,
         min=0, max=10, label="hCaptcha attempts", section="Captcha",
         help="YesCaptcha attempts per hCaptcha. Each attempt creates a new task."),
    dict(path="captcha.hcaptcha_min_balance", type="int", default=30,
         min=0, max=1000000, label="Minimum YesCaptcha balance",
         section="Captcha",
         help="Do not start a solve below this balance in points. One solve costs 30 points."),
    dict(path="captcha.passthrough_enabled", type="bool", default=True,
         label="Manual passthrough", section="Captcha",
         help="Show the manual panel and hCaptcha widget when auto solvers fail."),
    dict(path="captcha.alerts_enabled", type="bool", default=True,
         label="Captcha alerts", section="Captcha",
         help="Send webhook alerts on detection, solve and failure."),
    dict(path="captcha.alert_ping_user_id", type="str", default="",
         label="Alert ping user ID", section="Captcha",
         help="Discord user ID to ping in captcha alerts. Empty means no ping."),
    dict(path="captcha.kill_after_secs", type="int", default=590,
         min=0, max=86400, label="Exit after unresolved seconds",
         section="Captcha",
         help="With Exit on human check on, stop the process after this many unresolved seconds. 0 means never exit."),
    dict(path="captcha.resume_delay_secs", type="float", default=5.0,
         min=0.0, max=300.0, label="Resume delay after captcha (s)", section="Captcha",
         help="Wait this long after OwO verifies the account before the bot sends again. 0 resumes at once."),

    dict(path="gems.auto_activate", type="bool", default=True,
         label="Auto-activate gems", section="Gems",
         help="Use missing hunt gems from inventory with w use."),
    dict(path="gems.numbers", type="int_list", default=[1, 3, 4],
         label="Required gem numbers", section="Gems",
         help="Gem numbers that must stay active."),
    dict(path="gems.star_gems_enabled", type="bool", default=True,
         label="Star gems", section="Gems",
         help="Use star gems while a star-gem event is active."),
    dict(path="gems.gem_gate_enabled", type="bool", default=True,
         label="Wait for WCL reset if a gem is missing", section="Gems",
         help="Sleep until reset instead of hunting without gems."),
    dict(path="gems.reset_buffer_secs", type="pair_int", default=[1800, 10800],
         label="Reset buffer (s)", section="Gems",
         help="Random wait after the WCL reset time."),

    dict(path="inventory.lootbox_item_name", type="str", default="box",
         label="Lootbox item name", section="Inventory",
         help="Item name as it appears in winv."),
    dict(path="inventory.bcrate_item_id", type="int", default=99, min=0,
         label="Basic crate item ID", section="Inventory",
         help="Item ID used to detect bcrate."),
    dict(path="inventory.auto_open_lootboxes", type="bool", default=True,
         label="Open lootboxes", section="Inventory",
         help="Send wlb all when boxes appear."),
    dict(path="inventory.crates_enabled", type="bool", default=True,
         label="Open crates", section="Inventory",
         help="Run the crate opener while a crune event is active."),
    dict(path="inventory.crate_interval_secs", type="int", default=50,
         min=5, max=3600, label="Crate interval (s)", section="Inventory",
         help="Wait between crate commands."),
    dict(path="inventory.zoo_sell_enabled", type="bool", default=True,
         label="Sell zoo animals", section="Inventory",
         help="Send w sell all on a schedule."),
    dict(path="inventory.zoo_sell_every_cycles", type="int", default=200,
         min=1, max=10000, label="Zoo sell interval (cycles)",
         section="Inventory", help="Number of cycles between zoo sells."),
    dict(path="inventory.cash_check_cycles", type="pair_int",
         default=[30, 60], label="Cash check interval (cycles)",
         section="Inventory", help="Random cycle count between w cash."),

    dict(path="checklist.enabled", type="bool", default=True,
         label="Checklist automation", section="Checklist",
         help="Read wcl, claim rewards and track the reset timer."),
    dict(path="checklist.recheck_cycles", type="pair_int",
         default=[30, 50], label="Recheck interval (cycles)",
         section="Checklist", help="Random cycle count between wcl reads."),
    dict(path="checklist.claim_rewards", type="bool", default=True,
         label="Claim rewards", section="Checklist",
         help="Click the claim button when the checklist is complete."),
    dict(path="checklist.vote_enabled", type="bool", default=True,
         label="Vote on top.gg", section="Checklist",
         help="Vote for OwO on top.gg when the checklist vote task is open."),
    dict(path="checklist.vote_browser_fallback", type="bool", default=True,
         label="Browser vote fallback", section="Checklist",
         help="Use a real browser when top.gg demands a captcha token."),
    dict(path="checklist.vote_browser_headless", type="bool", default=True,
         label="Browser vote headless", section="Checklist",
         help="Run the fallback browser without a visible window."),

    dict(path="boss.enabled", type="bool", default=True,
         label="Boss battles", section="Boss",
         help="Join guild boss battles automatically."),
    dict(path="boss.join_chance_percent", type="int", default=100,
         min=0, max=100, label="Join chance (%)", section="Boss",
         help="Chance to join each detected boss battle."),
    dict(path="boss.tickets", type="int", default=3, min=0, max=100,
         label="Tickets per day", section="Boss",
         help="Tickets live in memory only. A new cap applies at the next reset."),
    dict(path="boss.channel_id", type="int", default=1412234015578132511,
         min=0, label="Boss channel ID", section="Boss",
         help="Channel where boss announcements appear."),

    dict(path="giveaway.enabled", type="bool", default=True,
         label="Giveaways", section="Giveaway",
         help="Join giveaways in the watched channels."),
    dict(path="giveaway.channel_ids", type="int_list",
         default=[1168797827464429618, 1099453684691243098,
                  1168797748343099444],
         label="Channel IDs", section="Giveaway",
         help="Comma-separated channel IDs to watch."),
    dict(path="giveaway.click_delay_ms", type="pair_int",
         default=[20100, 240200], label="Click delay (ms)",
         section="Giveaway", help="Random human-like delay before clicking."),
    dict(path="giveaway.history_scan_limit", type="int", default=30,
         min=1, max=200, label="History scan limit", section="Giveaway",
         help="Messages fetched per channel at startup."),

    dict(path="quests.enabled", type="bool", default=True,
         label="AutoQuest", section="Quests",
         help="Read, run, reroll and claim quests."),
    dict(path="quests.help_channel_id", type="int", default=0, min=0,
         label="Help channel ID", section="Quests",
         help="0 disables owoq posting and rerolls social quests."),
    dict(path="quests.action_target", type="str",
         default="<@726352321239449660>", label="Action target",
         section="Quests", help="Mention used by action_give quests."),
    dict(path="quests.gambles_per_tick", type="int", default=2, min=1,
         max=20, label="Gambles per tick", section="Quests",
         help="ws 1 plus wcf 1 gives two gambles."),
    dict(path="quests.social_interval_secs", type="pair_int",
         default=[21600, 43200], label="Social check (s)", section="Quests",
         help="Random interval between owoq checks."),
    dict(path="quests.passive_cycles", type="pair_int", default=[20, 40],
         label="Passive check (cycles)", section="Quests",
         help="Random cycle count between passive quest checks."),
    dict(path="quests.reroll_enabled", type="bool", default=True,
         label="Reroll bad quests", section="Quests",
         help="Reroll once per slot per day."),
    dict(path="quests.claim_enabled", type="bool", default=True,
         label="Claim completed quests", section="Quests",
         help="Click quests:claim when all slots are done."),
    dict(path="events.announcement_keywords", type="int_list",
         default=[], label="Unused", section="Events",
         help="Deprecated. Do not edit.", read_only=True, hidden=True),
    dict(path="events.keywords", type="str",
         default="how long is the event?,event faq", label="Announcement keywords",
         section="Events", help="Comma-separated phrases that mark an event post."),
    dict(path="events.crune_marker", type="str", default=":118crune:",
         label="Crune marker", section="Events",
         help="Marker that turns on the crate opener."),
    dict(path="events.crate_open_enabled", type="bool", default=True,
         label="Crate mode", section="Events",
         help="Open crates while a crune event is active."),
    dict(path="events.channel_id", type="int", default=420105503419531267,
         min=0, label="Event channel ID", section="Events",
         help="Channel used for event announcements."),

    dict(path="dashboard.enabled", type="bool", default=True,
         label="Dashboard", section="Dashboard", restart=True,
         help="Serve the status page."),
    dict(path="dashboard.host", type="str", default="0.0.0.0",
         label="Bind address", section="Dashboard", restart=True,
         help="0.0.0.0 allows LAN access. A wrong value locks you out after restart."),
    dict(path="dashboard.port", type="int", default=8080, min=1, max=65535,
         label="Port", section="Dashboard", restart=True,
         help="A wrong value locks you out after restart."),
    dict(path="dashboard.admin_ips", type="str", default="",
         label="Admin IP allowlist", section="Dashboard",
         help="Comma-separated IPs. Empty disables admin routes. Read live."),
    dict(path="dashboard.refresh_secs", type="int", default=5, min=1,
         max=120, label="Status refresh (s)", section="Dashboard",
         help="Browser polling interval."),

    dict(path="pray.enabled", type="bool", default=True,
         label="Prayer bot", section="Prayer",
         help="Run the standalone wpray streak bot."),
    dict(path="pray.target_id", type="int", default=226830006683303936,
         min=0, label="Pray target ID", section="Prayer",
         help="User ID passed to wpray."),
    dict(path="pray.channel_id", type="int", default=1387387918825553950,
         min=0, label="Pray channel ID", section="Prayer",
         help="Channel where prayers are sent."),
    dict(path="pray.owner_id", type="int", default=1221080840411549708,
         min=0, label="Owner ID", section="Prayer",
         help="Account allowed to send !start and !stop."),
    dict(path="pray.gap_secs", type="pair_float", default=[300.0, 390.0],
         label="Prayer gap (s)", section="Prayer",
         help="Random delay between prayers."),
    dict(path="pray.long_nap_every_secs", type="int", default=7200,
         min=60, label="Long nap interval (s)", section="Prayer",
         help="Take a long break after this many seconds."),
    dict(path="pray.long_nap_secs", type="pair_float", default=[1500.0, 2100.0],
         label="Long nap length (s)", section="Prayer",
         help="Random length of the long break."),
    dict(path="pray.start_count", type="int", default=1, min=1,
         label="Starting count", section="Prayer",
         help="Count used when no channel history exists."),
    dict(path="pray.halt_exempt_ids", type="int_list",
         default=[519287796549156864], label="Halt-exempt IDs",
         section="Prayer", help="Pings from these IDs never halt the loop."),

    dict(path="accounts.autostart", type="bool", default=True,
         label="Start every account", section="General", restart=True,
         help="Start each enabled account when the bot starts."),

    dict(path="humanizer.schedule_enabled", type="bool", default=False,
         label="Daily window for this bot", section="Schedule",
         help="Rest this bot outside one daily window. This is not the schedule below."),
    dict(path="humanizer.schedule_start_hour", type="int", default=8,
         min=0, max=23, label="Daily window: start hour", section="Schedule",
         help="First active hour of the day, in the shared timezone. "
              "Equal start and end hours mean all day."),
    dict(path="humanizer.schedule_end_hour", type="int", default=23,
         min=0, max=23, label="Daily window: end hour",
         section="Schedule",
         help="The bot rests from this hour. An end hour below "
              "the start hour crosses midnight."),
    dict(path="humanizer.run_minutes", type="int", default=0,
         min=0, max=1440, label="Run minutes", section="Humanizer",
         help="0 disables the run/pause cycle."),
    dict(path="humanizer.pause_minutes", type="int", default=0,
         min=0, max=1440, label="Pause minutes", section="Humanizer",
         help="Pause length after each run window."),
    dict(path="humanizer.pause_jitter_percent", type="float", default=20.0,
         min=0.0, max=100.0, label="Pause jitter (%)", section="Humanizer",
         help="Random variation added to the pause length."),
    dict(path="humanizer.break_enabled", type="bool", default=False,
         label="Regular breaks", section="Humanizer",
         help="Pause after a fixed amount of active time."),
    dict(path="humanizer.break_after_minutes", type="int", default=45,
         min=1, max=1440, label="Break after (min)", section="Humanizer",
         help="Active minutes before a break."),
    dict(path="humanizer.break_minutes", type="pair_int", default=[5, 15],
         label="Break length (min)", section="Humanizer",
         help="Random break length in minutes."),
    dict(path="humanizer.typing_enabled", type="bool", default=False,
         label="Human-like typing", section="Humanizer",
         help="Type commands with a variable delay."),
    dict(path="humanizer.typing_speed", type="choice", default="medium",
         choices=[
             {"value": "fast", "label": "Fast"},
             {"value": "medium", "label": "Medium"},
             {"value": "slow", "label": "Slow"},
         ], label="Typing speed",
         section="Humanizer", help="Base delay between typed characters."),
    dict(path="humanizer.typing_probability", type="float", default=0.3,
         min=0.0, max=1.0, label="Typing chance", section="Humanizer",
         help="Chance of typing a command instead of sending it at once."),
    dict(path="humanizer.typing_mistake_rate", type="float", default=0.0,
         min=0.0, max=1.0, label="Typing mistake rate", section="Humanizer",
         help="Chance of a simulated typo per character."),

    dict(path="safety.human_verification_tripwire", type="bool", default=True,
         label="Human-verification tripwire", section="Safety",
         help="An OwO human check stops the bot.", read_only=True),
    dict(path="safety.enable_debug_events", type="bool", default=True,
         label="Raw message events", section="Safety",
         help="Required to read bot messages reliably.", read_only=True),
    dict(path="safety.listener_lock", type="bool", default=True,
         label="One reply at a time", section="Safety",
         help="Replies are read one at a time.", read_only=True),
    dict(path="safety.exit_on_captcha", type="bool", default=True,
         label="Exit on human check", section="Safety",
         help="Stop the process if a human check stays unresolved for captcha.kill_after_secs seconds. 0 there means hold until solved."),
]

SECTIONS: list[str] = []
for _f in FIELDS:
    if _f["section"] not in SECTIONS:
        SECTIONS.append(_f["section"])
    _f["path"] = _f["path"]
    _f.setdefault("read_only", False)
    _f.setdefault("hidden", False)
    _f.setdefault("restart", False)

FIELD_BY_PATH: dict[str, dict[str, Any]] = {f["path"]: f for f in FIELDS}


def _unflatten(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for path, value in pairs:
        node = out
        parts = path.split(".")
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = copy.deepcopy(value)
    return out


DEFAULTS: dict[str, Any] = _unflatten(
    [(f["path"], f["default"]) for f in FIELDS]
)

_lock = threading.RLock()
_values: dict[str, Any] = copy.deepcopy(DEFAULTS)
_mtime_ns: int = 0
_size: int = 0
_checked_at: float = 0.0


def _migration_suppressed() -> bool:
    return os.getenv("OWOSELF_SUPPRESS_CONFIG_MIGRATION", "").strip().lower() in {
        "1", "true", "yes",
    }


def _fsync_dir(directory: Path) -> None:
    try:
        fd = os.open(str(directory), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.stem}-", suffix=".tmp", dir=str(path.parent)
    )
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise
    _fsync_dir(path.parent)


def _read_file() -> dict[str, Any] | None:
    if not SETTINGS_PATH.exists():
        legacy = LEGACY_CONFIG_PATH
        if legacy.exists() and not _migration_suppressed():
            try:
                with open(legacy, encoding="utf-8") as handle:
                    data = json.load(handle)
                if isinstance(data, dict):
                    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
                    with open(SETTINGS_PATH, "w", encoding="utf-8") as handle:
                        json.dump(data, handle, indent=2, ensure_ascii=False)
                        handle.write("\n")
            except (json.JSONDecodeError, OSError) as exc:
                print(f"config: could not migrate legacy config.json: {exc}")
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return None
    except (json.JSONDecodeError, OSError) as exc:
        print(f"config: could not read {SETTINGS_PATH}: {exc}")
        return None
    if not isinstance(data, dict):
        return None
    return data


def load_tokens() -> dict[str, str]:
    """Read KEY=VALUE lines from config/tokens.txt.

    Comments and empty values are skipped. Values are never logged.
    """
    tokens: dict[str, str] = {}
    try:
        with open(TOKENS_PATH, encoding="utf-8") as handle:
            for raw_line in handle:
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                name, value = line.split("=", 1)
                name = name.strip()
                value = value.strip()
                if name and value:
                    tokens[name] = value
    except (FileNotFoundError, OSError):
        pass
    return tokens


def timezone() -> str:
    """The one timezone for the daily window and the schedule.

    Only ``general.timezone`` applies, so the visible Settings field
    always shows the effective clock. Older per-system timezone
    fields no longer exist and never apply.
    Empty means server local time for both systems.
    """
    return str(get("general.timezone") or "")


def token(name: str) -> str:
    """Return a token from tokens.txt, or from the environment."""
    return load_tokens().get(name) or os.getenv(name)


def _validated_values(data: dict[str, Any] | None) -> dict[str, Any]:
    """Merge file values over defaults, coercing each field.

    A bad file value falls back to the default for that field only.
    """
    merged = _deep_merge(copy.deepcopy(DEFAULTS), data or {})
    result = copy.deepcopy(DEFAULTS)
    missing = object()
    for field in FIELDS:
        node: Any = merged
        for part in field["path"].split("."):
            if not isinstance(node, dict) or part not in node:
                node = None
                break
            node = node[part]
        else:
            value = missing
            with contextlib.suppress(Exception):
                value = _coerce(field, copy.deepcopy(node))
            if value is missing:
                continue
            target = result
            parts = field["path"].split(".")
            for part in parts[:-1]:
                target = target[part]
            target[parts[-1]] = value
    return result


def reload() -> dict[str, Any]:
    """Read config/settings.json and merge it over the defaults."""
    global _values, _mtime_ns, _size, _checked_at
    with _lock:
        stable = False
        for _ in range(3):
            after = 0
            after_size = 0
            try:
                before = SETTINGS_PATH.stat().st_mtime_ns
            except OSError:
                before = 0
            data = _read_file()
            try:
                stat_after = SETTINGS_PATH.stat()
                after = stat_after.st_mtime_ns
                after_size = stat_after.st_size
            except OSError:
                after = 0
                after_size = 0
            if before == after:
                stable = True
                break
        if not stable:
            _checked_at = 0.0
            return copy.deepcopy(_values)
        _values = _validated_values(data)
        _mtime_ns = after
        _size = after_size
        _checked_at = time.monotonic()
        return copy.deepcopy(_values)


def maybe_reload() -> None:
    """Reload at most once per second when config/settings.json changes."""
    global _checked_at
    now = time.monotonic()
    if now - _checked_at < 1.0:
        return
    with _lock:
        try:
            stat_result = SETTINGS_PATH.stat()
        except OSError:
            if _mtime_ns or _size:
                reload()
            else:
                _checked_at = now
            return
        if (
            stat_result.st_mtime_ns != _mtime_ns
            or stat_result.st_size != _size
        ):
            reload()
        else:
            _checked_at = now


def _deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    for key, value in patch.items():
        if key not in base:
            continue
        if isinstance(base[key], dict) and isinstance(value, dict):
            _deep_merge(base[key], value)
        else:
            base[key] = value
    return base


def get(path: str, default: Any = None) -> Any:
    """Return the current value at ``path``."""
    maybe_reload()
    with _lock:
        node: Any = _values
        for part in path.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return copy.deepcopy(node)


def snapshot() -> dict[str, Any]:
    """Return a JSON-safe copy of the active configuration."""
    maybe_reload()
    with _lock:
        return copy.deepcopy(_values)


def schema() -> list[dict[str, Any]]:
    """Return field metadata for the dashboard configuration page."""
    return [copy.deepcopy(f) for f in FIELDS if not f["hidden"]]


def _whole_number(field: dict[str, Any], item: Any, message: str | None = None) -> int:
    text = message or f"{field['label']}: expected whole numbers"
    if isinstance(item, bool) or item is None:
        raise ValueError(text)
    if isinstance(item, float) and not item.is_integer():
        raise ValueError(text)
    try:
        return int(item)
    except (TypeError, ValueError):
        raise ValueError(text) from None


def _check_non_negative(field: dict[str, Any], number: Any) -> None:
    lower = field.get("min", 0)
    if number < lower:
        raise ValueError(f"{field['label']}: minimum is {lower}")


def _coerce(field: dict[str, Any], value: Any) -> Any:
    kind = field["type"]
    if isinstance(value, str) and kind not in ("str", "choice"):
        try:
            value = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{field['label']}: invalid value") from exc

    if kind == "bool":
        if isinstance(value, str):
            value = value.strip().lower() in ("1", "true", "yes", "on")
        if not isinstance(value, bool):
            raise ValueError(f"{field['label']}: expected true or false")
        return value

    if kind in ("int", "float"):
        if isinstance(value, bool):
            raise ValueError(f"{field['label']}: enter a whole number" if kind == "int" else f"{field['label']}: enter a number")
        if kind == "int" and isinstance(value, float) and not value.is_integer():
            raise ValueError(f"{field['label']}: enter a whole number")
        caster = int if kind == "int" else float
        try:
            result = caster(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{field['label']}: enter a whole number" if kind == "int" else f"{field['label']}: enter a number") from exc
        if kind == "float" and not math.isfinite(result):
            raise ValueError(f"{field['label']}: enter a number")
        if "min" in field and result < field["min"]:
            raise ValueError(f"{field['label']}: minimum is {field['min']}")
        if "max" in field and result > field["max"]:
            raise ValueError(f"{field['label']}: maximum is {field['max']}")
        return result

    if kind == "str":
        result = str(value)
        if len(result) > 500:
            raise ValueError(f"{field['label']}: too long")
        if any(ch in result for ch in _CONTROL_CHARS):
            raise ValueError(
                f"{field['label']}: control characters are not allowed"
            )
        if field.get("zone") and result:
            try:
                ZoneInfo(result)
            except Exception:
                raise ValueError(
                    f"{field['label']}: unknown timezone name"
                ) from None
        return result

    if kind == "choice":
        result = str(value)
        allowed = [
            str(choice["value"]) if isinstance(choice, dict) else str(choice)
            for choice in field["choices"]
        ]
        if result not in allowed:
            raise ValueError(f"{field['label']}: invalid choice")
        return result

    if kind == "str_list":
        if isinstance(value, str):
            value = [part.strip() for part in value.split(",") if part.strip()]
        if not isinstance(value, list):
            raise ValueError(f"{field['label']}: enter a list of values")
        if len(value) > MAX_LIST_ITEMS:
            raise ValueError(f"{field['label']}: maximum {MAX_LIST_ITEMS} items")
        result_list: list[str] = []
        for item in value:
            text = str(item).strip()
            if not text:
                continue
            if len(text) > 500 or any(ch in text for ch in _CONTROL_CHARS):
                raise ValueError(f"{field['label']}: invalid value")
            result_list.append(text)
        return result_list

    if kind == "json":
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{field['label']}: invalid value") from exc
        if not isinstance(value, (dict, list)):
            raise ValueError(f"{field['label']}: invalid value")
        if len(json.dumps(value)) > 20000:
            raise ValueError(f"{field['label']}: too large")
        return copy.deepcopy(value)

    if kind in ("int_list", "pair_int", "pair_float", "extras"):
        if not isinstance(value, list):
            raise ValueError(f"{field['label']}: enter a list of values")
        if kind == "int_list":
            if len(value) > MAX_LIST_ITEMS:
                raise ValueError(
                    f"{field['label']}: maximum {MAX_LIST_ITEMS} items"
                )
            result: list[int] = []
            for item in value:
                number = _whole_number(field, item)
                _check_non_negative(field, number)
                result.append(number)
            return result
        if kind == "pair_int":
            if len(value) != 2:
                raise ValueError(
                    f"{field['label']}: expected two whole numbers"
                )
            pair_message = f"{field['label']}: expected two whole numbers"
            pair_int = [
                _whole_number(field, value[0], pair_message),
                _whole_number(field, value[1], pair_message),
            ]
            for number in pair_int:
                _check_non_negative(field, number)
            if pair_int[0] > pair_int[1]:
                raise ValueError(
                    f"{field['label']}: the low bound must not exceed the high bound"
                )
            return pair_int
        if kind == "pair_float":
            if len(value) != 2:
                raise ValueError(f"{field['label']}: expected two numbers")
            if any(isinstance(item, bool) for item in value):
                raise ValueError(f"{field['label']}: expected two numbers")
            try:
                pair = [float(value[0]), float(value[1])]
            except (TypeError, ValueError):
                raise ValueError(
                    f"{field['label']}: expected two numbers"
                ) from None
            if not all(math.isfinite(item) for item in pair):
                raise ValueError(f"{field['label']}: expected two finite numbers")
            for number in pair:
                _check_non_negative(field, number)
            if pair[0] > pair[1]:
                raise ValueError(
                    f"{field['label']}: the low bound must not exceed the high bound"
                )
            return pair
        result = []
        for item in value:
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                raise ValueError(f"{field['label']}: each line needs a command and a chance like w zoo, 0.03")
            name = str(item[0])
            if not name.strip():
                raise ValueError(f"{field['label']}: extra command name must not be empty")
            if any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
                raise ValueError(f"{field['label']}: control characters are not allowed")
            if isinstance(item[1], bool):
                raise ValueError(f"{field['label']}: chance must be a finite number between 0 and 1")
            try:
                chance = float(item[1])
            except (TypeError, ValueError):
                raise ValueError(f"{field['label']}: chance must be a finite number between 0 and 1") from None
            if not math.isfinite(chance) or chance < 0 or chance > 1:
                raise ValueError(f"{field['label']}: chance must be a finite number between 0 and 1")
            result.append([name, chance])
        return result

    raise ValueError(f"{field['label']}: invalid value")


def _same_value(old: Any, new: Any) -> bool:
    """Return True when a stored value already equals a coerced value."""
    if isinstance(old, bool) or isinstance(new, bool):
        return old is new
    return old == new


def apply_patch(patch: dict[str, Any]) -> list[str]:
    """Validate and atomically write a {path: value} patch.

    Returns the paths whose value changed. Raises ValueError on bad input.
    Unknown, hidden and read-only paths are rejected.
    """
    return _apply_patch(patch, allow_read_only=False)


def set_internal(patch: dict[str, Any]) -> list[str]:
    """Write internal state fields. Server code only, never the API.

    The setup markers are read-only in the schema so users cannot edit
    them on the Settings page. The welcome flow still writes them
    through this path, with the same validation as apply_patch.
    """
    return _apply_patch(patch, allow_read_only=True)


def _apply_patch(patch: dict[str, Any], allow_read_only: bool) -> list[str]:
    global _values, _mtime_ns, _size, _checked_at
    if not isinstance(patch, dict):
        raise ValueError("Invalid settings data.")
    with _lock:
        checked: list[tuple[str, Any]] = []
        for path, value in patch.items():
            field = FIELD_BY_PATH.get(path)
            if field is None:
                raise ValueError("That setting does not exist.")
            if (field["hidden"] or field["read_only"]) and not allow_read_only:
                raise ValueError(f"{field['label']} is read-only")
            checked.append((path, _coerce(field, value)))

        data = _read_file()
        if data is None:
            if SETTINGS_PATH.exists() or LEGACY_CONFIG_PATH.exists():
                raise ValueError(
                    "settings file is unreadable. Fix the file, or reset all settings to defaults from the Settings page."
                )
            data = copy.deepcopy(DEFAULTS)
        changed: list[str] = []
        for path, value in checked:
            node = data
            parts = path.split(".")
            for part in parts[:-1]:
                existing = node.get(part)
                if not isinstance(existing, dict):
                    existing = {}
                    node[part] = existing
                node = existing
            if not _same_value(node.get(parts[-1]), value):
                changed.append(path)
            node[parts[-1]] = value

        if not changed and SETTINGS_PATH.exists():
            return []

        _atomic_write_json(SETTINGS_PATH, data)

        _values = _validated_values(data)
        try:
            stat_result = SETTINGS_PATH.stat()
            _mtime_ns = stat_result.st_mtime_ns
            _size = stat_result.st_size
        except OSError:
            _mtime_ns = 0
            _size = 0
        _checked_at = time.monotonic()
        return changed


def reset_defaults() -> None:
    """Write the built-in defaults to config/settings.json."""
    with _lock:
        _atomic_write_json(SETTINGS_PATH, DEFAULTS)
        reload()


def register_fields(fields: list[dict[str, Any]]) -> None:
    """Add feature-owned settings to the schema.

    A feature module declares its own ``FIELDS`` and calls this once at import
    time.  A path that already exists is ignored, so a double import is
    harmless and a core field always wins.
    """
    added = False
    with _lock:
        for field in fields:
            path = str(field.get("path") or "")
            if not path or path in FIELD_BY_PATH:
                continue
            entry = dict(field)
            entry.setdefault("read_only", False)
            entry.setdefault("hidden", False)
            entry.setdefault("restart", False)
            FIELDS.append(entry)
            FIELD_BY_PATH[path] = entry
            if entry["section"] not in SECTIONS:
                SECTIONS.append(entry["section"])
            added = True
        if not added:
            return
        DEFAULTS.clear()
        DEFAULTS.update(_unflatten([(f["path"], f["default"]) for f in FIELDS]))
    reload()


reload()
