#!/bin/sh
# Entrypoint that starts both selfbots inside the same container:
#   NoctOwo (bootstrap.py)     — the dashboard site and the wh/wb grind bot
#                                   in one process. The setup page appears at
#                                   /welcome when a token or channel is missing.
#   praybot    (praybot.py)       — the standalone wpray streak bot
#
# praybot starts only when PRAY_TOKEN is set. Discord allows one gateway
# session per token, so sharing TOKEN with main.py would fight for the session.
# If a started process exits, the whole container shuts down
# (docker-compose `restart: unless-stopped` then brings both back),
# so a crash in one never leaves the other running alone unnoticed.

set -u

MAIN_PID=""
PRAY_PID=""

cleanup() {
    trap - TERM INT
    echo "[entrypoint] shutting down ..."
    if [ -n "$MAIN_PID" ]; then
        kill "$MAIN_PID" 2>/dev/null || true
    fi
    if [ -n "$PRAY_PID" ]; then
        kill "$PRAY_PID" 2>/dev/null || true
    fi
    if [ -n "$MAIN_PID" ]; then
        wait "$MAIN_PID" 2>/dev/null || true
    fi
    if [ -n "$PRAY_PID" ]; then
        wait "$PRAY_PID" 2>/dev/null || true
    fi
    exit 0
}
trap cleanup TERM INT

# docker-compose does not forward PRAY_TOKEN. Read the pray token from
# accounts.json when the shell environment has no value. Fall back to the
# mounted .env only when no accounts.json exists. An existing profile with
# an empty pray token means the user cleared it.
if [ -z "${PRAY_TOKEN:-}" ] && [ -f accounts.json ]; then
    PRAY_TOKEN=$(python3 -c 'import json; ps=[p for p in json.load(open("accounts.json")) if isinstance(p, dict)]; sel=next((p for p in ps if p.get("name") == "primary"), ps[0] if ps else {}); print(sel.get("pray_token") or "", end="")' 2>/dev/null)
fi
if [ -z "${PRAY_TOKEN:-}" ] && [ ! -f accounts.json ] && [ -f .env ]; then
    PRAY_TOKEN=$(grep -E '^PRAY_TOKEN=' .env | head -n 1 | cut -d= -f2-)
    PRAY_TOKEN=$(printf '%s' "$PRAY_TOKEN" | tr -d '"')
fi
export PRAY_TOKEN="${PRAY_TOKEN:-}"

echo "[entrypoint] starting setup or NoctOwo ..."
python3 -u bootstrap.py --headless &
MAIN_PID=$!

PRAY_PID=""
if [ -n "${PRAY_TOKEN:-}" ]; then
    echo "[entrypoint] starting praybot (praybot.py) ..."
    python3 -u praybot.py &
    PRAY_PID=$!
else
    echo "[entrypoint] PRAY_TOKEN is empty — skipping praybot (use a dedicated token)."
fi

while kill -0 "$MAIN_PID" 2>/dev/null; do
    if [ -n "$PRAY_PID" ] && ! kill -0 "$PRAY_PID" 2>/dev/null; then
        echo "[entrypoint] praybot exited - shutting down container"
        exit 1
    fi
    sleep 1
done

echo "[entrypoint] bootstrap.py exited — shutting down container"
exit 1