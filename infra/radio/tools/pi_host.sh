#!/usr/bin/env bash
set -euo pipefail

STATE_DIR=/var/lib/roadassist
STATE_FILE="$STATE_DIR/setup-state"
ACTION=""
APP_ROOT=""
ALL=0
USER_NAME="${SUDO_USER:-archlinux}"

fail() {
  echo "[pi-host] $*" >&2
  exit 1
}

require_root() {
  [ "$(id -u)" -eq 0 ] || fail "run as root"
}

state_get() {
  local key="$1"
  [ -f "$STATE_FILE" ] || return 0
  sed -n "s/^${key}=//p" "$STATE_FILE" | tail -n 1
}

state_set() {
  local key="$1"
  local value="$2"
  local tmp
  mkdir -p "$STATE_DIR"
  chmod 700 "$STATE_DIR"
  tmp="$(mktemp)"
  if [ -f "$STATE_FILE" ]; then
    grep -v "^${key}=" "$STATE_FILE" > "$tmp" || true
  fi
  printf '%s=%s\n' "$key" "$value" >> "$tmp"
  install -m 600 "$tmp" "$STATE_FILE"
  rm -f "$tmp"
}

usage() {
  echo "usage: $(basename "$0") install|remove|status [--app-root PATH] [--all]" >&2
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    install|remove|status)
      ACTION="$1"
      ;;
    --app-root)
      shift
      APP_ROOT="${1:-}"
      ;;
    --all)
      ALL=1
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

[ -n "$ACTION" ] || fail "action is required"
if [ -z "$APP_ROOT" ]; then
  APP_ROOT="$(state_get APP_ROOT)"
fi
if [ -z "$APP_ROOT" ]; then
  APP_ROOT="/home/archlinux/roadassist-radio"
fi

install_host() {
  local daemon
  local package
  local -a packages=()
  require_root
  export DEBIAN_FRONTEND=noninteractive
  if ! command -v docker >/dev/null 2>&1; then
    packages+=(docker.io)
  fi
  if ! command -v docker-compose >/dev/null 2>&1; then
    packages+=(docker-compose)
  fi
  if ! command -v setfacl >/dev/null 2>&1; then
    packages+=(acl)
  fi
  if ! command -v curl >/dev/null 2>&1; then
    packages+=(curl)
  fi
  if ! command -v rsync >/dev/null 2>&1; then
    packages+=(rsync)
  fi
  if ! dpkg -s ca-certificates >/dev/null 2>&1; then
    packages+=(ca-certificates)
  fi
  if [ "${#packages[@]}" -gt 0 ]; then
    apt-get update
    apt-get install -y "${packages[@]}"
    for package in "${packages[@]}"; do
      case "$package" in
        docker.io) state_set INSTALLED_DOCKER 1 ;;
        docker-compose) state_set INSTALLED_COMPOSE 1 ;;
        acl) state_set INSTALLED_ACL 1 ;;
      esac
    done
  fi
  systemctl enable --now docker
  if ! docker compose version >/dev/null 2>&1; then
    install -d -m 0755 /usr/local/lib/docker/cli-plugins
    ln -sf /usr/bin/docker-compose /usr/local/lib/docker/cli-plugins/docker-compose
    state_set COMPOSE_PLUGIN_CREATED 1
  fi
  docker compose version >/dev/null 2>&1 || fail "docker compose is unavailable"
  daemon=/etc/docker/daemon.json
  if [ -f "$daemon" ]; then
    if [ -z "$(state_get DOCKER_DAEMON_BACKUP)" ]; then
      cp -a "$daemon" "${daemon}.roadassist.bak"
      state_set DOCKER_DAEMON_BACKUP "${daemon}.roadassist.bak"
    fi
  else
    state_set DOCKER_DAEMON_CREATED 1
  fi
  python3 - "$daemon" <<'PY'
import json
import os
import sys

path = sys.argv[1]
data = {}
try:
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
except Exception:
    data = {}
data["log-driver"] = "json-file"
data["log-opts"] = {"max-size": "10m", "max-file": "3"}
os.makedirs(os.path.dirname(path), exist_ok=True)
with open(path, "w", encoding="utf-8") as handle:
    json.dump(data, handle, indent=2)
    handle.write("\n")
PY
  systemctl restart docker
  if ! id -nG "$USER_NAME" | tr ' ' '\n' | grep -qx docker; then
    usermod -aG docker "$USER_NAME"
    state_set DOCKER_GROUP_ADDED 1
  fi
  mkdir -p "$APP_ROOT"
  state_set APP_ROOT "$APP_ROOT"
  echo "[pi-host] docker: $(docker --version)"
  echo "[pi-host] compose: $(docker compose version)"
}

remove_host() {
  local daemon
  local backup
  local running
  require_root
  daemon=/etc/docker/daemon.json
  backup="$(state_get DOCKER_DAEMON_BACKUP)"
  running=""
  if command -v docker >/dev/null 2>&1; then
    running="$(docker ps -a --format '{{.Names}}' 2>/dev/null || true)"
  fi
  if [ "$ALL" -eq 1 ]; then
    if [ -n "$running" ]; then
      echo "[pi-host] other Docker containers exist; keeping Docker packages"
    else
      if [ "$(state_get INSTALLED_DOCKER)" = "1" ]; then
        apt-get purge -y docker.io || true
        rm -rf /var/lib/docker /etc/docker
      fi
      if [ "$(state_get INSTALLED_COMPOSE)" = "1" ]; then
        apt-get purge -y docker-compose || true
      fi
      if [ "$(state_get INSTALLED_DOCKER)" = "1" ] || [ "$(state_get INSTALLED_COMPOSE)" = "1" ]; then
        apt-get autoremove -y || true
        rm -f /usr/local/lib/docker/cli-plugins/docker-compose
        rmdir /usr/local/lib/docker/cli-plugins 2>/dev/null || true
        rmdir /usr/local/lib/docker 2>/dev/null || true
        if getent group docker >/dev/null 2>&1; then
          gpasswd -d "$USER_NAME" docker >/dev/null 2>&1 || true
        fi
      fi
      if [ "$(state_get INSTALLED_ACL)" = "1" ]; then
        apt-get purge -y acl || true
        apt-get autoremove -y || true
      fi
    fi
    rm -rf "$APP_ROOT"
    rm -rf "$STATE_DIR"
    echo "[pi-host] removed RoadAssist resources"
    return 0
  fi
  if [ -n "$backup" ] && [ -f "$backup" ] && [ -d /etc/docker ]; then
    cp -a "$backup" "$daemon"
    rm -f "$backup"
  elif [ "$(state_get DOCKER_DAEMON_CREATED)" = "1" ]; then
    rm -f "$daemon"
  fi
  echo "[pi-host] kept Docker and packages"
}

show_status() {
  echo "[pi-host] app_root=$APP_ROOT"
  if [ -f "$STATE_FILE" ]; then
    sed -n '1,80p' "$STATE_FILE"
  else
    echo "[pi-host] state=missing"
  fi
  if command -v docker >/dev/null 2>&1; then
    docker --version
    docker compose version 2>/dev/null || true
    docker ps -a --format '{{.Names}} {{.Status}}'
  fi
}

case "$ACTION" in
  install)
    install_host
    ;;
  remove)
    remove_host
    ;;
  status)
    show_status
    ;;
  *)
    usage
    exit 1
    ;;
esac
