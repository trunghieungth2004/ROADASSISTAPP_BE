#!/usr/bin/env bash
set -euo pipefail

ROOT="$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)"
SERVICE_USER="${SUDO_USER:-archlinux}"
MANIFEST_URL="${WATCH_TILES_MANIFEST_URL:-}"
WEBHOOK="${WATCH_TILES_ALERT_WEBHOOK:-}"
ACTION=install
SCOPE="${WATCH_TILES_SYSTEMD_SCOPE:-system}"

usage() {
  echo "usage: $0 --root PATH --manifest-url URL [--user USER] [--scope system|user] [--uninstall]" >&2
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
    --manifest-url)
      shift
      MANIFEST_URL="${1:-}"
      ;;
    --webhook)
      shift
      WEBHOOK="${1:-}"
      ;;
    --scope)
      shift
      SCOPE="${1:-}"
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

case "$SCOPE" in
  system)
    if [ "$(id -u)" -ne 0 ]; then
      echo "run as root or use --scope user: sudo $0" >&2
      exit 1
    fi
    UNIT_DIR="/etc/systemd/system"
    SYSTEMCTL=(systemctl)
    ;;
  user)
    UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
    SYSTEMCTL=(systemctl --user)
    ;;
  *)
    echo "invalid scope: $SCOPE" >&2
    exit 1
    ;;
esac

if [ -z "$ROOT" ] || [ ! -d "$ROOT/pi" ]; then
  echo "invalid watch-tiles root: $ROOT" >&2
  exit 1
fi

UNITS="watch-tiles-sync.service watch-tiles-sync.timer watch-tiles-health.service watch-tiles-health.timer"

if [ "$ACTION" = "uninstall" ]; then
  "${SYSTEMCTL[@]}" disable --now watch-tiles-sync.timer watch-tiles-health.timer >/dev/null 2>&1 || true
  for unit in $UNITS; do
    rm -f "$UNIT_DIR/$unit"
  done
  "${SYSTEMCTL[@]}" daemon-reload
  echo "removed watch tiles sync units"
  exit 0
fi

if [ -z "$MANIFEST_URL" ]; then
  echo "--manifest-url is required" >&2
  exit 1
fi
if [ -z "$SERVICE_USER" ]; then
  echo "service user is empty" >&2
  exit 1
fi

escaped_url="$(printf '%s' "$MANIFEST_URL" | sed 's/[&#]/\\&/g')"
escaped_webhook="$(printf '%s' "$WEBHOOK" | sed 's/[&#]/\\&/g')"
mkdir -p "$ROOT/runtime/watch-tiles/versions" "$UNIT_DIR"
if [ "$SCOPE" = "system" ]; then
  chown -R "$SERVICE_USER:$SERVICE_USER" "$ROOT/runtime"
fi

for unit in $UNITS; do
  source_file="$ROOT/pi/deploy/$unit"
  if [ ! -f "$source_file" ]; then
    echo "missing unit source: $source_file" >&2
    exit 1
  fi
  case "$unit" in
    *.service)
      if [ "$SCOPE" = "user" ]; then
        sed \
          -e "/^User=/d" \
          -e "s#/home/archlinux/ROADASSISTAPP_BE/infra/watch-tiles#$ROOT#g" \
          -e "s#/home/archlinux/roadassist-watch-tiles#$ROOT#g" \
          -e "s#__MANIFEST_URL__#$escaped_url#g" \
          -e "s#__WEBHOOK__#$escaped_webhook#g" \
          "$source_file" > "$UNIT_DIR/$unit"
      else
        sed \
          -e "s#/home/archlinux/ROADASSISTAPP_BE/infra/watch-tiles#$ROOT#g" \
          -e "s#^User=.*#User=$SERVICE_USER#" \
          -e "s#/home/archlinux/roadassist-watch-tiles#$ROOT#g" \
          -e "s#__MANIFEST_URL__#$escaped_url#g" \
          -e "s#__WEBHOOK__#$escaped_webhook#g" \
          "$source_file" > "$UNIT_DIR/$unit"
      fi
      ;;
    *)
      sed \
        -e "s#/home/archlinux/ROADASSISTAPP_BE/infra/watch-tiles#$ROOT#g" \
        "$source_file" > "$UNIT_DIR/$unit"
      ;;
  esac
done

"${SYSTEMCTL[@]}" daemon-reload
"${SYSTEMCTL[@]}" enable --now watch-tiles-sync.timer watch-tiles-health.timer
"${SYSTEMCTL[@]}" --no-pager status watch-tiles-sync.timer watch-tiles-health.timer
