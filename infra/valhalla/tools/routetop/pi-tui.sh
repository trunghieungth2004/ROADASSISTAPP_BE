#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PI="${ROUTING_PI_TARGET:-archlinux@192.168.50.237}"
KEY="${ROUTING_SSH_KEY:-$HOME/.ssh/roadassist_pi}"
PORT="${ROUTING_TUI_PORT:-18002}"
HEALTH_PORT="${ROUTING_HEALTH_PORT:-18091}"
FAN_PORT="${ROUTING_FAN_TUI_PORT:-18093}"
FAN_URL="${ROUTING_FAN_URL:-http://127.0.0.1:$FAN_PORT}"
API_URL="${ROUTING_API_URL:-https://api-pgjgmzblba-as.a.run.app}"
SECRET_FILE="${ROUTING_TUI_SECRET_FILE:-$ROOT/../../../../functions/config/routingTui.json}"

ssh -N -o BatchMode=yes -o ExitOnForwardFailure=yes \
    -o StrictHostKeyChecking=accept-new \
    -o ServerAliveInterval=30 -o ServerAliveCountMax=3 \
    -L "$PORT:127.0.0.1:8002" \
    -L "$HEALTH_PORT:127.0.0.1:8090" \
    -L "$FAN_PORT:127.0.0.1:8095" \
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

"$ROOT/run" \
    --url "http://127.0.0.1:$PORT" \
    --host-url "http://127.0.0.1:$HEALTH_PORT/health" \
    --ssh-host "$PI" \
    --ssh-key "$KEY" \
    --api-url "$API_URL" \
    --api-secret-file "$SECRET_FILE" \
    --tz-offset "${ROUTING_TZ_OFFSET:-7}" \
    --fan-url "$FAN_URL" \
    "$@"
