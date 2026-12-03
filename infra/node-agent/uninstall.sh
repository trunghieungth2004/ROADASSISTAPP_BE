#!/usr/bin/env bash
set -euo pipefail

SERVICE="roadassist-node-agent"
UNIT="/etc/systemd/system/${SERVICE}.service"
ENV_FILE="/etc/roadassist-agent.env"
AGENT_DIR="/opt/roadassist-agent"
REMOVE_USER="${REMOVE_USER:-off}"
DEREGISTER="${DEREGISTER:-on}"

if [ "$(id -u)" -ne 0 ]; then
  echo "run as root (sudo)" >&2
  exit 1
fi

NODE_ID="${NODE_ID:-}"
NODE_SECRET="${NODE_SECRET:-}"
BACKEND_URL="${BACKEND_URL:-}"
if [ -f "$ENV_FILE" ]; then
  [ -n "$NODE_ID" ] || NODE_ID="$(sed -n 's/^NODE_ID=//p' "$ENV_FILE" | head -1)"
  [ -n "$NODE_SECRET" ] || NODE_SECRET="$(sed -n 's/^NODE_SECRET=//p' "$ENV_FILE" | head -1)"
  [ -n "$BACKEND_URL" ] || BACKEND_URL="$(sed -n 's/^BACKEND_URL=//p' "$ENV_FILE" | head -1)"
fi

if systemctl list-unit-files "${SERVICE}.service" >/dev/null 2>&1; then
  systemctl disable --now "$SERVICE" >/dev/null 2>&1 || true
fi

if [ "$DEREGISTER" = "on" ] && [ -n "$NODE_ID" ] && [ -n "$NODE_SECRET" ] && [ -n "$BACKEND_URL" ]; then
  body="$(printf '{"nodeId":"%s","secret":"%s"}' "$NODE_ID" "$NODE_SECRET")"
  if curl -fsS --max-time 20 -X POST \
    -H "Content-Type: application/json" \
    --data "$body" "${BACKEND_URL%/}/nodes/deregister" >/dev/null; then
    echo "[agent] node deregistered: $NODE_ID"
  else
    echo "[agent] node deregistration pending; revoke $NODE_ID in Admin > Engines" >&2
  fi
else
  echo "[agent] node deregistration skipped"
fi

rm -f "$UNIT"
rm -f "$ENV_FILE"
rm -rf "$AGENT_DIR"
systemctl daemon-reload >/dev/null 2>&1 || true

if [ "$REMOVE_USER" = "on" ] && id -u roadassist-agent >/dev/null 2>&1; then
  userdel roadassist-agent >/dev/null 2>&1 || true
fi

echo "[agent] removed ${SERVICE}"
if [ -n "$NODE_ID" ]; then
  echo "[agent] node id was: $NODE_ID"
fi
