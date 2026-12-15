# AGENTS.md

## Project

`NoctOwo` (formerly `owoselfbot`) is a Python 3.11+ Discord **selfbot** that automates the **OwO** Discord game. It hunts, battles, opens lootboxes, completes quests, joins boss battles and giveaways, and prays.

> A selfbot breaks the Discord Terms of Service. An account can get banned. Treat this repository as personal automation, not a production service.

- Runtime: Python 3.11+ with `asyncio` and `discord.py-self`. The Docker image runs Debian's 3.11. The suite also runs on 3.12.
- Entry points: `bootstrap.py` (default), `main.py`, `praybot.py`, `setup.py`.
- License: GPL-3.0. Parts come from [EchoQuill/owo-dusk](https://github.com/EchoQuill) and [realphandat/phandat-selfbot](https://github.com/realphandat/phandat-selfbot). Keep the headers in `cogs/huntBotSolver.py`, `cogs/bossbattle.py`, and `components_v2/`.
- Remote: `zelamus/NoctOwO` (public). Branch `main` is the default.

## Hard rules

- Never print, commit, or log a token, key, password, or `.env` value.
- Never commit `deploy.py`. It holds hardcoded credentials and is gitignored.
- Never remove the human-verification hold in `main.py`. A captcha sets `CAPTCHA_HOLD`, blocks every send path, and resumes only on OwO proof (thumbs-up or the verified DM) or an admin force. With `safety.exit_on_captcha` on, `captcha.kill_after_secs` stops the process if the hold stays unresolved.
- Never disable `enable_debug_events=True`. `_raw_message_cache` depends on it.
- Do not read `message_queue.get()` directly to wait for an OwO reply. Use the `wait_for_owo*` helpers.
- Do not run two `wait_for_owo*` waiters at the same time. The global `owo_listener_lock` serializes them.

## Architecture

```
bootstrap.py        Same-process launcher: site first, bot second (default entry point)
setup.py            Terminal wizard for the same values
get.sh / get.ps1    One-line install: clone, then install.sh / install.ps1
install.sh / .ps1   Create .venv, install requirements, start bootstrap.py
start.sh / .ps1     Run an entry point from .venv
main.py             Bot class, wh/wb loop, helpers, entry point
praybot.py          Standalone wpray streak bot (own client)
core/
  account.py        Account profiles in accounts.json
  config.py         Settings schema, loader, validator (config/settings.json)
  setup_checks.py   Pure setup value validation
  shared_state.py   Thread-safe state, typed event log, cash history
cogs/
  analytics.py      SQLite history store (latency, cash, captcha)
  captcha.py        hCaptcha YesCaptcha solver, balance, webhook alerts (owo-dusk port)
  humanizer.py      Human pacing and schedule helpers
  huntBotSolver.py  HuntBot captcha solver (template matching)
  multiaccount.py   Combined multi-account status rows
  owo_captcha_solver.py  ONNX letter captcha solver
  schedule.py       Weekly run timetable per account
  setup_verify.py   One Discord login that checks the token and lists channels
  updater.py        Safe git fast-forward updater
  watchdog.py       Stall detector that restarts the bot
  bossbattle.py     Boss battle auto-joiner
  giveaway.py       Giveaway auto-joiner
  autoquest.py      Quest reader, runner, reroller, claimer
  topggvote.py      top.gg vote for the checklist vote task
  dashboard.py      aiohttp dashboard on 0.0.0.0:8080
components_v2/      Handler for Discord components v2 messages
tests/              pytest suite
imgs/corpus/        Captcha letter templates (folders 0-4, a-z)
```

### Run modes

| Command | What starts | Notes |
|---|---|---|
| `python bootstrap.py` | Site, then `main.py` in one process | The default entry point. |
| `python main.py` | Site + `Bot` + cogs + `run_loop` | The normal grind bot. Serves `/welcome` when a value is missing. |
| `python praybot.py` | `PrayerBot` | Separate client and gateway. `!start` / `!stop` work only in a DM from `OWNER_ID`. |
`praybot.py` reads `PRAY_TOKEN` first and falls back to `TOKEN` with a warning. Discord usually keeps one gateway session per token, so give `praybot.py` its own token.

### Install and first run

1. `get.sh` or `get.ps1` clones into `$OWOSELF_DIR` (default `~/NoctOwO`), updates an existing clone with `git pull --ff-only`, then runs `install.sh` or `install.ps1`.
2. The installer finds Python 3.11 or newer. It prints the install command for the system. It never installs Python.
3. The installer creates `.venv` and installs `requirements.txt`. It keeps an existing `.venv`. It copies `.env.example` to `.env` only when `.env` is absent.
4. The installer runs `bootstrap.py`. The site starts in one process with the bot. A missing token or channel keeps `/welcome` visible. `--no-setup` installs only. `--terminal-setup` runs `setup.py`.
5. `bootstrap.py` starts the site on the dashboard port, opens a browser unless headless, and prints the URL.

`main.amain` builds one `DashboardServer(require_setup=True)`, binds the port once, and serves every page. The site redirects `/`, `/config`, and every page with `needs_bot` to `/welcome` while `configured` is false. When a token and a channel are stored, `main.start_bot` logs the client in and creates the `connect` task in the same event loop. The port never closes, and there is no `os.execv`.

`bootstrap.needs_wizard(missing)` only reports the state:

- A missing required value opens the page. `--force-setup` sets `OWOSELF_FORCE_SETUP=1` and does the same.
- A complete setup starts the bot at once, with no marker check.
- `--headless`, `--no-browser`, and `OWOSELF_HEADLESS=1` suppress the browser launch. The page still serves.
- `--check` prints the state, writes nothing, and exits 1 while a required key is unset.

`config/settings.json` holds `bootstrap.verified`. The setup page sets it after the bot starts. Nothing clears it, and it gates nothing. The marker records the last successful setup. Do not hardcode the marker.

The setup page saves a value through `cogs.secrets.set_value`. Account keys (`TOKEN`, `CHANNEL_ID`, `PRAY_TOKEN`) write the primary profile in `accounts.json`. Global keys stay in `.env`. It writes the value and returns `None`, never the value. It holds the token in memory until the Discord check passes. `bootstrap.py` seeds the primary profile from legacy `.env` account values once at startup. `--check` writes nothing and never seeds. Docker runs `python3 -u bootstrap.py --headless`, so a complete setup starts the bot with no page.

### Startup and main loop

1. `main.py` runs `load_dotenv()` and `logging.basicConfig` at import time. It reads `TOKEN` and `CHANNEL_ID`. A missing or non-numeric `CHANNEL_ID` becomes `0`, and `_refresh_settings()` reads the value again before the site starts.
2. `Bot(enable_debug_events=True)` starts with `command_prefix="!"`. It stores `local_headers` for direct REST calls. `Bot(site=...)` keeps the pre-login site and skips the `Dashboard` cog.
3. `on_ready` creates an `aiohttp.ClientSession`, resolves the channel, adds `Boss`, `Giveaway`, `AutoQuest`, and `Dashboard`, then starts `run_loop` as a task. If the channel is missing, `on_ready` logs an error and returns.
4. `run_loop` startup: wait 2 s, read inventory, cash, and the checklist, seed the lootbox and crate counters from OCR, probe `wh` up to 5 times for active gems, activate missing gems with one `w use <ids>`, open boxes, then start three tasks: `run_autohunt`, `_run_event_check_loop`, `_run_crate_opener`.
5. Each cycle: pause gate, open lootboxes, WCL recheck (reset elapsed or every 30-50 cycles), gem gate, `wh`/`wb`, inventory repair, hunt completion, `maybe_extra`, `AutoQuest.tick`, state push, cash check (every 30-60 cycles), zoo sell (every 200 cycles), sleep `jitter(pick(CYCLE_GAPS_MS))`.
6. The gem gate sleeps until the next WCL reset (plus 0.5-3 h, 4 h fallback) when a required gem is missing. It then repeats startup checks and continues.

### The message-queue pattern (CRITICAL)

Every command that needs a reply registers the listener **before** it sends:

```python
listener = asyncio.ensure_future(wait_for_owo(channel, "gained"))
await send(channel, "wh")
response = await listener
```

- `on_message` puts every message on `message_queue` before any filter runs.
- `wait_for_owo`, `wait_for_owo_embed`, and `wait_for_wcl_response` drain the queue for a match. They buffer other messages in `pending` and push them back before they return.
- `clear_queue(queue)` often runs before a new waiter. The queue is never guaranteed empty.
- `send()` retries 5 times with exponential backoff and raises after the last try.
- `AutoQuest` bypasses the queue and uses `bot.wait_for("message", ...)`. It also bypasses `owo_listener_lock`.

### components_v2

`discord.py-self` cannot parse Discord's components v2 messages. The bot works around this:

- `Bot.on_socket_raw_receive` decompresses the gateway payload and stores `MESSAGE_CREATE` and `MESSAGE_UPDATE` in `_raw_message_cache`. The cache is a class attribute, keyed by message-id string, capped at 200, and evicts the oldest entry first. An edit replaces the entry under the same id.
- New-format messages carry flag `32768` (`MESSAGE_FLAG_IS_COMPONENTS_V2`). A `MediaGallery` (type 12) URL with `checklist-rows` or `quest-rows` is also a signal.
- `components_v2/components.py::walker()` flattens the tree into `section`, `text_display`, `media_gallery`, `accessory`, `button`, and related objects.
- `accessory.click()` posts to `/api/v9/interactions` with `bot.local_headers` and expects HTTP 204.
- `AutoQuest._interact()` posts to the same endpoint for the reroll flow and the claim button. It polls `_raw_message_cache` for the edited message to find newly enabled buttons.
- Legacy embeds still work as a fallback for `wcl` and `wq`.

`!details <message_id>` in the automation channel prints content, embeds, and the component tree to the console. Use it to inspect a live message format.

### OCR

OwO renders checklist and quest progress as images.

- `main.py::ocr_image_url` and `parse_wcl_ocr_items` read the WCL image.
- `cogs/autoquest.py::_ocr_image_url` reads the quest image. `_parse_quests_from_rows` turns offline rows into quests.
- `cogs/quest_ocr.py` is the offline glyph-template engine. It uses Pillow and numpy only. Templates live in `imgs/quest_corpus/`.
- No OCR settings remain. The local solver needs no key and no network.
- Quest reward pills attach to `Quest.rewards` as amount and icon hue pairs.
- OCR is best-effort. Failures log a warning and keep the previous quest list. Legacy embeds still parse through the embed fallback.

## Cogs

### Boss (`cogs/bossbattle.py`)

- Listens on the raw socket only. Triggers on `MESSAGE_CREATE` from OwO, section text `runs away`, and button `guildboss_fight`.
- Keeps 3 tickets and resets them at PST midnight. Dedupes by the battle id from the media gallery.
- `joinChancePercent` is 100 in `settings_dict`.
- Tickets persist in `boss_state.json`. A new Pacific day resets them to 3.

### Giveaway (`cogs/giveaway.py`)

- Watches the hardcoded `GIVEAWAY_CHANNEL_IDS` for embeds named `A New Giveaway Appeared!`.
- Waits a random 20-240 s, fetches the message again, then clicks the first enabled button.
- Backfills 30 messages per channel at startup. Persists joined ids in `giveaway_db.json`.

### AutoQuest (`cogs/autoquest.py`)

- `tick(channel)` runs each cycle. A background `_social_check_loop` runs every 6-12 h.
- `Quest.kind` uses substring matching:
  - Active: `gamble` (`ws 1` + `wcf 1`), `owo`, `action_give` (`w hug <ACTION_TARGET>`).
  - Social: `curse`, `cookie`, `prayer`, `action_received`. One `owoq` covers all of them.
  - Passive: `xp`, `hunt_passive`, `battle_passive`, `defeat_bosses`. Rechecked every 20-40 cycles.
  - Unknown: logged to `unknownquests.txt` and rerolled.
- Rerolls use `quests:rr` -> `quests:select` -> `quests:confirm`, once per slot per day. State lives in `reroll_state.json`.
- `HELP_CHANNEL_ID = 0` means social quests are rerolled instead of posted. Do not set it to 0 and expect `owoq` posts.
- Claims with the `quests:claim` button. Waits for the reset time from `<t:UNIX:R>`.

### top.gg vote (`cogs/topggvote.py`)

- `main.check_checklist` calls `schedule_topgg_vote(bot)` when the OCR vote item is open. The legacy embed path checks for an open vote line. One background task runs at a time. The hunt loop never waits for the vote. The claim button clicks at the next checklist.
- `vote(token)` signs in to top.gg with the account Discord token. It reads csrf, posts the Auth.js discord sign in, posts the Discord authorize request, and follows the callback. It validates the authorize and callback URLs against an allowlist before it sends the token. It reuses the session cookie in memory per token.
- The vote uses GraphQL. `entity.voteStatus` gates the call. Status `ON_COOLDOWN` skips the mutation. The mutation sends base64 `encodedData` with a trace identifier. The trace identifier copies the vote page formula. A POST retries only on a Cloudflare challenge page. A failed mutation rechecks the status instead of sending twice.
- `REQUIRE_CAPTCHA` starts the browser fallback when `checklist.vote_browser_fallback` is on. Playwright Chromium opens the vote page with the session cookie. It clicks Vote and clicks the Turnstile checkbox when the widget shows. A status recheck proves the vote. Chromium installs only on opt-in: `OWOSELF_VOTE_BROWSER=1` for install scripts and `INSTALL_VOTE_BROWSER=1` at Docker build time. Termux has no curl_cffi wheel. The installer strips curl_cffi and playwright there. Voting returns an error result and stays off. The rest of the bot runs normally.
- Settings: `checklist.vote_enabled`, `checklist.vote_browser_fallback`, `checklist.vote_browser_headless`. Results write `topgg_vote_status`, `topgg_vote_at`, and `topgg_next_vote_at` to shared state. The page at `/p/topggvote` shows the last result and runs one manual attempt.

### Dashboard (`cogs/dashboard.py`)

- aiohttp app on `0.0.0.0:8080`, same event loop as the bot. `access_log=None`.
- `GET /` serves the inline HTML page. `GET /api/status` returns `shared_state.get_snapshot()` as JSON with a SHA-1 `ETag`. The page polls every 5 s.
- Read routes have no authentication.
- Admin routes: `/api/admin/state`, `/unlock`, `/lock`, `/restart`, `/process-restart`, `/stop`, `/pause`, `/action`, `/command`.
- Admin needs two gates: the client IP must be in `DASHBOARD_ADMIN_IPS` (comma-separated, empty disables admin), and the client must complete the hidden 5-click sequence. Unlock lasts 3600 s in one global flag, not per IP. A dashboard login with `DASHBOARD_PASSWORD` also opens every route, the admin ones included. The password is the admin credential.
- `restart` sends `w restart`. `process-restart` stops the account children, closes the client, and replaces the process (`os.execv`) so a new `.env` value takes effect. In Docker it exits 1 and the restart policy starts the container again. `stop` stops the children, closes the client, then calls `os._exit(0)`. `pause` toggles `main.RUN_PAUSED`. `command` sends up to 200 characters.
- The page is LAN-readable. Do not add secrets to the snapshot.

## `core/shared_state.py`

- One global `BotStatus` dataclass behind an `asyncio.Lock`.
- `update(**kwargs)` sets known fields only. Unknown keys are dropped by a `hasattr` check.
- `add_event(kind, text, priority, meta)` appends a typed event. The log is capped at 100 entries and also mirrors into `activity_log`.
- `cash_history_append(balance)` keeps a rolling buffer of 288 entries.
- `get_snapshot()` returns a JSON-safe dict through `_walk()`: dataclasses to dicts, sets to sorted lists, deques to lists, bytes to strings, datetimes to isoformat.
- `get_state_sync()` is for the same event loop only.
- `EventKind`: `cash`, `zoo`, `autohunt`, `gem`, `flootbox`, `quest`, `boss`, `system`.
- `EventPriority`: `info`, `ok`, `warn`, `error`.
- Snapshot keys: `account_name`, `discord_name`, `discord_id`, `avatar_url`, `required_gems` (added by the dashboard status route, not a `BotStatus` field), `cycle`, `started_at`, `cash_balance`, `last_cash_check`, `last_zoo_sell_cycle`, `last_zoo_sell_cowoncy`, `zoo_sold_total`, `active_gems`, `star_gem_active`, `star_gems_mode`, `channel_event_active`, `channel_event_ends_at`, `crate_open_mode`, `crate_open_stage`, `lootboxes`, `crates`, `inventory_summary`, `wcl_reset_secs`, `topgg_vote_status`, `topgg_vote_at`, `topgg_next_vote_at`, `lootboxes_wcl`, `crates_wcl`, `quests`, `quests_count`, `autohunt_running`, `autohunt_remaining`, `boss_tickets`, `activity_log`, `events`, `cash_history`.
- Renaming a snapshot key breaks the dashboard silently. Keep keys backward-compatible.

## Globals in `main.py`

- `message_queue`: shared asyncio queue of all messages.
- `inventory_cache`: item name -> `{"id": int, "quantity": int}`. `check_inventory()` refreshes it. Gems and lootboxes mutate it. `parse_inventory_stats` converts superscript digits.
- `active_gems`: gem numbers that are active in game.
- `star_gems_mode` and `star_gem_active`: event-mode flags. `star_gems_mode` turns on when a message matches `| [X/10]` and turns off at the WCL reset.
- `RUN_PAUSED`: dashboard pause flag. The loop polls it each second between cycles.
- `crate_open_mode` and `crate_open_stage`: crate opener state. A `:118crune:` marker turns it on.
- `owo_listener_lock`: serializes all queue waiters.

## Web control centre

The dashboard is the normal interface. Every feature ships a page under `webui/`.

- `webui/__init__.py` holds the page registry. `webui.install(app, dashboard)` imports every module in the package that exposes `register(app, dashboard)`.
- `webui/shell.py` builds the HTML document and exposes `window.toast` and `window.api`.
- `webui/auth.py` owns the login gate. `DASHBOARD_PASSWORD` turns it on. `dashboard.auth_local_bypass` skips the login for a local client. A client is local when it is loopback, or when its address equals the server socket address.
- `dashboard.local_full_access` (default on) lets a local client change settings without the admin combo.
- Pages: `welcome`, `analytics`, `captcha`, `watchdog`, `autoenhance`, `autohunt`, `autoquest`, `boss`, `giveaway`, `humanizer`, `commands`, `economy`, `level`, `gambling`, `secrets`, `logs`, `maintenance`, `accounts`, `topggvote`. The `captcha` page (top bar) shows captcha history per account, hourly counts, the YesCaptcha balance, the pending solve panel (letterword image and hCaptcha widget passthrough), and the solver/alert switches.
- `/welcome` is the first-run setup page inside the normal site. The site sends `/`, `/config`, and every page with `needs_bot` there while `configured` is false. `dashboard.welcome_done` records the finish. `dashboard.setup_account` holds the account name. The page signs in once, lists sendable channels, holds the token in memory, and writes the primary profile in `accounts.json` only after the check passes. Setup actions answer a local client only: loopback, or a remote address equal to the server socket address.
- `/p/accounts` adds more accounts. `accounts.autostart` starts each enabled profile as a child with a 3 s stagger. The first account stays in the main process.

A feature owns three files: `cogs/<feature>.py`, `webui/<feature>.py`, and `tests/test_<feature>.py`. It registers its settings with `core.config.register_fields` at import. Set `needs_bot=False` on a page that must render while no account is configured. Read `docs/WEBUI_ARCH.md` before you add a feature.

`main.py` loads feature cogs from `EXTRA_COG_MODULES` and calls `await cog.tick(channel)` once per cycle. A missing module is skipped.

## Config

`core/config.py` validates every registered setting. `config/settings.json` holds the user values. The schema follows owo-dusk's `config/settings.json` model: each feature has an `enabled` flag and grouped paths. Read settings with `core.config.get("path.to.key")`. Write them with `core.config.apply_patch({path: value})`, which validates, writes atomically, and refreshes the in-memory copy. Call `core.config.maybe_reload()` at the top of each cycle. Do not add secrets to `config/settings.json`. The dashboard `Config` page edits this file through `POST /api/config`, which needs the admin gates. Safety fields are read-only.

| Name | Value | Notes |
|---|---|---|
| `OWO_BOT_ID` | `408785106942164992` | All reply detection keys off this id. |
| `CHANNEL_ID` | from `accounts.json` | Main automation channel. The primary profile holds it. |
| `BOSS_CHANNEL_ID` | `1412234015578132511` | Boss channel. Also `boss.channel_id`. |
| `EVENT_CHANNEL_ID` | `420105503419531267` | Event FAQ channel. Also `events.channel_id`. |
| `CRATE_OPEN_INTERVAL_S` | 50 | Crate opener interval. Also `inventory.crate_interval_secs`. |
| `BCRATE_ITEM_ID` | 99 | Basic crate item id. Also `inventory.bcrate_item_id`. |

Account values live in `accounts.json`: `TOKEN`, `CHANNEL_ID`, and optional `PRAY_TOKEN`. `.env` keeps global keys only, such as optional `DASHBOARD_ADMIN_IPS` and `DASHBOARD_PASSWORD`. See `.env.example`. `core.setup_checks.REQUIRED_KEYS` is `("TOKEN", "CHANNEL_ID")`. Quest and checklist images use the local solver.

Runtime files: `accounts.json`, `giveaway_db.json`, `reroll_state.json`, `unknownquests.txt`, `config/settings.json`. All are gitignored, because the dashboard writes them. `config.json` is the older committed file: `core/config.py` copies it to `config/settings.json` once, on first start, and never writes it again.

## Timing and humanization

- `jitter(base_ms, spread=0.12)` adds a random +/-12% and converts ms to seconds.
- `pick(seq)` chooses a random entry from `WH_WB_GAPS_MS` or `CYCLE_GAPS_MS`.
- Extra commands (`ww`, `w`, `w zoo`, `wcl`, `w pray`) fire at random through `maybe_extra`.
- **Human-verification hold:** an OwO message with both `human` and `link` (or an hcaptcha Verify button, an owobot.com/captcha link, or a letterword image) sets `CAPTCHA_HOLD`, alerts at detection, tries the matching solver (`cogs/captcha.py` for hCaptcha, `cogs/owo_captcha_solver.py` for letterword), and stays paused until OwO verifies the account. `safety.exit_on_captcha` plus `captcha.kill_after_secs` (default 590) exits the process if the hold stays unresolved. Never resume without proof or an explicit admin force. The pending hold persists in `captcha_pending_<account>.json` across restarts.

## Autohunt

- Sends `wah`, reads the embed, and handles "I WILL BE BACK IN" with a sleep.
- Uses essence with `w sac all` and `w upgrade gain all` when available.
- Sends `wah <amount>`, waits up to 20 s for the password image, solves it, then sends `wah <amount> <answer>`.
- Retries: 600 s without an embed, 60 s on parse or captcha failure, 4 h fallback.

## Tests

```powershell
python -m pytest tests/ -v
```

- 59 test files with 905 tests. They cover `shared_state`, the dashboard HTML and its gates, the e2e server, the same-process site and bot lifecycle, quest OCR, event detection and logging, cash history, snapshot serialization, WCL claim, the install scripts, the setup page, the token check, every web control centre page, and the pure helpers of `main` and `praybot`.
- `test_dashboard_admin.py` binds a free port. `test_e2e_server.py` uses `DASHBOARD_PORT`, which defaults to 8080, so free the port first.
- `pytest-asyncio` is pinned in `requirements.txt`. The tests use `@pytest.mark.asyncio`.
- Importing `main` under pytest needs no token. A missing or non-numeric `CHANNEL_ID` becomes `0`.

## Docker and deploy

- `Dockerfile`: `debian:bookworm-slim` with Debian `python3-numpy`, `python3-pillow`, `python3-requests`, and `python3-aiohttp`. Pip installs `discord.py-self`, `python-dotenv`, and `pytz`.
- `docker-entrypoint.sh` starts `bootstrap.py --headless`. The site binds 8080. With a token and a channel stored, the bot connects in the same process. Otherwise the site serves `/welcome` and the container stays unhealthy. It also starts `praybot.py` when `PRAY_TOKEN` is set in the shell environment or the primary profile pray token in `accounts.json`. It exits when a started process dies, so `restart: unless-stopped` restarts it. The compose healthcheck reads `/api/status`, which reports `configured` and `bot_online`.
- `docker-compose.yml` uses host networking and mounts `.` to `/app`, so `.env` and runtime files stay visible.
- `deploy.py` copies sources to a LAN host and runs `docker compose down && up -d --build`. It holds hardcoded credentials, is gitignored, and must stay untracked. Do not log its values.

## Git workflow

- `main` is the default branch. `origin/feat/webui` is the active feature branch and is ahead of `main`. `origin/master` is older and behind. `origin/shipment` also exists.
- Commit one logical change at a time. Push only when the user asks.
- Before any push, run `git status --short`. Confirm that `deploy.py`, `.env`, and runtime JSON files are absent.
- Never force-push, reset hard, or delete a branch without user confirmation. The exception is the agent's own merged pull request branch. Follow `Branch and worktree cleanup` below for that exception.

### Branch and worktree cleanup

- The repo deletes the remote head branch on merge. The GitHub setting `delete_branch_on_merge` is `true`.
- Set `fetch.prune=true` in each clone. Run `git config fetch.prune true` once per clone.
- Worktree removal deletes the folder only. The branch stays. Delete the branch as a separate step.
- Each agent removes the branch that the agent created. The agent does this step after the pull request merges.
- Complete these steps in order:
  1. Confirm the pull request state is `merged`. Run `gh pr view <number> --json state`.
  2. Confirm no running or waiting thread uses the branch. Check the thread list and `git worktree list`.
  3. Confirm the worktree status is clean. Confirm no commit exists only on the branch. A squash merge rewrites commits. The merged pull request is the proof in that case.
  4. Remove the worktree. Run `git worktree remove <path>` and then `git worktree prune`.
  5. Delete the local branch. Run `git branch -d <branch>`. Use `-D` only after step 1 confirms the merge.
  6. Delete the remote branch only if it still exists. Run `git push origin --delete <branch>`.
  7. Run `git fetch --prune`. Run `git branch -a` and confirm the branch is absent.
- Never delete a branch with a `+` marker in `git branch`. The `+` marker means a worktree uses the branch.
- Never delete a branch with an open pull request. Never delete a branch with a dirty worktree.
- Report stale branches from other threads to the user. Do not delete those branches. Wait for user confirmation.
- An agent cannot delete the worktree that the agent runs in. The agent reports the branch name in the final answer. The next cleanup step runs after the thread closes.

## Do / Don't

Do:

- Register the listener before you send a command.
- Emit telemetry through `shared_state.add_event(...)` and `update(...)`.
- Handle both components v2 and legacy embeds when you parse an OwO reply.
- Keep OwO regexes tolerant of bold markdown, superscript digits, and commas in numbers.
- Keep GPL-3.0 headers when you copy code.

Don't:

- Do not call `message_queue.get()` directly for a reply.
- Do not run two `wait_for_owo*` waiters at once.
- Do not remove the captcha hold or `enable_debug_events=True`. Do not clear `CAPTCHA_HOLD` without OwO proof or an explicit admin force.
- Do not reformat the `run_loop` body. Cycle order and counter seeding are tightly coupled.
- Do not widen `deploy.py` or log its credentials.

## Known issues

- `praybot.py` has no tests for its live loop. The tests cover pure helpers only.
- With `HELP_CHANNEL_ID = 0`, `_post_owoq` skips the post and logs one info line. Social quests are then rerolled.
- `config.json` is not tracked. `core/config.py` copies it to `config/settings.json` once, on first start, and never writes it again. `config/settings.json` is gitignored.
- Some config fields need a restart. Their help text says so.
