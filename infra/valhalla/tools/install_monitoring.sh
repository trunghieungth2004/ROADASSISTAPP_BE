#!/bin/sh
set -eu

ROOT="$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)"
SERVICE_USER="${SUDO_USER:-$(id -un)}"
WEBHOOK="${ROUTING_ALERT_WEBHOOK:-}"
ACTION=install

usage() {
  echo "usage: $0 [--root PATH] [--user USER] [--webhook URL] [--uninstall]" >&2
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --root) shift; ROOT="${1:-}" ;;
    --user) shift; SERVICE_USER="${1:-}" ;;
    --webhook) shift; WEBHOOK="${1:-}" ;;
    --uninstall) ACTION=uninstall ;;
    -h|--help) usage; exit 0 ;;
    *) usage; exit 1 ;;
  esac
  shift
done

if [ "$(id -u)" -ne 0 ]; then
  echo "run as root: sudo $0" >&2
  exit 1
fi
if [ -z "$ROOT" ] || [ ! -d "$ROOT/tools" ]; then
  echo "invalid routing root: $ROOT" >&2
  exit 1
fi
if [ -z "$SERVICE_USER" ]; then
  echo "service user is empty" >&2
  exit 1
fi

SERVICES="routing-health.service routing-health.timer routing-audit.service routing-audit.timer routing-coverage.service routing-coverage.timer routing-sync.service routing-sync.timer"
TIMERS="routing-health.timer routing-audit.timer routing-coverage.timer routing-sync.timer"

if [ "$ACTION" = "uninstall" ]; then
  systemctl disable --now $TIMERS >/dev/null 2>&1 || true
  for unit in $SERVICES; do
    rm -f "/etc/systemd/system/$unit"
  done
  systemctl daemon-reload
  echo "removed routing monitoring units"
  exit 0
fi

escaped_webhook="$(printf '%s' "$WEBHOOK" | sed 's/[&#]/\\&/g')"
for unit in $SERVICES; do
  source_file="$ROOT/deploy/$unit"
  if [ ! -f "$source_file" ]; then
    echo "missing unit source: $source_file" >&2
    exit 1
  fi
  case "$unit" in
    *.service)
      sed \
        -e "s#/home/archlinux/ROADASSISTAPP_BE/infra/valhalla#$ROOT#g" \
        -e "s#/home/archlinux/ROADASSISTAPP_BE/documentation#$ROOT/documentation#g" \
        -e "s#^User=.*#User=$SERVICE_USER#" \
        -e "s#^Environment=ROUTING_ALERT_WEBHOOK=.*#Environment=ROUTING_ALERT_WEBHOOK=$escaped_webhook#" \
        "$source_file" > "/etc/systemd/system/$unit"
      ;;
    *)
      sed \
        -e "s#/home/archlinux/ROADASSISTAPP_BE/documentation#$ROOT/documentation#g" \
        "$source_file" > "/etc/systemd/system/$unit"
      ;;
  esac
done
systemctl daemon-reload
systemctl enable --now $TIMERS
systemctl --no-pager status $TIMERS
