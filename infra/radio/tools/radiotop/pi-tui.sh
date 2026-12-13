#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PI="${RADIO_PI_TARGET:-archlinux@192.168.50.237}"
KEY="${RADIO_SSH_KEY:-$HOME/.ssh/roadassist_pi}"
PORT="${RADIO_TUI_PORT:-18090}"
REMOTE_PORT="${RADIO_REMOTE_PORT:-8090}"

ssh -N -o BatchMode=yes -o ExitOnForwardFailure=yes \
    -o StrictHostKeyChecking=accept-new \
    -o ServerAliveInterval=30 -o ServerAliveCountMax=3 \
    -L "$PORT:127.0.0.1:$REMOTE_PORT" \
    -i "$KEY" "$PI" &
TUNNEL_PID=$!

cleanup() {
    kill "$TUNNEL_PID" >/dev/null 2>&1 || true
}
trap cleanup EXIT INT TERM

for _ in $(seq 1 50); do
    if (exec 3<>"/dev/tcp/127.0.0.1/$PORT") 2>/dev/null; then
        exec 3>&-
        break
    fi
    sleep 0.1
done

"$ROOT/radiotop" --url "http://127.0.0.1:$PORT" --env-file "$ROOT/.env" "$@"
