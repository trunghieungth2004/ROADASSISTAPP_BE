#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

IMAGE="${RADIO_IMAGE:-roadassist-radio:local}"
MODEL="${RADIO_MODEL:-}"
DEVICE="${RADIO_DEVICE:-}"
SSH_TARGET="${RADIO_SSH_TARGET:-}"
REMOTE_DIR="${RADIO_REMOTE_DIR:-~/roadassist-radio}"
RADIO_AGENT="${RADIO_AGENT:-on}"
RADIO_MONITORING="${RADIO_MONITORING:-on}"
RADIO_ALERT_WEBHOOK="${RADIO_ALERT_WEBHOOK:-}"
RADIO_PURGE="${RADIO_PURGE:-off}"
RADIO_CLOUD_ZONE="${RADIO_CLOUD_ZONE:-asia-southeast1-b}"
RADIO_CLOUD_MACHINE="${RADIO_CLOUD_MACHINE:-e2-standard-2}"
RADIO_CLOUD_VM="${RADIO_CLOUD_VM:-roadassist-radio}"
RADIO_CLOUD_DISK="${RADIO_CLOUD_DISK:-roadassist-radio-data}"
RADIO_CLOUD_DISK_SIZE="${RADIO_CLOUD_DISK_SIZE:-100GB}"
RADIO_CLOUD_DISK_TYPE="${RADIO_CLOUD_DISK_TYPE:-pd-balanced}"
RADIO_CLOUD_IMAGE_REPO="${RADIO_CLOUD_IMAGE_REPO:-roadassist}"
RADIO_CLOUD_IMAGE_NAME="${RADIO_CLOUD_IMAGE_NAME:-radio}"
RADIO_CLOUD_DIR="${RADIO_CLOUD_DIR:-/opt/radio}"
RADIO_CLOUD_DATA_MOUNT="${RADIO_CLOUD_DATA_MOUNT:-/data}"
RADIO_CLOUD_BOOT_SIZE="${RADIO_CLOUD_BOOT_SIZE:-50GB}"
RADIO_CLOUD_FIREWALL="${RADIO_CLOUD_FIREWALL:-roadassist-radio-iap-ssh}"
RADIO_CLOUD_TAGS="${RADIO_CLOUD_TAGS:-roadassist-radio}"
RADIO_CLOUD_SERVICE_ACCOUNT="${RADIO_CLOUD_SERVICE_ACCOUNT:-}"
NODE_ID="${RADIO_NODE_ID:-}"
NODE_LABEL="${RADIO_NODE_LABEL:-}"
NODE_HOSTING="${RADIO_NODE_HOSTING:-}"
RADIO_ENGINE_ID="${RADIO_ENGINE_ID:-}"
ENABLE_VALHALLA="${RADIO_AGENT_VALHALLA:-0}"
AGENT_DIR="$(cd "$ROOT/../node-agent" 2>/dev/null && pwd || true)"
MODE="${1:-}"
TMP_ENV="$(mktemp)"
trap 'rm -f "$TMP_ENV"' EXIT

PROJECT="${GCLOUD_PROJECT:-$(node -p "JSON.parse(require('fs').readFileSync('$ROOT/../../.firebaserc','utf8')).projects.default" 2>/dev/null || true)}"
API_URL=""
if [ "$MODE" != "-h" ] && [ "$MODE" != "--help" ] && \
  [ -n "$PROJECT" ] && command -v gcloud >/dev/null 2>&1; then
  API_URL="$(timeout 8 gcloud run services describe api \
    --region="${FUNCTION_REGION:-asia-southeast1}" \
    --project="$PROJECT" --format='value(status.url)' 2>/dev/null || true)"
fi
BACKEND_URL="${BACKEND_URL:-${RADIO_BACKEND_URL:-${API_URL:-https://asia-southeast1-${PROJECT}.cloudfunctions.net/api}}}"
if [ -z "$PROJECT" ] && [ -z "${RADIO_BACKEND_URL:-}" ]; then
  BACKEND_URL=""
fi

usage() {
  echo "usage: $(basename "$0") [-ll | -lc | -cc | -remove | -remove-cloud | -status-cloud | -down | -logs | -h]"
  echo "  -ll    local build on this machine, then host here or on the Pi"
  echo "  -lc    local build, cloud host"
  echo "  -cc    cloud build, cloud host"
  echo "  -remove stop and remove the local stack, image, node agent and monitoring"
  echo "  -remove-cloud remove the cloud VM and, with RADIO_PURGE=on, the data disk"
  echo "  -down  stop the local stack"
  echo "  -logs  follow the local radio logs"
}

