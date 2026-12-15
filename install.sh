#!/bin/sh
# install.sh - set up NoctOwo on Linux, macOS, or Termux.
#
# The script is idempotent: an existing .venv and an existing .env are kept.
# It never writes a token. The default action starts the site, where the owner
# enters the values. A value that is already set is never asked again.
#
# Termux has no Android wheel for numpy, Pillow, or onnxruntime. On Termux the
# script uses the pkg versions of numpy and Pillow, and it skips onnxruntime.
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
RUN=1
MODE=page
SETUP_CHOICE=

usage() {
    printf 'usage: %s [--dir DIR] [--no-setup | --start] [--terminal-setup]\n' "$0"
    printf '  --dir DIR         install into DIR (default: the script folder)\n'
    printf '  --no-setup        install only. Do not start the site.\n'
    printf '  --start           install and start the site (default)\n'
    printf '  --terminal-setup  ask for the values in this terminal instead\n'
    printf '  -h, --help        show this text\n'
}

say() {
    printf '%s\n' "$*"
}

die() {
    printf 'error: %s\n' "$*" >&2
    exit 1
}

while [ $# -gt 0 ]; do
    case "$1" in
        --dir)
            [ $# -ge 2 ] || die "--dir needs a path"
            ROOT=$2
            shift 2
            ;;
        --no-setup)
            if [ -n "$SETUP_CHOICE" ] && [ "$SETUP_CHOICE" != no-setup ]; then
                die "--no-setup cannot be combined with --$SETUP_CHOICE"
            fi
            SETUP_CHOICE=no-setup
            RUN=0
            shift
            ;;
        --start)
            if [ -n "$SETUP_CHOICE" ] && [ "$SETUP_CHOICE" != start ]; then
                die "--start cannot be combined with --$SETUP_CHOICE"
            fi
            SETUP_CHOICE=start
            RUN=1
            shift
            ;;
        --terminal-setup)
            if [ -n "$SETUP_CHOICE" ] && [ "$SETUP_CHOICE" != terminal-setup ]; then
                die "--terminal-setup cannot be combined with --$SETUP_CHOICE"
            fi
            SETUP_CHOICE=terminal-setup
            MODE=terminal
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            die "unknown option: $1"
            ;;
    esac
done

if [ -d "$ROOT" ]; then
    ROOT=$(CDPATH= cd -- "$ROOT" && pwd)
else
    mkdir -p "$ROOT" || die "cannot create folder: $ROOT"
    ROOT=$(CDPATH= cd -- "$ROOT" && pwd)
fi
cd "$ROOT"

say "Folder: $ROOT"
[ -f requirements.txt ] || die "requirements.txt is missing in $ROOT. Point --dir at a clone of NoctOwo."

# 1. Notice Termux before anything else, because the checks differ there.
TERMUX=0
if [ -n "${TERMUX_VERSION:-}" ] || [ -d /data/data/com.termux/files/usr ]; then
    TERMUX=1
    say "Termux: yes"
fi

# 2. Find Python 3.11 or newer. Test each candidate before choosing it, so an
#    old python3 does not hide a newer python.
PY=""
for candidate in python3.13 python3.12 python3.11 python3 python; do
    if command -v "$candidate" >/dev/null 2>&1 \
        && "$candidate" -c 'import sys; sys.exit(0 if sys.version_info[:2] >= (3, 11) else 1)' 2>/dev/null; then
        PY=$candidate
        break
    fi
done
[ -n "$PY" ] || die "Python 3.11 or newer is required.
  Ubuntu/Debian: sudo apt install python3 python3-venv
  Fedora:        sudo dnf install python3
  macOS:         brew install python@3.12
  Termux:        pkg install python
  Windows:       winget install Python.Python.3.12"
say "Python: $("$PY" --version 2>&1)"

# 3. On Termux, numpy, Pillow, and the C toolchain come from pkg.
if [ "$TERMUX" -eq 1 ]; then
    "$PY" -c 'import numpy, PIL' 2>/dev/null || die "Termux needs numpy and Pillow from pkg.
  pkg install python-numpy python-pillow
  Then run this script again."
    for tool in clang make pkg-config; do
        command -v "$tool" >/dev/null 2>&1 || die "Termux needs a C toolchain to build cffi.
  pkg install clang make pkg-config libffi
  Then run this script again."
    done
fi

