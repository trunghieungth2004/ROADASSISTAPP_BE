#!/bin/sh
set -eu

ROOT="$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)"
SERVICE_USER="${SUDO_USER:-$(id -un)}"
PORT=8090
WEBHOOK="${RADIO_ALERT_WEBHOOK:-}"
ACTION=install

usage() {
  echo "usage: $0 [--root PATH] [--user USER] [--port PORT] [--webhook URL] [--uninstall]" >&2
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --root)
      shift
      ROOT="${1:-}"
      ;;
    --user)
      shift
      SERVICE_USER="${1:-}"
      ;;
    --port)
      shift
      PORT="${1:-}"
      ;;
    --webhook)
      shift
      WEBHOOK="${1:-}"
      ;;
    --uninstall)
      ACTION=uninstall
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      usage
      exit 1
      ;;
  esac
  shift
done

if [ "$(id -u)" -ne 0 ]; then
  echo "run as root: sudo $0" >&2
  exit 1
fi
if [ -z "$ROOT" ] || [ ! -d "$ROOT/tools" ]; then
  echo "invalid radio root: $ROOT" >&2
  exit 1
fi
if [ -z "$SERVICE_USER" ]; then
  echo "service user is empty" >&2
  exit 1
fi
case "$PORT" in
  ''|*[!0-9]*) echo "invalid port: $PORT" >&2; exit 1 ;;
esac

SERVICES="radio-health.service radio-health.timer radio-coverage.service radio-coverage.timer radio-audit.service radio-audit.timer radio-eval.service radio-eval.timer radio-two-source.service radio-backup.service radio-backup.timer"
TIMERS="radio-health.timer radio-coverage.timer radio-audit.timer radio-eval.timer radio-backup.timer"

if [ "$ACTION" = "uninstall" ]; then
  systemctl disable --now $TIMERS radio-two-source.service >/dev/null 2>&1 || true
  for unit in $SERVICES; do
    rm -f "/etc/systemd/system/$unit"
  done
  systemctl daemon-reload
  echo "removed radio monitoring units"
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
        -e "s#/home/archlinux/ROADASSISTAPP_BE/infra/radio#$ROOT#g" \
        -e "s#/home/archlinux/ROADASSISTAPP_BE/documentation#$ROOT/documentation#g" \
        -e "s#^User=.*#User=$SERVICE_USER#" \
        -e "s#^Environment=RADIO_ALERT_WEBHOOK=.*#Environment=RADIO_ALERT_WEBHOOK=$escaped_webhook#" \
        -e "s#127.0.0.1:8090#127.0.0.1:$PORT#g" \
        "$source_file" > "/etc/systemd/system/$unit"
      ;;
    *)
      sed \
        -e "s#/home/archlinux/ROADASSISTAPP_BE/infra/radio#$ROOT#g" \
        -e "s#/home/archlinux/ROADASSISTAPP_BE/documentation#$ROOT/documentation#g" \
        "$source_file" > "/etc/systemd/system/$unit"
      ;;
  esac
done
systemctl daemon-reload
pkill -f 'tools/two_source_monitor.py' >/dev/null 2>&1 || true
pkill -f 'runtime/two-source-monitor.sh' >/dev/null 2>&1 || true
systemctl enable --now $TIMERS radio-two-source.service
systemctl --no-pager status $TIMERS radio-two-source.service
