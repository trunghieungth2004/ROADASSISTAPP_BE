#!/usr/bin/env bash
set -euo pipefail

ENV_FILE=/etc/roadassist-agent.env
read_env() {
  [ -f "$ENV_FILE" ] || return 0
  sed -n "s/^$1=//p" "$ENV_FILE" | tail -n 1
}

BACKEND_URL="${BACKEND_URL:-$(read_env BACKEND_URL)}"
NODE_ID="${NODE_ID:-$(read_env NODE_ID)}"
NODE_ID="${NODE_ID:-dev-radio}"
NODE_LABEL="${NODE_LABEL:-$(read_env NODE_LABEL)}"
NODE_LABEL="${NODE_LABEL:-Dev radio host}"
NODE_HOSTING="${NODE_HOSTING:-$(read_env NODE_HOSTING)}"
NODE_HOSTING="${NODE_HOSTING:-LOCAL_DEV}"
NODE_SECRET="${NODE_SECRET:-$(read_env NODE_SECRET)}"
RADIO_CONTROL_SECRET="${RADIO_CONTROL_SECRET:-$(read_env RADIO_CONTROL_SECRET)}"
COMPOSE_DIR="${COMPOSE_DIR:-$(read_env COMPOSE_DIR)}"
COMPOSE_FILE="${COMPOSE_FILE:-$(read_env COMPOSE_FILE)}"
COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.yml}"
RADIO_ENGINE_ID="${RADIO_ENGINE_ID:-$(read_env RADIO_ENGINE_ID)}"
RADIO_ENGINE_ID="${RADIO_ENGINE_ID:-radio-dev}"
RADIO_SERVICE="${RADIO_SERVICE:-$(read_env RADIO_SERVICE)}"
RADIO_SERVICE="${RADIO_SERVICE:-radio}"
RADIO_MODEL="${RADIO_MODEL:-$(read_env RADIO_MODEL)}"
RADIO_MODEL="${RADIO_MODEL:-vinai/PhoWhisper-small}"
ENABLE_VALHALLA="${ENABLE_VALHALLA:-$(read_env ENABLE_VALHALLA)}"
ENABLE_VALHALLA="${ENABLE_VALHALLA:-0}"
VALHALLA_ENGINE_ID="${VALHALLA_ENGINE_ID:-$(read_env VALHALLA_ENGINE_ID)}"
VALHALLA_ENGINE_ID="${VALHALLA_ENGINE_ID:-routing-pi}"
VALHALLA_SERVICE="${VALHALLA_SERVICE:-$(read_env VALHALLA_SERVICE)}"
VALHALLA_SERVICE="${VALHALLA_SERVICE:-valhalla}"

if [ "$(id -u)" -ne 0 ]; then
  echo "run as root (sudo)" >&2
  exit 1
fi
if [ -z "$BACKEND_URL" ] || [ -z "$COMPOSE_DIR" ]; then
  echo "BACKEND_URL and COMPOSE_DIR are required" >&2
  exit 1
fi
if [ ! -f "$COMPOSE_DIR/$COMPOSE_FILE" ]; then
  echo "compose file not found: $COMPOSE_DIR/$COMPOSE_FILE" >&2
  exit 1
fi
if [ -z "$NODE_SECRET" ]; then
  NODE_SECRET="$(openssl rand -hex 32)"
fi
if [ -z "$RADIO_CONTROL_SECRET" ] && [ -n "$COMPOSE_DIR" ] && [ -f "$COMPOSE_DIR/.env" ]; then
  RADIO_CONTROL_SECRET="$(sed -n 's/^RADIO_CONTROL_SECRET=//p' "$COMPOSE_DIR/.env" | tail -n 1)"
fi
if [ -z "$RADIO_CONTROL_SECRET" ]; then
  RADIO_CONTROL_SECRET="$(openssl rand -hex 32)"
fi

id -u roadassist-agent >/dev/null 2>&1 || \
  useradd --system --create-home --shell /usr/sbin/nologin roadassist-agent
