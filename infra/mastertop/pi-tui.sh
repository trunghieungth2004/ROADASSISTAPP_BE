#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$ROOT/../.." && pwd)"
PI="${MASTER_PI_TARGET:-${RADIO_PI_TARGET:-archlinux@192.168.50.237}}"
KEY="${MASTER_SSH_KEY:-${RADIO_SSH_KEY:-$HOME/.ssh/roadassist_pi}}"
RADIO_PORT="${MASTER_RADIO_TUI_PORT:-18095}"
ROUTING_PORT="${MASTER_ROUTING_TUI_PORT:-18096}"
FAN_PORT="${MASTER_FAN_TUI_PORT:-18097}"
API_URL="${ROUTING_API_URL:-https://api-pgjgmzblba-as.a.run.app}"
SECRET_FILE="${ROUTING_TUI_SECRET_FILE:-$REPO/functions/config/routingTui.json}"
RADIO_ENV="${RADIO_ENV_FILE:-$REPO/infra/radio/.env}"
WATCH_ROOT="${MASTER_WATCH_ROOT:-${WATCH_TILES_PI_ROOT:-/home/archlinux/roadassist-watch-tiles}}"
TZ_OFFSET="${MASTER_TZ_OFFSET:-${ROUTING_TZ_OFFSET:-7}}"

ssh -N -o BatchMode=yes -o ExitOnForwardFailure=yes \
    -o StrictHostKeyChecking=accept-new \
    -o ServerAliveInterval=30 -o ServerAliveCountMax=3 \
    -L "$RADIO_PORT:127.0.0.1:8090" \
    -L "$ROUTING_PORT:127.0.0.1:8002" \
    -L "$FAN_PORT:127.0.0.1:8095" \
    -i "$KEY" "$PI" &
TUNNEL_PID=$!

cleanup() {
    kill "$TUNNEL_PID" >/dev/null 2>&1 || true
}
trap cleanup EXIT INT TERM

wait_port() {
    local port="$1"
    for _ in $(seq 1 50); do
        if (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null; then
            exec 3>&-
            return 0
        fi
        sleep 0.1
    done
    return 1
}

wait_port "$RADIO_PORT"
wait_port "$ROUTING_PORT"
wait_port "$FAN_PORT"

"$ROOT/run" \
    --tz-offset "$TZ_OFFSET" \
    --ssh-host "$PI" \
    --ssh-key "$KEY" \
    --radio-url "http://127.0.0.1:$RADIO_PORT" \
    --radio-env-file "$RADIO_ENV" \
    --routing-url "http://127.0.0.1:$ROUTING_PORT" \
    --routing-host-url "http://127.0.0.1:$RADIO_PORT/health" \
    --routing-api-url "$API_URL" \
    --routing-api-secret-file "$SECRET_FILE" \
    --fan-url "http://127.0.0.1:$FAN_PORT" \
    --fan-token "${FAN_CONTROL_TOKEN:-}" \
    --watch-root "$WATCH_ROOT" \
    --watch-gateway-url "http://127.0.0.1:8080/watch-tiles/current" \
    --watch-token-file "/home/archlinux/roadassist-pi-gateway/.env" \
    "$@"
