#!/bin/sh
set -eu

ROOT="$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)"
SERVICE_USER="${SUDO_USER:-$(id -un)}"
MANIFEST_URL="${RADIO_GAZETTEER_MANIFEST_URL:-}"
ACTION=install

usage() {
  echo "usage: $0 --root PATH --manifest-url URL [--user USER] [--uninstall]" >&2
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

UNITS="radio-gazetteer.service radio-gazetteer.timer"

if [ "$ACTION" = "uninstall" ]; then
  systemctl disable --now radio-gazetteer.timer >/dev/null 2>&1 || true
  for unit in $UNITS; do
    rm -f "/etc/systemd/system/$unit"
  done
  systemctl daemon-reload
  echo "removed radio gazetteer sync units"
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
for unit in $UNITS; do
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
        -e "s#__MANIFEST_URL__#$escaped_url#g" \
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
systemctl enable --now radio-gazetteer.timer
systemctl --no-pager status radio-gazetteer.timer
