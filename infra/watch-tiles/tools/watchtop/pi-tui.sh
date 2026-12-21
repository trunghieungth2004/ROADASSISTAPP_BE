#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET="${WATCH_TILES_PI_TARGET:-archlinux@192.168.50.237}"
KEY="${WATCH_TILES_SSH_KEY:-$HOME/.ssh/roadassist_pi}"
REMOTE_ROOT="${WATCH_TILES_PI_ROOT:-/home/archlinux/roadassist-watch-tiles}"

exec "$ROOT/run" \
  --ssh-host "$TARGET" \
  --ssh-key "$KEY" \
  --remote-root "$REMOTE_ROOT" \
  --root "$REMOTE_ROOT" \
  --gateway-url "http://127.0.0.1:8080/watch-tiles/current" \
  --token-file "/home/archlinux/roadassist-pi-gateway/.env" \
  "$@"