fail() {
  echo "[radio] $*" >&2
  exit 1
}

ask_mode() {
  if [ -t 0 ]; then
    echo "Radio mode:"
    echo "  1) LL - build locally, run here or on the Pi"
    echo "  2) LC - local build, cloud host"
    echo "  3) CC - cloud build, cloud host"
    read -rp "Mode [1/2/3, default 1]: " choice || choice=""
    case "${choice:-}" in
      2) MODE=-lc ;;
      3) MODE=-cc ;;
      *) MODE=-ll ;;
    esac
  else
    fail "mode is required (-ll|-lc|-cc)"
  fi
}

ask_model() {
  if [ -z "$MODEL" ]; then
    if [ -t 0 ]; then
      echo "Model:"
      echo "  1) small  (4-8 GB RAM, starter)"
      echo "  2) medium (8-16 GB RAM, better street names)"
      echo "  3) large  (16-32 GB RAM or GPU)"
      read -rp "Model [1/2/3, default 1]: " choice || choice=""
      case "${choice:-}" in
        2) MODEL=medium ;;
        3) MODEL=large ;;
        *) MODEL=small ;;
      esac
    else
      MODEL=small
    fi
  fi
  case "$MODEL" in
    small|medium|large) ;;
    *) fail "invalid RADIO_MODEL='$MODEL' (want small|medium|large)" ;;
  esac
}

ask_device() {
  if [ -z "$DEVICE" ]; then
    if [ -t 0 ]; then
      echo "Device:"
      echo "  1) here (this machine)"
      echo "  2) pi (remote over SSH/Tailscale)"
      read -rp "Device [1/2, default 1]: " choice || choice=""
      case "${choice:-}" in
        2) DEVICE=pi ;;
        *) DEVICE=here ;;
      esac
    else
      DEVICE=here
    fi
  fi
  case "$DEVICE" in
    here|pi) ;;
    *) fail "invalid RADIO_DEVICE='$DEVICE' (want here|pi)" ;;
  esac
}

write_env() {
  local target="$1"
  local model_path
  if [ ! -s "$target" ]; then
    cp .env.example "$target"
  fi
  for entry in \
    "RADIO_EXTRACTOR=rules" \
    "RADIO_EXTRACT_URL=" \
    "RADIO_EXTRACT_SECRET=" \
    "RADIO_EXTRACT_TIMEOUT_SECONDS=30"; do
    key="${entry%%=*}"
    grep -q "^${key}=" "$target" || printf '%s\n' "$entry" >> "$target"
  done
  if grep -q "^ASR_BACKEND=faster-whisper" "$target"; then
    model_path="/models/phowhisper-${MODEL}-ct2"
    if [ ! -d "models/phowhisper-${MODEL}-ct2" ]; then
      echo "[radio] warning: models/phowhisper-${MODEL}-ct2 is missing; run scripts/convert_model.sh ${MODEL}" >&2
    fi
  else
    model_path="vinai/PhoWhisper-${MODEL}"
  fi
  sed -i "s|^ASR_MODEL=.*|ASR_MODEL=${model_path}|" "$target"
  sed -i "s|^RADIO_DRY_RUN=.*|RADIO_DRY_RUN=true|" "$target"
  sed -i "s|^RADIO_PUBLISH_ENABLED=.*|RADIO_PUBLISH_ENABLED=false|" "$target"
}

ensure_config() {
  if [ ! -f config/radio.json ]; then
    printf '{"apiUrl":"","apiSecret":""}\n' > config/radio.json
  fi
}

build_image() {
  if [ "$DEVICE" = "pi" ]; then
    docker buildx version >/dev/null 2>&1 || \
      fail "docker buildx is required for linux/arm64"
    docker buildx build --network=host --platform linux/arm64 --load -t "$IMAGE" .
  else
    docker build --network=host -t "$IMAGE" .
  fi
}

health_local() {
  local attempt
  for attempt in $(seq 1 15); do
    if command -v curl >/dev/null 2>&1; then
      if curl -fsS http://localhost:8090/health 2>/dev/null; then
        return 0
      fi
    else
      if docker compose exec -T radio python -c \
        "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8090/health', timeout=5).read().decode())"; then
        return 0
      fi
    fi
    sleep 2
  done
  fail "radio health check failed"
}

