<div align="center">
<img src="imgs/banner.png" alt="NoctOwo" width="100%">
</div>

# NoctOwo

NoctOwo is a Python selfbot.
It plays the OwO Discord game for you.
It hunts and battles.
It completes quests.
It joins boss battles and giveaways.
It has a web dashboard for setup and settings.

> **Warning:** A selfbot breaks the Discord Terms of Service and the OwO rules. Discord can ban the account. Use an account that you accept to lose.

## Quickstart

Windows PowerShell:

```powershell
irm https://raw.githubusercontent.com/zelamus/NoctOwO/main/get.ps1 | iex
```

Linux, macOS, and Termux:

```sh
f=$(mktemp) && curl -fsSL https://raw.githubusercontent.com/zelamus/NoctOwO/main/get.sh -o "$f" && sh "$f"
```

1. The installer clones the project into `~/NoctOwO`.
2. It creates `.venv`.
3. It starts the setup page.
4. Open the URL that the terminal prints.
5. Paste your Discord user token on the setup page.
6. Pick a channel on the setup page.
7. The bot starts when the check passes.


## Requirements

- You need Python 3.11 or newer.
  The installer does not install Python.
  It prints the install command for your system.
- You need `git`.
- You need a Discord user token.
  A bot token does not work.

## What it does

| Area | What it does |
|---|---|
| Hunt and battle loop | Hunts and battles for you. |
| Auto-hunt | Runs auto-hunt with essence. |
| Lootboxes and crates | Opens lootboxes and crates for you. |
| Daily checklist and quests | Completes and claims the daily checklist and quests. Reads the quest and checklist images on your own machine. It needs no OCR key and no network. |
| Boss battles | Joins boss battles for you. |
| Giveaways | Joins giveaways for you. |
| Captcha | Handles letter captcha and hCaptcha. |
| top.gg autovote | Votes on top.gg by itself when the checklist vote task opens. A browser finishes the vote if top.gg shows a captcha. |
| Pray streak | Runs the pray streak bot. |
| Many accounts | Runs many accounts from one dashboard. |
| Schedule | Runs each account on a weekly schedule. You set the run hours for each account and each day. |
| Custom commands | Runs your own commands on a timer. |
| Cash and zoo | Shows cash and zoo results in the dashboard. |

## Screenshots

The overview shows cash, cycles, gems, quests, and the checklist at a glance.

<img src="imgs/readme/overview.jpg" alt="NoctOwo overview" width="100%">

The dashboard has six themes.
You pick the theme in Settings.

<div>
<img src="imgs/readme/overview-current.jpg" alt="Current theme" width="19%">
<img src="imgs/readme/overview-t3plum.jpg" alt="Plum theme" width="19%">
<img src="imgs/readme/overview-electric.jpg" alt="Electric theme" width="19%">
<img src="imgs/readme/overview-ocean.jpg" alt="Ocean theme" width="19%">
<img src="imgs/readme/overview-ember.jpg" alt="Ember theme" width="19%">
</div>

The captcha page shows captcha history, hourly counts, and the YesCaptcha balance.

<img src="imgs/readme/captcha.jpg" alt="NoctOwo captcha page" width="100%">

The analytics page shows cash flow and command history for every account.

<img src="imgs/readme/analytics.jpg" alt="NoctOwo analytics page" width="100%">

The schedule page sets the run hours for each account.

<img src="imgs/readme/schedule.jpg" alt="NoctOwo schedule page" width="100%">

## Everyday use

Start the bot from the clone folder:

```sh
./start.sh
```

```powershell
.\start.ps1
```

Open `http://127.0.0.1:8080/` for the dashboard.
Stop the bot with `Ctrl+C` in the terminal.
Settings live on the dashboard Config page.
Settings also live in `config/settings.json`.

## Manual install

```sh
git clone https://github.com/zelamus/NoctOwO.git
cd NoctOwO
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python bootstrap.py --force-setup
```

On Windows, use `.venv\Scripts\python.exe` and `.\install.ps1`.

## Docker

Run this command in the clone folder:

```sh
docker compose up -d --build
```

The site opens on the dashboard port.
Without a token and a channel, it serves the setup page.

## Troubleshooting

| Problem | Fix |
|---|---|
| The installer returns `404`. | Check the repository URL in the command. Check the network connection. |
| Python is not found. | Install Python 3.11 or newer. Run the installer again. |
| The bot token does not work. | Use a user token. |
| Port 8080 is in use. | Start with `--port`. Run `python bootstrap.py --port 8090`. |
| The bot does nothing after setup. | Run `python bootstrap.py --check`. |
| The bot stops at a captcha hold. | The bot pauses until OwO verifies the account. Solve the captcha in Discord. Never force past the hold casually. |

## License

GPL-3.0-only. See `LICENSE`.

Parts of the code come from [EchoQuill/owo-dusk](https://github.com/EchoQuill) and [realphandat/phandat-selfbot](https://github.com/realphandat/phandat-selfbot). Keep the license headers in `cogs/huntBotSolver.py`, `cogs/bossbattle.py`, and `components_v2/`.
