#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MODE="${1:-status}"
PI_TARGET="${GATEWAY_PI_TARGET:-archlinux@192.168.50.237}"
PI_ROOT="${GATEWAY_PI_ROOT:-/home/archlinux/roadassist-pi-gateway}"
SSH_KEY="${GATEWAY_SSH_KEY:-$HOME/.ssh/roadassist_pi}"
SSH_OPTS=(-i "$SSH_KEY" -o BatchMode=yes -o ConnectTimeout=10)

usage() {
  echo "usage: $(basename "$0") <sync|deploy|status|logs|restart|remove>" >&2
}

ssh_pi() {
  ssh "${SSH_OPTS[@]}" "$PI_TARGET" "$@"
}

sync_files() {
  ssh_pi "mkdir -p '$PI_ROOT/config' '$PI_ROOT/runtime/caddy-data' '$PI_ROOT/runtime/caddy-config'"
  rsync -az --delete \
    --exclude '.env' \
    --exclude 'runtime' \
    -e "ssh ${SSH_OPTS[*]}" \
    "$ROOT/" "$PI_TARGET:$PI_ROOT/"
}

require_env() {
  if ! ssh_pi "test -f '$PI_ROOT/.env'"; then
    echo "[gateway] missing $PI_ROOT/.env on Pi" >&2
    exit 1
  fi
}

case "$MODE" in
  sync)
    sync_files
    ;;
  deploy)
    sync_files
    require_env
    ssh_pi "cd '$PI_ROOT' && docker network inspect roadassist-radio_default >/dev/null 2>&1 && docker compose up -d"
    ;;
  status)
    ssh_pi "cd '$PI_ROOT' && docker compose ps"
    ;;
  logs)
    ssh_pi "cd '$PI_ROOT' && docker compose logs --tail=100 caddy"
    ;;
  restart)
    ssh_pi "cd '$PI_ROOT' && docker compose restart caddy"
    ;;
  remove)
    ssh_pi "cd '$PI_ROOT' && docker compose down"
    ;;
  -h|--help|"")
    usage
    ;;
  *)
    usage
    exit 1
    ;;
esac
