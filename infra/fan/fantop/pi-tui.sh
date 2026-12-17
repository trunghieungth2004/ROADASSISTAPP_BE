#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PI="${FAN_PI_TARGET:-archlinux@192.168.50.237}"
KEY="${FAN_SSH_KEY:-$HOME/.ssh/roadassist_pi}"
PORT="${FAN_TUI_PORT:-18094}"
REMOTE_PORT="${FAN_REMOTE_PORT:-8095}"
TOKEN="${FAN_CONTROL_TOKEN:-}"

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

"$ROOT/run" --url "http://127.0.0.1:$PORT" --token "$TOKEN" "$@"