health_remote() {
  local attempt
  for attempt in $(seq 1 15); do
    if ssh "$SSH_TARGET" "curl -fsS http://localhost:8090/health" 2>/dev/null; then
      return 0
    fi
    sleep 2
  done
  fail "radio health check failed on $SSH_TARGET"
}

agent_args() {
  local node="$1"
  local label="$2"
  local hosting="$3"
  local engine="$4"
  local args=(
    "BACKEND_URL=$BACKEND_URL"
    "NODE_ID=$node"
    "NODE_LABEL=$label"
    "NODE_HOSTING=$hosting"
    "COMPOSE_DIR=$COMPOSE_DIR"
    "COMPOSE_FILE=docker-compose.yml"
    "RADIO_ENGINE_ID=$engine"
    "RADIO_SERVICE=radio"
    "RADIO_MODEL=vinai/PhoWhisper-$MODEL"
    "ENABLE_VALHALLA=$ENABLE_VALHALLA"
    "VALHALLA_ENGINE_ID=routing-pi"
    "VALHALLA_SERVICE=valhalla"
  )
  printf '%s\n' "${args[@]}"
}

agent_env_string() {
  local node="$1"
  local label="$2"
  local hosting="$3"
  local engine="$4"
  printf "BACKEND_URL='%s' NODE_ID='%s' NODE_LABEL='%s' NODE_HOSTING='%s' COMPOSE_DIR='%s' COMPOSE_FILE='docker-compose.yml' RADIO_ENGINE_ID='%s' RADIO_SERVICE='radio' RADIO_MODEL='vinai/PhoWhisper-%s' ENABLE_VALHALLA='%s' VALHALLA_ENGINE_ID='routing-pi' VALHALLA_SERVICE='valhalla'" \
    "$BACKEND_URL" "$node" "$label" "$hosting" "$COMPOSE_DIR" "$engine" "$MODEL" "$ENABLE_VALHALLA"
}

remote_compose_dir() {
  local dir="$REMOTE_DIR"
  case "$dir" in
    "~"*)
      local home
      home="$(ssh "$SSH_TARGET" 'printf %s "$HOME"')"
      dir="$home${dir#\~}"
      ;;
  esac
  printf '%s' "$dir"
}

install_agent_here() {
  if [ "$RADIO_AGENT" = "off" ]; then
    echo "[radio] node agent skipped (RADIO_AGENT=off)"
    return 0
  fi
  if [ -z "$AGENT_DIR" ] || [ ! -f "$AGENT_DIR/install.sh" ]; then
    echo "[radio] node agent installer not found; skipping" >&2
    return 0
  fi
  if [ -z "$BACKEND_URL" ]; then
    echo "[radio] BACKEND_URL is empty; skipping node agent" >&2
    return 0
  fi
  COMPOSE_DIR="$ROOT"
  local -a args
  mapfile -t args < <(
    agent_args "${NODE_ID:-node-dev}" "${NODE_LABEL:-Dev radio host}" "${NODE_HOSTING:-LOCAL_DEV}" "${RADIO_ENGINE_ID:-radio-dev}"
  )
  if [ "$(id -u)" -eq 0 ]; then
    env "${args[@]}" bash "$AGENT_DIR/install.sh"
  elif sudo -n true 2>/dev/null; then
    sudo env "${args[@]}" bash "$AGENT_DIR/install.sh"
  else
    echo "[radio] run the node agent installer manually:"
    echo "  sudo env ${args[*]} bash $AGENT_DIR/install.sh"
  fi
}

install_agent_remote() {
  if [ "$RADIO_AGENT" = "off" ]; then
    echo "[radio] node agent skipped (RADIO_AGENT=off)"
    return 0
  fi
  if [ -z "$AGENT_DIR" ] || [ ! -f "$AGENT_DIR/install.sh" ]; then
    echo "[radio] node agent installer not found; skipping" >&2
    return 0
  fi
  if [ -z "$BACKEND_URL" ]; then
    echo "[radio] BACKEND_URL is empty; skipping node agent" >&2
    return 0
  fi
  ssh "$SSH_TARGET" "mkdir -p $REMOTE_DIR/node-agent"
  scp -q "$AGENT_DIR/agent.py" "$SSH_TARGET:$REMOTE_DIR/node-agent/agent.py"
  scp -q "$AGENT_DIR/install.sh" "$SSH_TARGET:$REMOTE_DIR/node-agent/install.sh"
  local remote_compose remote_agent
  remote_compose="$(remote_compose_dir)"
  remote_agent="$remote_compose/node-agent"
  COMPOSE_DIR="$remote_compose"
  local args
  args="$(agent_env_string "${NODE_ID:-node-pi}" "${NODE_LABEL:-Pi radio host}" "${NODE_HOSTING:-LOCAL_PI}" "${RADIO_ENGINE_ID:-radio-pi}")"
  if ssh "$SSH_TARGET" "sudo -n env $args bash '$remote_agent/install.sh'"; then
    echo "[radio] node agent installed on $SSH_TARGET"
  else
    echo "[radio] run the node agent installer on $SSH_TARGET:"
    echo "  sudo env $args bash '$remote_agent/install.sh'"
  fi
}