usermod -aG docker roadassist-agent
install -d -m 0755 /opt/roadassist-agent
install -m 0755 "$(dirname "$0")/agent.py" /opt/roadassist-agent/agent.py
RADIO_UID="${RADIO_UID:-${SUDO_UID:-$(stat -c '%u' "$COMPOSE_DIR")}}"
RADIO_GID="${RADIO_GID:-${SUDO_GID:-$(stat -c '%g' "$COMPOSE_DIR")}}"
if [ "$RADIO_UID" = "0" ]; then
  echo "RADIO_UID resolved to root; set RADIO_UID to the radio container user" >&2
  exit 1
fi
if command -v setfacl >/dev/null 2>&1; then
  target="$(readlink -f "$COMPOSE_DIR")"
  while [ "$target" != "/" ]; do
    setfacl -m u:roadassist-agent:x "$target" 2>/dev/null || true
    target="$(dirname "$target")"
  done
else
  echo "setfacl is required; install acl first" >&2
  exit 1
fi
install -d -m 2775 -o "$RADIO_UID" -g roadassist-agent \
  "$COMPOSE_DIR/runtime" "$COMPOSE_DIR/runtime/uploads"
install -d -m 0775 -o "$RADIO_UID" -g "$RADIO_GID" \
  "$COMPOSE_DIR/models"
chown "$RADIO_UID:$RADIO_GID" "$COMPOSE_DIR/$COMPOSE_FILE" \
  "$COMPOSE_DIR/.env" "$COMPOSE_DIR/config/radio.json" 2>/dev/null || true
chgrp roadassist-agent "$COMPOSE_DIR" "$COMPOSE_DIR/$COMPOSE_FILE" \
  "$COMPOSE_DIR/.env" "$COMPOSE_DIR/config/radio.json" 2>/dev/null || true
chmod 0755 "$COMPOSE_DIR"
chmod 640 "$COMPOSE_DIR/$COMPOSE_FILE" "$COMPOSE_DIR/.env" \
  "$COMPOSE_DIR/config/radio.json" 2>/dev/null || true
if grep -q '^RADIO_CONTROL_SECRET=' "$COMPOSE_DIR/.env" 2>/dev/null; then
  sed -i "s|^RADIO_CONTROL_SECRET=.*|RADIO_CONTROL_SECRET=$RADIO_CONTROL_SECRET|" "$COMPOSE_DIR/.env"
else
  printf 'RADIO_CONTROL_SECRET=%s\n' "$RADIO_CONTROL_SECRET" >> "$COMPOSE_DIR/.env"
fi

cat > "$ENV_FILE" <<EOF
BACKEND_URL=$BACKEND_URL
NODE_ID=$NODE_ID
NODE_LABEL=$NODE_LABEL
NODE_HOSTING=$NODE_HOSTING
NODE_SECRET=$NODE_SECRET
RADIO_CONTROL_SECRET=$RADIO_CONTROL_SECRET
RADIO_CONTROL_URL=http://127.0.0.1:8090
COMPOSE_DIR=$COMPOSE_DIR
COMPOSE_FILE=$COMPOSE_FILE
RADIO_ENGINE_ID=$RADIO_ENGINE_ID
RADIO_SERVICE=$RADIO_SERVICE
RADIO_MODEL=$RADIO_MODEL
ENABLE_VALHALLA=$ENABLE_VALHALLA
VALHALLA_ENGINE_ID=$VALHALLA_ENGINE_ID
VALHALLA_SERVICE=$VALHALLA_SERVICE
EOF
chmod 600 "$ENV_FILE"

cat > /etc/systemd/system/roadassist-node-agent.service <<'EOF'
[Unit]
Description=RoadAssist node agent
After=network-online.target docker.service
Wants=network-online.target docker.service

[Service]
Type=simple
User=roadassist-agent
Group=roadassist-agent
SupplementaryGroups=docker
EnvironmentFile=/etc/roadassist-agent.env
ExecStart=/usr/bin/python3 /opt/roadassist-agent/agent.py
Restart=always
RestartSec=5
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full
ProtectHome=false
ReadWritePaths=/opt/roadassist-agent

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable --now roadassist-node-agent
systemctl --no-pager --full status roadassist-node-agent | head -20
echo "node id: $NODE_ID"
echo "node secret stored in /etc/roadassist-agent.env"
