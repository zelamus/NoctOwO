#!/bin/sh
# get.sh - install and start NoctOwo with one command.
#
#   curl -fsSL https://raw.githubusercontent.com/zelamus/NoctOwO/main/get.sh | sh
#
# The script clones the project into $OWOSELF_DIR (default: ~/NoctOwO),
# updates an existing clone, then runs install.sh --start. install.sh creates
# .venv, installs requirements.txt, and opens the setup page.
#
# Environment:
#   OWOSELF_DIR   target folder (default: $HOME/NoctOwO)
#   OWOSELF_REPO  git URL (default: the NoctOwo repository)
#   OWOSELF_BRANCH  branch to clone (default: main)
set -eu

REPO=${OWOSELF_REPO:-https://github.com/zelamus/NoctOwO.git}
BRANCH=${OWOSELF_BRANCH:-main}
DIR=${OWOSELF_DIR:-$HOME/NoctOwO}
case "$DIR" in
    /*) ;;
    *) DIR="$(pwd)/$DIR" ;;
esac

say() {
    printf '%s\n' "$*"
}

die() {
    printf 'error: %s\n' "$*" >&2
    exit 1
}

say ""
say "  NoctOwo installer"
say ""

command -v git >/dev/null 2>&1 || die "git is required.
  Ubuntu/Debian: sudo apt install git
  Fedora:        sudo dnf install git
  macOS:         xcode-select --install
  Windows:       winget install Git.Git"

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
  Windows:       winget install Python.Python.3.12"

if [ -d "$DIR/.git" ]; then
    say "Updating $DIR ..."
    git -C "$DIR" pull --ff-only || die "git pull failed. Check the network and the access to $REPO."
elif [ -d "$DIR" ] && [ -n "$(ls -A "$DIR" 2>/dev/null)" ]; then
    die "$DIR exists and is not a git clone. Set OWOSELF_DIR to another folder."
else
    say "Cloning into $DIR ..."
    git clone --depth 1 --branch "$BRANCH" "$REPO" "$DIR" \
        || die "git clone failed. Check the network and the repository URL: $REPO.
  Or clone it yourself, then run ./install.sh"
fi

[ -f "$DIR/install.sh" ] || die "install.sh is missing from $DIR."

say ""
say "Installing ..."
cd "$DIR"
exec sh ./install.sh --start