remove_agent_here() {
  if [ "$RADIO_AGENT" = "off" ]; then
    echo "[radio] node agent skipped (RADIO_AGENT=off)"
    return 0
  fi
  if [ -z "$AGENT_DIR" ] || [ ! -f "$AGENT_DIR/uninstall.sh" ]; then
    echo "[radio] node agent uninstaller not found; skipping" >&2
    return 0
  fi
  if [ "$(id -u)" -eq 0 ]; then
    bash "$AGENT_DIR/uninstall.sh"
  elif sudo -n true 2>/dev/null; then
    sudo bash "$AGENT_DIR/uninstall.sh"
  else
    echo "[radio] run the node agent uninstaller manually:"
    echo "  sudo bash $AGENT_DIR/uninstall.sh"
  fi
}

remove_agent_remote() {
  if [ "$RADIO_AGENT" = "off" ]; then
    echo "[radio] node agent skipped (RADIO_AGENT=off)"
    return 0
  fi
  if [ -z "$AGENT_DIR" ] || [ ! -f "$AGENT_DIR/uninstall.sh" ]; then
    echo "[radio] node agent uninstaller not found; skipping" >&2
    return 0
  fi
  ssh "$SSH_TARGET" "mkdir -p $REMOTE_DIR/node-agent"
  scp -q "$AGENT_DIR/uninstall.sh" "$SSH_TARGET:$REMOTE_DIR/node-agent/uninstall.sh"
  local remote_agent
  remote_agent="$(remote_compose_dir)/node-agent"
  if ssh "$SSH_TARGET" "sudo -n bash '$remote_agent/uninstall.sh'"; then
    echo "[radio] node agent removed from $SSH_TARGET"
  else
    echo "[radio] run the node agent uninstaller on $SSH_TARGET:"
    echo "  sudo bash '$remote_agent/uninstall.sh'"
  fi
}

install_monitoring_here() {
  if [ "$RADIO_MONITORING" = "off" ]; then
    echo "[radio] monitoring skipped (RADIO_MONITORING=off)"
    return 0
  fi
  local user="${SUDO_USER:-$(id -un)}"
  if [ ! -f "$ROOT/tools/install_monitoring.sh" ]; then
    echo "[radio] monitoring installer not found; skipping" >&2
    return 0
  fi
  if [ "$(id -u)" -eq 0 ]; then
    bash "$ROOT/tools/install_monitoring.sh" --root "$ROOT" --user "$user" --webhook "$RADIO_ALERT_WEBHOOK"
  elif sudo -n true 2>/dev/null; then
    sudo bash "$ROOT/tools/install_monitoring.sh" --root "$ROOT" --user "$user" --webhook "$RADIO_ALERT_WEBHOOK"
  else
    echo "[radio] run the monitoring installer manually:"
    echo "  sudo bash $ROOT/tools/install_monitoring.sh --root $ROOT --user $user --webhook '$RADIO_ALERT_WEBHOOK'"
  fi
}

remove_monitoring_here() {
  if [ "$RADIO_MONITORING" = "off" ]; then
    return 0
  fi
  if [ ! -f "$ROOT/tools/install_monitoring.sh" ]; then
    return 0
  fi
  if [ "$(id -u)" -eq 0 ]; then
    bash "$ROOT/tools/install_monitoring.sh" --uninstall >/dev/null 2>&1 || true
  elif sudo -n true 2>/dev/null; then
    sudo bash "$ROOT/tools/install_monitoring.sh" --uninstall >/dev/null 2>&1 || true
  else
    echo "[radio] run the monitoring uninstaller manually:"
    echo "  sudo bash $ROOT/tools/install_monitoring.sh --uninstall"
  fi
}

