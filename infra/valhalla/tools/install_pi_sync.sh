#!/bin/sh
set -eu

ROOT="$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)"
SERVICE_USER="${SUDO_USER:-archlinux}"

if [ "$(id -u)" -ne 0 ]; then
  echo "run as root: sudo $0" >&2
  exit 1
fi

exec "$ROOT/tools/install_monitoring.sh" --root "$ROOT" --user "$SERVICE_USER" "$@"
