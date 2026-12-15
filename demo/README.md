# NoctOwo demo (GitHub Pages)

An interactive static demo of the full NoctOwo dashboard. Every page uses
artificial data. No bot runs. No token is used. No command is sent.

Open it at the Pages URL, or open `index.html` in a browser. The page works
from a local file. It needs no build step and no server.

## Pages

The hash router in `app.js` mirrors the real routes:

| Demo route | Real route | Page |
|---|---|---|
| `#/` | `/` | Overview (all accounts, then one account) |
| `#/p/accounts` | `/p/accounts` | Accounts and Secrets |
| `#/p/analytics` | `/p/analytics` | Analytics |
| `#/p/captcha` | `/p/captcha` | Captcha |
| `#/p/gambling` | `/p/gambling` | Gambling |
| `#/p/giveaway` | `/p/giveaway` | Giveaways |
| `#/p/logs` | `/p/logs` | Logs |
| `#/p/maintenance` | `/p/maintenance` | Maintenance |
| `#/p/schedule` | `/p/schedule` | Schedule |
| `#/p/watchdog` | `/p/watchdog` | Watchdog |
| `#/config` | `/config` | Settings and Themes |
| `#/welcome` | `/welcome` | First-run wizard |
| `#/login` | `/login` | Sign in |

## Demo accounts

`data.js` holds five artificial accounts: `zelamus`, `zelamus2`, `zelamus3`,
`zelamus4`, and `zelamus5`. `zelamus` is the main account. `zelamus4` is
offline. `zelamus5` starts with a captcha hold. The Overview captcha panel
and the Captcha page accept the demo answer `meow`.

Profile pictures in `assets/kittens/` are kitten photos cropped to squares
with Pillow. The source images came from TheCatAPI
(`https://thecatapi.com`). They stand in for Discord avatars. A demo has no
logged-in account, so it cannot fetch a real Discord avatar.

## Real data formats

The shapes in `data.js` were reverse-engineered from the bot code
(`main.py`, `cogs/autoquest.py`, `cogs/bossbattle.py`, `cogs/quest_ocr.py`,
`core/config.py`, and the test fixtures), then checked against a live
10-minute run in the `owoselfbot` directory. A dashboard snapshot from that
run supplied the inventory item list and pictures, the gem state
(`gem 1, 3, 4`, missing gem 4), the quest rows, and the cash magnitude. No
Discord user id, avatar, token, or channel id from the live account appears
in the demo.

- Gems: required gems default to `[1, 3, 4]`. Gem 1 drains per hunt.
  Gem 3 (Lucky) drains per animal caught. Gem 4 (Empowering) drains per
  animal doubled. The star gem is a separate slot.
- Inventory: item pictures in `assets/items/` are the OwO Discord emoji
  images the bot builds as
  `https://cdn.discordapp.com/emojis/{emoji_id}.png?size=64` (`.gif` for
  animated emoji). `box` is the lootbox count. `crate` is the weapon crate
  count. `bcrate` is the basic crate, item id 99. The dashboard grid
  excludes `box` and `crate` and shows them as counts. The capture had
  zero lootboxes and zero essence, so neither item appears in the grid.
- Checklist: `Claim your daily`, `Claim a vote`, `Send a cookie`,
  `Claim a quest`, `Use 3 Boss Tickets`, `Find 3 Lootboxes`,
  `Find 3 Weapon Crates`, each with a `current/total` fraction.
- Quests: real in-game texts such as `Receive an action from a friend`
  (`0/3`) and `Manually hunt` (`COMPLETED`). Rewards are pills with an
  amount and a hue (purple, orange, green, blue, red, gray).
- Events: real templates, for example `💰 Cash balance: 221,469 cowoncy`
  and `🦁 Zoo sell: +96,300 cowoncy`.
- Gambling defaults from the real settings: base bet 100, max bet 1,000,
  stop loss 5,000, take profit 10,000, daily loss limit 20,000, cooldown
  120 s, dry run on.

## Icons and fonts

The demo copies the exact assets the logged-in dashboard serves:

- `assets/lucide.min.js` — copy of `webui/assets/lucide.min.js`. This is the
  icon set from the account logged in at the real dashboard. The script
  replaces each `<i data-lucide="name">` element with an SVG icon.
- `assets/fonts/inter.woff2` and `assets/fonts/jetbrains-mono.woff2` —
  copies of `webui/assets/fonts/`.
- `assets/brand.png` — a 256 pixel resize of `imgs/logo.png`. The real app
  serves that file as `/brand.png` and as the favicon.

If you change the icon set in `webui/assets/`, copy the new file to
`demo/assets/` in the same commit.

## Publish on GitHub Pages

The live demo is served from the `gh-pages` branch. That branch holds the
contents of `demo/` at its root. Pages source is set to that branch:

```powershell
gh api repos/zelamus/NoctOwO/pages -X POST -f "source[branch]=gh-pages" -f "source[path]=/"
```

To publish an update, copy the new `demo/` contents to the `gh-pages`
branch root and push that branch. Then open
`https://zelamus.github.io/NoctOwO/`.

An Actions workflow that publishes `demo/` on push to `main` needs the
`workflow` token scope. The token used for the first publish did not have
that scope. Add the scope with `gh auth refresh -s workflow`, add
`.github/workflows/pages.yml` with an `upload-pages-artifact` step whose
path is `demo`, and switch Pages to the workflow build type.

## Test

```powershell
python -m pytest tests/test_demo_pages.py -v
```