install_monitoring_remote() {
  if [ "$RADIO_MONITORING" = "off" ]; then
    echo "[radio] monitoring skipped (RADIO_MONITORING=off)"
    return 0
  fi
  local user webhook remote_root
  user="$(ssh "$SSH_TARGET" 'id -un')" || return 1
  remote_root="$(remote_compose_dir)"
  webhook="$(printf '%q' "$RADIO_ALERT_WEBHOOK")"
  if ssh "$SSH_TARGET" "sudo -n bash '$remote_root/tools/install_monitoring.sh' --root '$remote_root' --user '$user' --port 8090 --webhook $webhook"; then
    echo "[radio] monitoring installed on $SSH_TARGET"
  else
    echo "[radio] run the monitoring installer on $SSH_TARGET:"
    echo "  sudo bash $remote_root/tools/install_monitoring.sh --root $remote_root --user $user --webhook $webhook"
  fi
}

remove_monitoring_remote() {
  if [ "$RADIO_MONITORING" = "off" ]; then
    return 0
  fi
  local remote_root
  remote_root="$(remote_compose_dir)"
  ssh "$SSH_TARGET" "sudo -n bash '$remote_root/tools/install_monitoring.sh' --uninstall" >/dev/null 2>&1 || true
}

run_cloud() {
  local build="$1"
  ask_model
  [ -n "$PROJECT" ] || fail "GCLOUD_PROJECT or .firebaserc project is required for cloud mode"
  write_env .env
  ensure_config
  export PROJECT BACKEND_URL
  export RADIO_MODEL="vinai/PhoWhisper-$MODEL"
  export RADIO_MODEL_SHORT="$MODEL"
  export RADIO_CLOUD_BUILD="$build"
  export RADIO_IMAGE_TAG="${RADIO_IMAGE_TAG:-$(date -u +%Y%m%d%H%M%S)}"
  export RADIO_AGENT RADIO_MONITORING RADIO_ALERT_WEBHOOK RADIO_PURGE
  export NODE_ID NODE_LABEL NODE_HOSTING RADIO_ENGINE_ID ENABLE_VALHALLA
  export RADIO_CLOUD_ZONE RADIO_CLOUD_MACHINE RADIO_CLOUD_VM
  export RADIO_CLOUD_DISK RADIO_CLOUD_DISK_SIZE RADIO_CLOUD_DISK_TYPE
  export RADIO_CLOUD_IMAGE_REPO RADIO_CLOUD_IMAGE_NAME
  export RADIO_CLOUD_DIR RADIO_CLOUD_DATA_MOUNT RADIO_CLOUD_BOOT_SIZE
  export RADIO_CLOUD_FIREWALL RADIO_CLOUD_TAGS RADIO_CLOUD_SERVICE_ACCOUNT
  bash "$ROOT/cloud/deploy.sh" deploy
}

remove_cloud() {
  [ -n "$PROJECT" ] || fail "GCLOUD_PROJECT or .firebaserc project is required for cloud mode"
  export PROJECT RADIO_PURGE
  export RADIO_CLOUD_ZONE RADIO_CLOUD_VM RADIO_CLOUD_DISK
  bash "$ROOT/cloud/deploy.sh" remove
}

