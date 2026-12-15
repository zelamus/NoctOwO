#!/bin/sh
# start.sh - start NoctOwo from the virtual environment.
# Usage: ./start.sh [entry.py]
# The default entry is bootstrap.py. It starts the site and the bot in one
# process. The site serves /welcome when a token or channel is missing.
# Pass main.py or praybot.py to run one of the other entry points.
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$ROOT"

ENTRY=${1:-bootstrap.py}
if [ $# -gt 0 ]; then
    shift
fi

if [ ! -x .venv/bin/python ]; then
    printf 'error: .venv is missing.\n' >&2
    printf 'Run ./install.sh first.\n' >&2
    exit 1
fi

if [ ! -f "$ENTRY" ]; then
    printf 'error: no such entry point: %s\n' "$ENTRY" >&2
    printf 'Use bootstrap.py, main.py or praybot.py.\n' >&2
    exit 1
fi

exec .venv/bin/python "$ENTRY" "$@"