# 4. Create the virtual environment only when it is absent.
if [ -d .venv ]; then
    [ -x .venv/bin/python ] || die ".venv exists but has no bin/python. Remove it and run this script again."
    .venv/bin/python -c 'import sys; sys.exit(0 if sys.version_info[:2] >= (3, 11) else 1)' 2>/dev/null \
        || die "The existing .venv does not use Python 3.11 or newer. Remove .venv and run this script again."
    say "Keeping the existing .venv."
else
    say "Creating .venv ..."
    if [ "$TERMUX" -eq 1 ]; then
        "$PY" -m venv --system-site-packages .venv || die "Could not create .venv.
  Termux: pkg install python-pip
  Then run this script again."
    else
        "$PY" -m venv .venv || die "Could not create .venv.
  Ubuntu/Debian: sudo apt install python3-venv
  Then run this script again."
    fi
fi

if [ "$TERMUX" -eq 1 ]; then
    .venv/bin/python -c 'import numpy, PIL' 2>/dev/null || die "The .venv cannot see the Termux numpy and Pillow packages.
  Remove .venv and run this script again."
fi

# 5. Install the dependencies.
REQ_FILE=requirements.txt
if [ "$TERMUX" -eq 1 ]; then
    # Android has no wheel for these three packages. Termux supplies the first
    # two, and the bot runs without onnxruntime.
    REQ_FILE=.venv/requirements-termux.txt
    grep -viE '^(numpy|pillow|onnxruntime|curl_cffi|playwright)([=<>!~ ]|$)' requirements.txt > "$REQ_FILE"
    say "Skipping numpy, Pillow, onnxruntime, curl_cffi, and playwright in requirements.txt. Top.gg voting stays off on Termux."
fi
say "Installing $REQ_FILE ..."
.venv/bin/python -m pip install -r "$REQ_FILE"
if [ "$TERMUX" -eq 0 ] && [ "${OWOSELF_VOTE_BROWSER:-0}" = "1" ]; then
    say "Installing the vote fallback browser ..."
    if command -v apt-get >/dev/null 2>&1 && { [ "$(id -u)" -eq 0 ] || sudo -n true 2>/dev/null; }; then
        if [ "$(id -u)" -eq 0 ]; then
            .venv/bin/python -m playwright install --with-deps chromium || say "ERROR: browser install failed. The request vote still runs."
        else
            sudo .venv/bin/python -m playwright install --with-deps chromium || say "ERROR: browser install failed. The request vote still runs."
        fi
    else
        .venv/bin/python -m playwright install chromium || say "ERROR: browser install failed. On Debian or Ubuntu run: sudo .venv/bin/python -m playwright install --with-deps chromium. The request vote still runs."
    fi
else
    say "Skipping the vote fallback browser. Set OWOSELF_VOTE_BROWSER=1 to install it."
fi

# 6. Create .env only when it is absent.
if [ -f .env ]; then
    say "Keeping the existing .env."
else
    [ -f .env.example ] || die ".env.example is missing. Restore it and run this script again."
    cp .env.example .env
    chmod 600 .env 2>/dev/null || true
    say "Created .env from .env.example."
fi

next_steps() {
    say ""
    say "Next steps:"
    say "  1. Start the bot: ./start.sh"
    if [ "${1:-}" = "terminal" ]; then
        say "  2. Open the dashboard after the start: http://127.0.0.1:8080"
    else
        say "  2. The site serves /welcome while a token or channel is missing."
    fi
    if [ "$TERMUX" -eq 1 ]; then
        say "  3. Keep the phone awake: termux-wake-lock"
    fi
}

# 7. Ask for the values, or start the site.
if [ "$RUN" -eq 0 ]; then
    say "Skipping the start because --no-setup was given."
    next_steps
    exit 0
fi

if [ "$MODE" = terminal ]; then
    say ""
    say "Starting the terminal wizard ..."
    WIZARD_STATUS=0
    .venv/bin/python setup.py || WIZARD_STATUS=$?
    if [ "$WIZARD_STATUS" -ne 0 ]; then
        say "The wizard stopped with an error. Run .venv/bin/python setup.py again."
        next_steps terminal
        exit "$WIZARD_STATUS"
    fi
    next_steps terminal
    exit 0
fi

[ -f bootstrap.py ] || die "bootstrap.py is missing. Restore it and run this script again."
say ""
say "Starting the site ..."
exec .venv/bin/python bootstrap.py