remove_here() {
  remove_monitoring_here
  remove_agent_here
  docker compose down --remove-orphans >/dev/null 2>&1 || true
  docker rmi "$IMAGE" >/dev/null 2>&1 || true
  if [ "$RADIO_PURGE" = "on" ]; then
    rm -rf runtime/* models/* 2>/dev/null || true
    rm -f .env config/radio.json
    echo "[radio] removed runtime, models, .env and config/radio.json"
  else
    echo "[radio] kept runtime, models, .env and config/radio.json (RADIO_PURGE=on to remove)"
  fi
  echo "[radio] local stack removed"
}

remove_pi() {
  if [ -z "$SSH_TARGET" ]; then
    if [ -t 0 ]; then
      read -rp "SSH target (user@host tailnet name): " SSH_TARGET
    fi
  fi
  [ -n "$SSH_TARGET" ] || fail "RADIO_SSH_TARGET is required for the Pi"
  remove_monitoring_remote
  remove_agent_remote
  ssh "$SSH_TARGET" "cd $REMOTE_DIR && docker compose down --remove-orphans" >/dev/null 2>&1 || true
  ssh "$SSH_TARGET" "docker rmi $IMAGE" >/dev/null 2>&1 || true
  if [ "$RADIO_PURGE" = "on" ]; then
    ssh "$SSH_TARGET" "rm -rf $REMOTE_DIR/runtime/* $REMOTE_DIR/models/* $REMOTE_DIR/.env $REMOTE_DIR/config/radio.json" || true
    echo "[radio] removed remote runtime, models, .env and config/radio.json"
  else
    echo "[radio] kept remote runtime, models, .env and config/radio.json (RADIO_PURGE=on to remove)"
  fi
  echo "[radio] stack removed on $SSH_TARGET"
}

run_here() {
  DEVICE=here
  write_env .env
  ensure_config
  mkdir -p runtime models
  if [ ! -w models ]; then
    echo "[radio] warning: models is not writable; run: sudo chown -R 1000:1000 models" >&2
  fi
  build_image
  docker compose up -d
  health_local
  install_agent_here
  install_monitoring_here
}

run_pi() {
  DEVICE=pi
  if [ -z "$SSH_TARGET" ]; then
    if [ -t 0 ]; then
      read -rp "SSH target (user@host tailnet name): " SSH_TARGET
    fi
  fi
  [ -n "$SSH_TARGET" ] || fail "RADIO_SSH_TARGET is required for the Pi"
  local arch
  arch="$(ssh -o BatchMode=yes -o ConnectTimeout=8 "$SSH_TARGET" uname -m)" || \
    fail "cannot SSH to $SSH_TARGET (check Tailscale SSH and the host name)"
  [ "$arch" = "aarch64" ] || fail "remote is $arch, expected aarch64"
  ssh "$SSH_TARGET" "command -v docker >/dev/null" || \
    fail "docker is missing on $SSH_TARGET; install Docker and the Compose plugin first"
  ssh "$SSH_TARGET" "docker compose version >/dev/null" || \
    fail "docker compose plugin is missing on $SSH_TARGET"
  write_env "$TMP_ENV"
  ensure_config
  build_image
  ssh "$SSH_TARGET" "mkdir -p $REMOTE_DIR/config $REMOTE_DIR/runtime $REMOTE_DIR/models $REMOTE_DIR/tools $REMOTE_DIR/deploy"
  docker save "$IMAGE" | gzip -1 | ssh "$SSH_TARGET" "gunzip | docker load"
  scp -q docker-compose.yml "$SSH_TARGET:$REMOTE_DIR/docker-compose.yml"
  scp -q "$TMP_ENV" "$SSH_TARGET:$REMOTE_DIR/.env"
  scp -q config/radio.json "$SSH_TARGET:$REMOTE_DIR/config/radio.json"
  scp -q config/gate.json config/gate-voh3.json config/gate-vov91.json \
    config/sources.json "$SSH_TARGET:$REMOTE_DIR/config/"
  scp -q tools/healthcheck.py tools/coverage.py tools/audit_daily.py tools/install_monitoring.sh "$SSH_TARGET:$REMOTE_DIR/tools/"
  scp -q deploy/*.service deploy/*.timer "$SSH_TARGET:$REMOTE_DIR/deploy/"
  ssh "$SSH_TARGET" "chmod 600 $REMOTE_DIR/.env $REMOTE_DIR/config/radio.json"
  ssh "$SSH_TARGET" "cd $REMOTE_DIR && docker compose up -d"
  health_remote
  install_agent_remote
  install_monitoring_remote
}

if [ -z "$MODE" ]; then
  ask_mode
fi

case "$MODE" in
  -ll)
    ask_model
    ask_device
    if [ "$DEVICE" = "pi" ]; then
      run_pi
    else
      run_here
    fi
    ;;
  -lc)
    run_cloud local
    ;;
  -cc)
    run_cloud cloud
    ;;
  -remove-cloud)
    remove_cloud
    ;;
  -status-cloud)
    [ -n "$PROJECT" ] || fail "GCLOUD_PROJECT or .firebaserc project is required for cloud mode"
    export PROJECT RADIO_CLOUD_ZONE RADIO_CLOUD_VM
    bash "$ROOT/cloud/deploy.sh" status
    ;;
  -remove)
    ask_device
    if [ "$DEVICE" = "pi" ]; then
      remove_pi
    else
      remove_here
    fi
    ;;
  -down)
    docker compose down
    ;;
  -logs)
    docker compose logs -f radio
    ;;
  -h|--help)
    usage
    ;;
  *)
    usage
    exit 1
    ;;
esac
