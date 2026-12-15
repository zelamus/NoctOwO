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
