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
RADIO_PURGE="${RADIO_PURGE:-}"
RADIO_FAN_CURVE="${RADIO_FAN_CURVE:-on}"
RADIO_ASR_CPU_THREADS="${RADIO_ASR_CPU_THREADS:-4}"
RADIO_PI_SEGMENT_SECONDS="${RADIO_PI_SEGMENT_SECONDS:-60}"
RADIO_INSTALL_TORCH="${RADIO_INSTALL_TORCH:-0}"
RADIO_KWS_ENABLED="${RADIO_KWS_ENABLED:-off}"
RADIO_KWS_IMAGE="${RADIO_KWS_IMAGE:-roadassist-coral-kws:local}"
RADIO_SOURCE="${RADIO_SOURCE:-}"
RADIO_SEGMENT_SECONDS="${RADIO_SEGMENT_SECONDS:-}"
RADIO_MULTI_NODE="${RADIO_MULTI_NODE:-off}"
RADIO_LIVE="${RADIO_LIVE:-off}"
RADIO_PI_HOST_INSTALL="${RADIO_PI_HOST_INSTALL:-auto}"
RADIO_CORAL_MONITOR="${RADIO_CORAL_MONITOR:-off}"
RADIO_MUSIC_GATE="${RADIO_MUSIC_GATE:-on}"
RADIO_MUSIC_MODE="${RADIO_MUSIC_MODE:-skip}"
RADIO_SUDO_NOPASSWD="${RADIO_SUDO_NOPASSWD:-0}"
RADIO_CLEANUP_DRY_RUN="${RADIO_CLEANUP_DRY_RUN:-0}"
RADIO_HARDEN_SSH="${RADIO_HARDEN_SSH:-off}"
RADIO_GAZETTEER_SYNC="${RADIO_GAZETTEER_SYNC:-off}"
RADIO_GAZETTEER_BUCKET="${RADIO_GAZETTEER_BUCKET:-}"
RADIO_GAZETTEER_PREFIX="${RADIO_GAZETTEER_PREFIX:-gazetteer}"
RADIO_GAZETTEER_MANIFEST_URL="${RADIO_GAZETTEER_MANIFEST_URL:-}"
RADIO_GAZETTEER_DRY_RUN="${RADIO_GAZETTEER_DRY_RUN:-0}"
RADIO_GAZETTEER_LOCATION="${RADIO_GAZETTEER_LOCATION:-asia-southeast1}"
RADIO_GAZETTEER_REPO="${RADIO_GAZETTEER_REPO:-roadassist}"
RADIO_GAZETTEER_CRON="${RADIO_GAZETTEER_CRON:-30 0 * * 0}"
RADIO_GAZETTEER_TIMEZONE="${RADIO_GAZETTEER_TIMEZONE:-Asia/Ho_Chi_Minh}"
RADIO_GAZETTEER_OSM_URL="${RADIO_GAZETTEER_OSM_URL:-https://download.geofabrik.de/asia/vietnam-latest.osm.pbf}"
RADIO_GAZETTEER_JOB="${RADIO_GAZETTEER_JOB:-radio-gazetteer-refresh}"
RADIO_GAZETTEER_SCHEDULER="${RADIO_GAZETTEER_SCHEDULER:-radio-gazetteer-refresh}"
RADIO_GAZETTEER_SA="${RADIO_GAZETTEER_SA:-}"
RADIO_SSH_KEY="${RADIO_SSH_KEY:-$HOME/.ssh/roadassist_pi}"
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
TMP_DIR="$(mktemp -d)"
trap 'rm -f "$TMP_ENV"; rm -rf "$TMP_DIR"' EXIT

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
  echo "usage: $(basename "$0") [-ll | -cutover | -multi | -fan | -fan-off | -lc | -cc | -gazetteer | -gazetteer-build | -gazetteer-status | -gazetteer-remove | -remove | -remove-cloud | -status-cloud | -down | -logs | -h]"
  echo "  -ll    build locally, then host here or prepare the Pi"
  echo "  -cutover switch a prepared Pi live and stop the local radio"
  echo "  -multi prepare and start the Pi live alongside the local radio"
  echo "  -gazetteer set up the weekly cloud gazetteer build"
  echo "  -gazetteer-build run the cloud gazetteer build now"
  echo "  -gazetteer-status show the cloud gazetteer job and manifest"
  echo "  -gazetteer-remove remove the cloud gazetteer job and scheduler"
  echo "  -fan   apply the Pi fan curve and reboot"
  echo "  -fan-off restore the default Pi fan curve and reboot"
  echo "  -lc    local build, cloud host"
  echo "  -cc    cloud build, cloud host"
  echo "  -remove stop and remove the local stack or prompt to remove all Pi resources"
  echo "  -remove-cloud remove the cloud VM and, with RADIO_PURGE=on, the data disk"
  echo "  -down  stop the local stack"
  echo "  -logs  follow the local radio logs"
}

fail() {
  echo "[radio] $*" >&2
  exit 1
}

ask_ssh_target() {
  if [ -z "$SSH_TARGET" ]; then
    if [ -t 0 ]; then
      read -rp "SSH target (user@host tailnet name): " SSH_TARGET
    fi
  fi
  [ -n "$SSH_TARGET" ] || fail "RADIO_SSH_TARGET is required for the Pi"
}

ssh_pi() {
  ssh -i "$RADIO_SSH_KEY" -o BatchMode=yes -o ConnectTimeout=10 "$SSH_TARGET" "$@"
}

scp_pi() {
  scp -q -i "$RADIO_SSH_KEY" -o BatchMode=yes "$@"
}

rsync_pi() {
  rsync -az -e "ssh -i $RADIO_SSH_KEY -o BatchMode=yes" "$@"
}

ensure_ssh_key() {
  if [ ! -f "$RADIO_SSH_KEY" ]; then
    mkdir -p "$(dirname "$RADIO_SSH_KEY")"
    chmod 700 "$(dirname "$RADIO_SSH_KEY")"
    ssh-keygen -q -t ed25519 -N "" -f "$RADIO_SSH_KEY" -C roadassist-radio
  fi
}

ensure_ssh_access() {
  ensure_ssh_key
  if ssh_pi true >/dev/null 2>&1; then
    return 0
  fi
  echo "[radio] installing SSH key on $SSH_TARGET"
  ssh-copy-id -o StrictHostKeyChecking=accept-new -i "$RADIO_SSH_KEY.pub" "$SSH_TARGET"
  ssh_pi true >/dev/null 2>&1 || fail "SSH key setup failed for $SSH_TARGET"
}

remote_sudo_cmd() {
  local cmd="$1"
  local quoted
  quoted="$(printf '%q' "$cmd")"
  if [ "$RADIO_SUDO_NOPASSWD" = "1" ]; then
    ssh_pi "sudo -n bash -lc $quoted"
  else
    ssh -tt -i "$RADIO_SSH_KEY" -o BatchMode=yes -o ConnectTimeout=10 "$SSH_TARGET" "sudo bash -lc $quoted"
  fi
}

wait_for_ssh() {
  local attempt
  for attempt in $(seq 1 80); do
    if ssh_pi true >/dev/null 2>&1; then
      return 0
    fi
    sleep 3
  done
  fail "SSH did not return on $SSH_TARGET"
}

reboot_pi() {
  remote_sudo_cmd "systemctl reboot" || true
  wait_for_ssh
}

set_env_value() {
  local file="$1"
  local key="$2"
  local value="$3"
  if grep -q "^${key}=" "$file"; then
    sed -i "s|^${key}=.*|${key}=${value}|" "$file"
  else
    printf '%s=%s\n' "$key" "$value" >> "$file"
  fi
}

confirm_remove_all() {
  local scope="$1"
  if [ "$RADIO_PURGE" = "on" ]; then
    return 0
  fi
  if [ "$RADIO_PURGE" = "off" ]; then
    return 0
  fi
  if [ ! -t 0 ]; then
    fail "set RADIO_PURGE=on to remove all resources or RADIO_PURGE=off for a partial cleanup"
  fi
  echo "[radio] $scope"
  read -rp "Remove ALL RoadAssist resources? [y/N]: " answer || answer=""
  case "$answer" in
    y|Y|yes|YES)
      RADIO_PURGE=on
      ;;
    *)
      echo "[radio] cleanup cancelled"
      exit 0
      ;;
  esac
}

health_remote_live() {
  local attempt
  local output
  for attempt in $(seq 1 30); do
    if output="$(ssh_pi "curl -fsS http://127.0.0.1:8090/health" 2>/dev/null)"; then
      if printf '%s' "$output" | python3 -c '
import json
import sys
data = json.load(sys.stdin)
assert data.get("dry_run") is False, "dry_run"
assert data.get("publish_enabled") is True, "publish_enabled"
assert data.get("worker_running") is True, "worker_running"
assert data.get("capture_running") is True, "capture_running"
print("live")
'; then
        return 0
      fi
    fi
    sleep 2
  done
  fail "Pi radio is not live on $SSH_TARGET"
}

ask_mode() {
  if [ -t 0 ]; then
    echo "Radio mode:"
    echo "  1) LL - run here or prepare the Pi"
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
  RADIO_SOURCE="${RADIO_SOURCE:-all}"
  RADIO_SEGMENT_SECONDS="${RADIO_SEGMENT_SECONDS:-30}"
  for entry in \
    "RADIO_EXTRACTOR=rules" \
    "RADIO_EXTRACT_URL=" \
    "RADIO_EXTRACT_SECRET=" \
    "RADIO_EXTRACT_TIMEOUT_SECONDS=30"; do
    key="${entry%%=*}"
    grep -q "^${key}=" "$target" || printf '%s\n' "$entry" >> "$target"
  done
  local backend
  backend="$(sed -n 's/^ASR_BACKEND=//p' "$target" | tail -1)"
  case "$backend" in
    sherpa)
      model_path="/models/zipformer-vi-70k-int8"
      ;;
    faster-whisper)
      local model="${MODEL:-small}"
      model_path="/models/phowhisper-${model}-ct2"
      if [ ! -d "models/phowhisper-${model}-ct2" ]; then
        echo "[radio] warning: models/phowhisper-${model}-ct2 is missing; run scripts/convert_model.sh ${model}" >&2
      fi
      ;;
    *)
      model_path="vinai/PhoWhisper-${MODEL:-small}"
      ;;
  esac
  sed -i "s|^ASR_MODEL=.*|ASR_MODEL=${model_path}|" "$target"
  if [ "${RADIO_LIVE:-off}" = "on" ]; then
    sed -i "s|^RADIO_DRY_RUN=.*|RADIO_DRY_RUN=false|" "$target"
    sed -i "s|^RADIO_PUBLISH_ENABLED=.*|RADIO_PUBLISH_ENABLED=true|" "$target"
  else
    sed -i "s|^RADIO_DRY_RUN=.*|RADIO_DRY_RUN=true|" "$target"
    sed -i "s|^RADIO_PUBLISH_ENABLED=.*|RADIO_PUBLISH_ENABLED=false|" "$target"
  fi
  set_env_value "$target" RADIO_SOURCE "$RADIO_SOURCE"
  set_env_value "$target" RADIO_SEGMENT_SECONDS "$RADIO_SEGMENT_SECONDS"
  set_env_value "$target" RADIO_HOST_PLATFORM "${RADIO_HOST_PLATFORM:-local}"
  set_env_value "$target" RADIO_MUSIC_MODE "${RADIO_MUSIC_MODE:-skip}"
  set_env_value "$target" RADIO_MUSIC_INTERVAL "${RADIO_MUSIC_INTERVAL:-1}"
  set_env_value "$target" RADIO_MAX_PUBLISH_PER_HOUR "${RADIO_MAX_PUBLISH_PER_HOUR:-0}"
  set_env_value "$target" RADIO_JOB_CLAIM_GRACE_SECONDS "${RADIO_JOB_CLAIM_GRACE_SECONDS:-8}"
  set_env_value "$target" RADIO_MUSIC_HEALTH_URL "${RADIO_MUSIC_HEALTH_URL:-}"
  set_env_value "$target" RADIO_NODE_ID "${NODE_ID:-}"
  set_env_value "$target" RADIO_ENGINE_ID "${RADIO_ENGINE_ID:-}"
  set_env_value "$target" RADIO_GAZETTEER_PATH "$(gazetteer_path)"
  set_env_value "$target" RADIO_GAZETTEER_MANIFEST_URL "$(gazetteer_manifest_url)"
}

ensure_sources_full() {
  if [ ! -f config/sources.full.json ]; then
    [ -f config/sources.json ] || fail "missing config/sources.json"
    cp config/sources.json config/sources.full.json
    chmod 600 config/sources.full.json
    echo "[radio] saved full source list to config/sources.full.json"
  fi
}

write_sources() {
  local selection="$1"
  local target="$2"
  ensure_sources_full
  python3 - "$ROOT/config/sources.full.json" "$target" "$selection" <<'PY'
import json
import sys

source_path, target_path, selection = sys.argv[1:4]
with open(source_path, encoding="utf-8") as handle:
    data = json.load(handle)
wanted = {
    value.strip()
    for value in selection.split(",")
    if value.strip()
}
sources = data.get("sources", [])
if wanted and "all" not in wanted:
    sources = [item for item in sources if item.get("id") in wanted]
if not sources:
    raise SystemExit(f"no sources matched '{selection}'")
with open(target_path, "w", encoding="utf-8") as handle:
    json.dump({"sources": sources}, handle, ensure_ascii=False, indent=2)
    handle.write("\n")
PY
  chmod 600 "$target" 2>/dev/null || true
}

ensure_config() {
  if [ ! -f config/radio.json ]; then
    printf '{"apiUrl":"","apiSecret":""}\n' > config/radio.json
  fi
}

build_image() {
  docker build --network=host \
    --build-arg INSTALL_TORCH="$RADIO_INSTALL_TORCH" \
    -t "$IMAGE" .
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
    if ssh_pi "curl -fsS http://localhost:8090/health" 2>/dev/null; then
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
    "RADIO_MODEL=zipformer-vi-70k-int8"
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
  printf "BACKEND_URL='%s' NODE_ID='%s' NODE_LABEL='%s' NODE_HOSTING='%s' COMPOSE_DIR='%s' COMPOSE_FILE='docker-compose.yml' RADIO_ENGINE_ID='%s' RADIO_SERVICE='radio' RADIO_MODEL='zipformer-vi-30m-int8' ENABLE_VALHALLA='%s' VALHALLA_ENGINE_ID='routing-pi' VALHALLA_SERVICE='valhalla'" \
    "$BACKEND_URL" "$node" "$label" "$hosting" "$COMPOSE_DIR" "$engine" "$ENABLE_VALHALLA"
}

remote_compose_dir() {
  local dir="$REMOTE_DIR"
  case "$dir" in
    "~"*)
      local home
      home="$(ssh_pi 'printf %s "$HOME"')"
      dir="$home${dir#\~}"
      ;;
  esac
  printf '%s' "$dir"
}

gazetteer_bucket() {
  if [ -n "$RADIO_GAZETTEER_BUCKET" ]; then
    printf '%s' "$RADIO_GAZETTEER_BUCKET"
    return 0
  fi
  if [ -n "$PROJECT" ]; then
    printf '%s-radio-gazetteer' "$PROJECT"
  fi
}

gazetteer_manifest_url() {
  if [ -n "$RADIO_GAZETTEER_MANIFEST_URL" ]; then
    printf '%s' "$RADIO_GAZETTEER_MANIFEST_URL"
    return 0
  fi
  local bucket
  bucket="$(gazetteer_bucket)"
  if [ -n "$bucket" ]; then
    printf 'https://storage.googleapis.com/%s/%s/current/manifest.json' \
      "$bucket" "$RADIO_GAZETTEER_PREFIX"
  fi
}

gazetteer_path() {
  if [ "$RADIO_GAZETTEER_SYNC" = "on" ]; then
    printf '/data/gazetteer/current/hcmc_gazetteer.sqlite'
  else
    printf '/app/data/hcmc_gazetteer.sqlite'
  fi
}

seed_gazetteer_here() {
  local root="$1"
  local user="$2"
  if [ ! -f "$root/tools/gazetteer_sync.py" ]; then
    return 0
  fi
  if [ "$(id -u)" -eq 0 ]; then
    sudo -u "$user" python3 "$root/tools/gazetteer_sync.py" \
      --root "$root" --seed-only >/dev/null
  else
    python3 "$root/tools/gazetteer_sync.py" \
      --root "$root" --seed-only >/dev/null
  fi
}

install_gazetteer_sync_here() {
  if [ "$RADIO_GAZETTEER_SYNC" != "on" ]; then
    echo "[radio] gazetteer sync skipped (RADIO_GAZETTEER_SYNC=off)"
    return 0
  fi
  local manifest_url user
  manifest_url="$(gazetteer_manifest_url)"
  [ -n "$manifest_url" ] || fail "RADIO_GAZETTEER_MANIFEST_URL or a project bucket is required for gazetteer sync"
  user="${SUDO_USER:-$(id -un)}"
  seed_gazetteer_here "$ROOT" "$user" || true
  if [ "$(id -u)" -eq 0 ]; then
    bash "$ROOT/tools/install_gazetteer_sync.sh" \
      --root "$ROOT" --user "$user" --manifest-url "$manifest_url"
  elif sudo -n true 2>/dev/null; then
    sudo bash "$ROOT/tools/install_gazetteer_sync.sh" \
      --root "$ROOT" --user "$user" --manifest-url "$manifest_url"
  else
    echo "[radio] run the gazetteer sync installer manually:"
    echo "  sudo bash $ROOT/tools/install_gazetteer_sync.sh --root $ROOT --user $user --manifest-url '$manifest_url'"
  fi
}

install_gazetteer_sync_remote() {
  if [ "$RADIO_GAZETTEER_SYNC" != "on" ]; then
    echo "[radio] gazetteer sync skipped (RADIO_GAZETTEER_SYNC=off)"
    return 0
  fi
  local manifest_url remote_root user
  manifest_url="$(gazetteer_manifest_url)"
  [ -n "$manifest_url" ] || fail "RADIO_GAZETTEER_MANIFEST_URL or a project bucket is required for gazetteer sync"
  remote_root="$(remote_compose_dir)"
  user="$(ssh_pi 'id -un')" || return 1
  ssh_pi "python3 '$remote_root/tools/gazetteer_sync.py' --root '$remote_root' --seed-only" >/dev/null 2>&1 || true
  if remote_sudo_cmd "bash '$remote_root/tools/install_gazetteer_sync.sh' --root '$remote_root' --user '$user' --manifest-url '$manifest_url'"; then
    echo "[radio] gazetteer sync installed on $SSH_TARGET"
  else
    echo "[radio] run the gazetteer sync installer on $SSH_TARGET:"
    echo "  sudo bash $remote_root/tools/install_gazetteer_sync.sh --root $remote_root --user $user --manifest-url '$manifest_url'"
  fi
}

remove_gazetteer_sync_here() {
  if [ ! -f "$ROOT/tools/install_gazetteer_sync.sh" ]; then
    return 0
  fi
  if [ "$(id -u)" -eq 0 ]; then
    bash "$ROOT/tools/install_gazetteer_sync.sh" --uninstall >/dev/null 2>&1 || true
  elif sudo -n true 2>/dev/null; then
    sudo bash "$ROOT/tools/install_gazetteer_sync.sh" --uninstall >/dev/null 2>&1 || true
  fi
}

remove_gazetteer_sync_remote() {
  local remote_root
  remote_root="$(remote_compose_dir)"
  remote_sudo_cmd "bash '$remote_root/tools/install_gazetteer_sync.sh' --uninstall" >/dev/null 2>&1 || true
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
  if ! ssh_pi "sudo -n true" >/dev/null 2>&1; then
    echo "[radio] Pi sudo needs a password; skipping node agent install. Re-run with sudo or RADIO_AGENT=off." >&2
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
  local remote_compose remote_agent
  remote_compose="$(remote_compose_dir)"
  remote_agent="$remote_compose/node-agent"
  ssh_pi "mkdir -p '$remote_agent'"
  scp_pi "$AGENT_DIR/agent.py" "$SSH_TARGET:$remote_agent/agent.py"
  scp_pi "$AGENT_DIR/install.sh" "$SSH_TARGET:$remote_agent/install.sh"
  COMPOSE_DIR="$remote_compose"
  local args
  args="$(agent_env_string "${NODE_ID:-node-pi}" "${NODE_LABEL:-Pi radio host}" "${NODE_HOSTING:-LOCAL_PI}" "${RADIO_ENGINE_ID:-radio-pi}")"
  if remote_sudo_cmd "env $args bash '$remote_agent/install.sh'"; then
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
  local remote_compose remote_agent
  remote_compose="$(remote_compose_dir)"
  remote_agent="$remote_compose/node-agent"
  ssh_pi "mkdir -p '$remote_agent'"
  scp_pi "$AGENT_DIR/uninstall.sh" "$SSH_TARGET:$remote_agent/uninstall.sh"
  if remote_sudo_cmd "env REMOVE_USER=on bash '$remote_agent/uninstall.sh'"; then
    echo "[radio] node agent removed from $SSH_TARGET"
  else
    echo "[radio] run the node agent uninstaller on $SSH_TARGET:"
    echo "  sudo env REMOVE_USER=on bash '$remote_agent/uninstall.sh'"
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
  if ! ssh_pi "sudo -n true" >/dev/null 2>&1; then
    echo "[radio] Pi sudo needs a password; skipping monitoring install. Re-run with sudo or RADIO_MONITORING=off." >&2
    return 0
  fi
  local user webhook remote_root
  user="$(ssh_pi 'id -un')" || return 1
  remote_root="$(remote_compose_dir)"
  webhook="$(printf '%q' "$RADIO_ALERT_WEBHOOK")"
  if remote_sudo_cmd "bash '$remote_root/tools/install_monitoring.sh' --root '$remote_root' --user '$user' --port 8090 --webhook $webhook"; then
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
  remote_sudo_cmd "bash '$remote_root/tools/install_monitoring.sh' --uninstall" >/dev/null 2>&1 || true
}

run_cloud() {
  local build="$1"
  [ -n "$PROJECT" ] || fail "GCLOUD_PROJECT or .firebaserc project is required for cloud mode"
  RADIO_PURGE="${RADIO_PURGE:-off}"
  write_env .env
  ensure_config
  export PROJECT BACKEND_URL
  export RADIO_MODEL="zipformer-vi-70k-int8"
  export RADIO_MODEL_SHORT="zipformer-68m"
  export RADIO_CLOUD_BUILD="$build"
  export RADIO_IMAGE_TAG="${RADIO_IMAGE_TAG:-$(date -u +%Y%m%d%H%M%S)}"
  export RADIO_AGENT RADIO_MONITORING RADIO_ALERT_WEBHOOK RADIO_PURGE
  export NODE_ID NODE_LABEL NODE_HOSTING RADIO_ENGINE_ID ENABLE_VALHALLA
  export RADIO_CLOUD_ZONE RADIO_CLOUD_MACHINE RADIO_CLOUD_VM
  export RADIO_CLOUD_DISK RADIO_CLOUD_DISK_SIZE RADIO_CLOUD_DISK_TYPE
  export RADIO_CLOUD_IMAGE_REPO RADIO_CLOUD_IMAGE_NAME
  export RADIO_CLOUD_DIR RADIO_CLOUD_DATA_MOUNT RADIO_CLOUD_BOOT_SIZE
  export RADIO_CLOUD_FIREWALL RADIO_CLOUD_TAGS RADIO_CLOUD_SERVICE_ACCOUNT
  RADIO_GAZETTEER_BUCKET="$(gazetteer_bucket)"
  RADIO_GAZETTEER_MANIFEST_URL="$(gazetteer_manifest_url)"
  export RADIO_GAZETTEER_SYNC RADIO_GAZETTEER_BUCKET
  export RADIO_GAZETTEER_PREFIX RADIO_GAZETTEER_MANIFEST_URL
  bash "$ROOT/cloud/deploy.sh" deploy
}

remove_cloud() {
  [ -n "$PROJECT" ] || fail "GCLOUD_PROJECT or .firebaserc project is required for cloud mode"
  RADIO_PURGE="${RADIO_PURGE:-off}"
  export PROJECT RADIO_PURGE
  export RADIO_CLOUD_ZONE RADIO_CLOUD_VM RADIO_CLOUD_DISK
  bash "$ROOT/cloud/deploy.sh" remove
}

remove_here() {
  confirm_remove_all "This deletes the local radio and Coral KWS containers and images, node agent, monitoring, and with RADIO_PURGE=on the runtime, models, .env and radio.json. Docker is kept."
  remove_gazetteer_sync_here
  remove_monitoring_here
  remove_agent_here
  docker compose --profile coral down --remove-orphans >/dev/null 2>&1 || true
  docker rmi "$IMAGE" "$RADIO_KWS_IMAGE" >/dev/null 2>&1 || true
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
  ask_ssh_target
  ensure_ssh_access
  local remote_root
  remote_root="$(remote_compose_dir)"
  confirm_remove_all "This deletes the radio and Coral KWS containers and images, app data, models, config, node agent, monitoring, Docker/Compose/acl installed by setup, and restores the default fan curve. SSH access is kept."
  if [ "$RADIO_CLEANUP_DRY_RUN" = "1" ]; then
    echo "[radio] cleanup dry run; no changes made"
    ssh_pi "test -f '$remote_root/tools/pi_host.sh' && bash '$remote_root/tools/pi_host.sh' status || true" 2>/dev/null || true
    return 0
  fi
  remove_gazetteer_sync_remote
  remove_monitoring_remote
  remove_agent_remote
  ssh_pi "cd '$remote_root' && docker compose --profile coral down --remove-orphans" >/dev/null 2>&1 || true
  ssh_pi "docker rmi '$IMAGE' '$RADIO_KWS_IMAGE'" >/dev/null 2>&1 || true
  if [ "$RADIO_PURGE" = "on" ]; then
    ssh_pi "mkdir -p '$remote_root/tools'"
    scp_pi "$ROOT/tools/pi_fan_curve.sh" "$SSH_TARGET:$remote_root/tools/pi_fan_curve.sh"
    scp_pi "$ROOT/tools/pi_host.sh" "$SSH_TARGET:$remote_root/tools/pi_host.sh"
    remote_sudo_cmd "bash '$remote_root/tools/pi_fan_curve.sh' revert" || true
    remote_sudo_cmd "bash '$remote_root/tools/pi_host.sh' remove --all --app-root '$remote_root'" || true
    remote_sudo_cmd "systemctl reboot" || true
    wait_for_ssh || true
    echo "[radio] removed all Pi resources"
  else
    echo "[radio] stopped Pi radio; kept data, models, config, Docker, and fan curve"
  fi
  echo "[radio] cleanup complete on $SSH_TARGET"
}

run_here() {
  DEVICE=here
  RADIO_SOURCE="${RADIO_SOURCE:-voh3}"
  RADIO_SEGMENT_SECONDS="${RADIO_SEGMENT_SECONDS:-30}"
  RADIO_HOST_PLATFORM="local"
  RADIO_CORAL_MONITOR="off"
  RADIO_MUSIC_GATE="${RADIO_MUSIC_GATE:-on}"
  RADIO_MUSIC_MODE="${RADIO_MUSIC_MODE:-skip}"
  RADIO_MUSIC_HEALTH_URL="${RADIO_MUSIC_HEALTH_URL:-http://music-gate-cpu:8093/health}"
  RADIO_CORAL_HEALTH_URL=""
  NODE_ID="${NODE_ID:-node-local-${RADIO_SOURCE//,/-}}"
  NODE_LABEL="${NODE_LABEL:-Local radio ${RADIO_SOURCE}}"
  NODE_HOSTING="${NODE_HOSTING:-LOCAL_DEV}"
  RADIO_ENGINE_ID="${RADIO_ENGINE_ID:-radio-local-${RADIO_SOURCE//,/-}}"
  ensure_sources_full
  write_sources "$RADIO_SOURCE" config/sources.json
  write_env .env
  ensure_config
  mkdir -p runtime models
  if [ "$RADIO_GAZETTEER_SYNC" = "on" ]; then
    seed_gazetteer_here "$ROOT" "${SUDO_USER:-$(id -un)}" || true
  fi
  if [ ! -w models ]; then
    echo "[radio] warning: models is not writable; run: sudo chown -R 1000:1000 models" >&2
  fi
  build_image
  if [ "$RADIO_MUSIC_GATE" = "on" ]; then
    docker compose --profile music-gate-cpu up -d radio music-gate-cpu
  else
    docker compose up -d
  fi
  health_local
  install_agent_here
  install_monitoring_here
  install_gazetteer_sync_here
}

wait_local_queue() {
  local attempt
  local running
  for attempt in $(seq 1 60); do
    if ! curl -fsS http://127.0.0.1:8090/health >/dev/null 2>&1; then
      return 0
    fi
    running="$(curl -fsS http://127.0.0.1:8090/health 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin).get("queue",{}).get("running",0))' 2>/dev/null || echo 0)"
    if [ "$running" = "0" ]; then
      return 0
    fi
    sleep 2
  done
  echo "[radio] local job queue is still busy; continuing" >&2
}

snapshot_local_state() {
  local runtime="$ROOT/runtime"
  [ -f "$runtime/radio.db" ] || fail "missing $runtime/radio.db"
  [ -f "$runtime/queue.db" ] || fail "missing $runtime/queue.db"
  python3 - "$runtime/radio.db" "$TMP_DIR/radio.db" <<'PY'
import sqlite3
import sys

source = sqlite3.connect(sys.argv[1])
target = sqlite3.connect(sys.argv[2])
with target:
    source.backup(target)
source.close()
target.close()
PY
  python3 - "$runtime/queue.db" "$TMP_DIR/queue.db" <<'PY'
import sqlite3
import sys

source_path = sys.argv[1]
target_path = sys.argv[2]
source = sqlite3.connect(source_path)
target = sqlite3.connect(target_path)
escaped = source_path.replace("'", "''")
target.execute(f"ATTACH DATABASE '{escaped}' AS src")
rows = target.execute(
    "SELECT type, sql FROM src.sqlite_master "
    "WHERE tbl_name='publish_queue' AND sql IS NOT NULL"
).fetchall()
for kind, sql in sorted(rows, key=lambda row: 0 if row[0] == "table" else 1):
    target.execute(sql)
target.execute("INSERT INTO publish_queue SELECT * FROM src.publish_queue")
target.commit()
target.execute("DETACH DATABASE src")
source.close()
target.close()
PY
  local file
  for file in location-overrides.json source-state.json radio-settings.json; do
    if [ -f "$runtime/$file" ]; then
      cp -a "$runtime/$file" "$TMP_DIR/"
    fi
  done
  if [ -d "$runtime/transcripts" ]; then
    cp -a "$runtime/transcripts" "$TMP_DIR/transcripts"
  fi
}

copy_state_pi() {
  local remote_root="$1"
  local file
  scp_pi "$TMP_DIR/radio.db" "$SSH_TARGET:$remote_root/runtime/radio.db"
  scp_pi "$TMP_DIR/queue.db" "$SSH_TARGET:$remote_root/runtime/queue.db"
  for file in location-overrides.json source-state.json radio-settings.json; do
    if [ -f "$TMP_DIR/$file" ]; then
      scp_pi "$TMP_DIR/$file" "$SSH_TARGET:$remote_root/runtime/$file"
    fi
  done
  if [ -d "$TMP_DIR/transcripts" ]; then
    rsync_pi "$TMP_DIR/transcripts/" "$SSH_TARGET:$remote_root/runtime/transcripts/"
  fi
  ssh_pi "chown -R 1000:1000 '$remote_root/runtime'; chmod 600 '$remote_root/runtime/radio.db' '$remote_root/runtime/queue.db'; rm -f '$remote_root/runtime/pause_publish'"
}

apply_fan_pi() {
  local remote_root="$1"
  ssh_pi "mkdir -p '$remote_root/tools'"
  scp_pi "$ROOT/tools/pi_fan_curve.sh" "$SSH_TARGET:$remote_root/tools/pi_fan_curve.sh"
  remote_sudo_cmd "bash '$remote_root/tools/pi_fan_curve.sh' apply"
  remote_sudo_cmd "systemctl reboot" || true
  wait_for_ssh
  ssh_pi "bash '$remote_root/tools/pi_fan_curve.sh' verify"
  if ! ssh_pi "grep -qx 40000 /sys/class/thermal/thermal_zone0/trip_point_*_temp" 2>/dev/null; then
    fail "Pi fan curve did not become active"
  fi
}

revert_fan_pi() {
  local remote_root="$1"
  ssh_pi "mkdir -p '$remote_root/tools'"
  scp_pi "$ROOT/tools/pi_fan_curve.sh" "$SSH_TARGET:$remote_root/tools/pi_fan_curve.sh"
  remote_sudo_cmd "bash '$remote_root/tools/pi_fan_curve.sh' revert"
  remote_sudo_cmd "systemctl reboot" || true
  wait_for_ssh
  ssh_pi "bash '$remote_root/tools/pi_fan_curve.sh' verify"
}

prepare_pi() {
  DEVICE=pi
  ask_ssh_target
  ensure_ssh_access
  local remote_root
  local arch
  local free_gb
  local kws_active="off"
  local coral_monitor="${RADIO_CORAL_MONITOR:-on}"
  local music_gate="${RADIO_MUSIC_GATE:-on}"
  local source="${RADIO_SOURCE:-vov91}"
  local segment="${RADIO_SEGMENT_SECONDS:-${RADIO_PI_SEGMENT_SECONDS:-60}}"
  RADIO_SOURCE="$source"
  RADIO_SEGMENT_SECONDS="$segment"
  NODE_ID="${NODE_ID:-node-pi}"
  NODE_LABEL="${NODE_LABEL:-Pi radio host}"
  NODE_HOSTING="${NODE_HOSTING:-LOCAL_PI}"
  RADIO_ENGINE_ID="${RADIO_ENGINE_ID:-radio-pi}"
  ensure_sources_full
  write_sources "$source" "$TMP_DIR/sources.json"
  remote_root="$(remote_compose_dir)"
  arch="$(ssh_pi uname -m)" || fail "cannot read the Pi architecture"
  [ "$arch" = "aarch64" ] || fail "remote is $arch, expected aarch64"
  ssh_pi "mkdir -p '$remote_root/tools' '$remote_root/config' '$remote_root/runtime' '$remote_root/models' '$remote_root/deploy'"
  free_gb="$(ssh_pi "df -BG --output=avail '$remote_root' 2>/dev/null | tail -1 | tr -dc '0-9'" || true)"
  [ "${free_gb:-0}" -ge 8 ] || fail "Pi has ${free_gb:-0}G free; need 8G+"
  scp_pi "$ROOT/tools/pi_host.sh" "$ROOT/tools/pi_fan_curve.sh" "$SSH_TARGET:$remote_root/tools/"
  if [ "$RADIO_PI_HOST_INSTALL" = "on" ] || ! ssh_pi "docker info >/dev/null 2>&1 && docker compose version >/dev/null 2>&1"; then
    remote_sudo_cmd "bash '$remote_root/tools/pi_host.sh' install --app-root '$remote_root'"
  else
    echo "[radio] Pi Docker/Compose present; skipping host install (RADIO_PI_HOST_INSTALL=on to force)"
  fi
  if [ "$RADIO_FAN_CURVE" != "off" ]; then
    if ssh_pi "grep -qx 40000 /sys/class/thermal/thermal_zone0/trip_point_3_temp" 2>/dev/null; then
      echo "[radio] Pi fan curve already active"
    else
      apply_fan_pi "$remote_root"
    fi
  fi
  rsync_pi --delete \
    --exclude '.git' \
    --exclude '.env' \
    --exclude 'runtime' \
    --exclude 'models' \
    --exclude 'node-agent' \
    --exclude 'tests' \
    --exclude 'config/sources.json' \
    --exclude 'config/sources.full.json' \
    --exclude '.venv-gazetteer' \
    --exclude '__pycache__' \
    --exclude '*.pyc' \
    "$ROOT/" "$SSH_TARGET:$remote_root/"
  [ -d "models/zipformer-vi-30m-int8" ] || fail "missing models/zipformer-vi-30m-int8"
  rsync_pi "models/zipformer-vi-30m-int8/" "$SSH_TARGET:$remote_root/models/zipformer-vi-30m-int8/"
  scp_pi "$TMP_DIR/sources.json" "$SSH_TARGET:$remote_root/config/sources.json"
  if [ "$RADIO_KWS_ENABLED" != "off" ] && [ -f "models/kws/model_edgetpu.tflite" ]; then
    kws_active="on"
    coral_monitor="off"
    music_gate="off"
    rsync_pi "models/kws/" "$SSH_TARGET:$remote_root/models/kws/"
  elif [ "$music_gate" = "on" ] && [ -f "models/kws/yamnet_edgetpu.tflite" ]; then
    coral_monitor="off"
    rsync_pi "models/kws/" "$SSH_TARGET:$remote_root/models/kws/"
  elif [ "$coral_monitor" = "on" ] && [ -f "models/kws/yamnet_edgetpu.tflite" ]; then
    rsync_pi "models/kws/" "$SSH_TARGET:$remote_root/models/kws/"
  else
    coral_monitor="off"
    music_gate="off"
    echo "[radio] Coral monitor/gate disabled: no models/kws/yamnet_edgetpu.tflite" >&2
  fi
  cp .env "$TMP_ENV"
  set_env_value "$TMP_ENV" ASR_BACKEND "sherpa"
  set_env_value "$TMP_ENV" ASR_MODEL "/models/zipformer-vi-30m-int8"
  set_env_value "$TMP_ENV" ASR_CPU_THREADS "$RADIO_ASR_CPU_THREADS"
  set_env_value "$TMP_ENV" RADIO_SEGMENT_SECONDS "$segment"
  set_env_value "$TMP_ENV" RADIO_SOURCE "$source"
  set_env_value "$TMP_ENV" RADIO_NODE_ID "$NODE_ID"
  set_env_value "$TMP_ENV" RADIO_ENGINE_ID "$RADIO_ENGINE_ID"
  set_env_value "$TMP_ENV" RADIO_DRY_RUN "true"
  set_env_value "$TMP_ENV" RADIO_PUBLISH_ENABLED "false"
  set_env_value "$TMP_ENV" RADIO_KWS_ENABLED "$kws_active"
  set_env_value "$TMP_ENV" RADIO_KWS_IMAGE "$RADIO_KWS_IMAGE"
  set_env_value "$TMP_ENV" RADIO_CORAL_MONITOR "$coral_monitor"
  set_env_value "$TMP_ENV" RADIO_MUSIC_GATE "$music_gate"
  set_env_value "$TMP_ENV" RADIO_MUSIC_MODE "${RADIO_MUSIC_MODE:-skip}"
  set_env_value "$TMP_ENV" RADIO_MUSIC_INTERVAL "${RADIO_MUSIC_INTERVAL:-1}"
  set_env_value "$TMP_ENV" RADIO_MUSIC_RETRY_SECONDS "${RADIO_MUSIC_RETRY_SECONDS:-5}"
  set_env_value "$TMP_ENV" RADIO_MUSIC_QUEUE_CACHE_SECONDS "${RADIO_MUSIC_QUEUE_CACHE_SECONDS:-5}"
  set_env_value "$TMP_ENV" RADIO_MUSIC_TIMEOUT_SECONDS "${RADIO_MUSIC_TIMEOUT_SECONDS:-8}"
  set_env_value "$TMP_ENV" RADIO_MUSIC_STALE_SECONDS "${RADIO_MUSIC_STALE_SECONDS:-600}"
  set_env_value "$TMP_ENV" RADIO_MUSIC_WATCHDOG_SECONDS "${RADIO_MUSIC_WATCHDOG_SECONDS:-120}"
  set_env_value "$TMP_ENV" RADIO_MUSIC_FFMPEG_TIMEOUT_SECONDS "${RADIO_MUSIC_FFMPEG_TIMEOUT_SECONDS:-60}"
  set_env_value "$TMP_ENV" RADIO_MUSIC_URL "${RADIO_MUSIC_URL:-}"
  if [ -z "$(sed -n 's/^RADIO_MAX_PUBLISH_PER_HOUR=//p' "$TMP_ENV" | tail -1)" ]; then
    set_env_value "$TMP_ENV" RADIO_MAX_PUBLISH_PER_HOUR "0"
  fi
  set_env_value "$TMP_ENV" RADIO_JOB_CLAIM_GRACE_SECONDS "${RADIO_JOB_CLAIM_GRACE_SECONDS:-8}"
  set_env_value "$TMP_ENV" RADIO_CLUSTER_DIAMETER_METERS "${RADIO_CLUSTER_DIAMETER_METERS:-1500}"
  set_env_value "$TMP_ENV" RADIO_HEALTH_CACHE_SECONDS "${RADIO_HEALTH_CACHE_SECONDS:-5}"
  set_env_value "$TMP_ENV" RADIO_EXTRACT_RETRY_ATTEMPTS "${RADIO_EXTRACT_RETRY_ATTEMPTS:-1}"
  set_env_value "$TMP_ENV" RADIO_CAPTURE_EXIT_ALERT_PER_HOUR "${RADIO_CAPTURE_EXIT_ALERT_PER_HOUR:-2}"
  set_env_value "$TMP_ENV" RADIO_HOST_PLATFORM "pi"
  set_env_value "$TMP_ENV" RADIO_GAZETTEER_PATH "$(gazetteer_path)"
  set_env_value "$TMP_ENV" RADIO_GAZETTEER_MANIFEST_URL "$(gazetteer_manifest_url)"
  set_env_value "$TMP_ENV" RADIO_CORAL_MONITOR_MODEL "/models/kws/yamnet_edgetpu.tflite"
  set_env_value "$TMP_ENV" RADIO_CORAL_MONITOR_INTERVAL "5"
  if [ "$music_gate" = "on" ]; then
    set_env_value "$TMP_ENV" RADIO_CORAL_HEALTH_URL ""
    set_env_value "$TMP_ENV" RADIO_MUSIC_HEALTH_URL "http://music-gate:8093/health"
  elif [ "$coral_monitor" = "on" ]; then
    set_env_value "$TMP_ENV" RADIO_CORAL_HEALTH_URL "http://coral-monitor:8092/health"
    set_env_value "$TMP_ENV" RADIO_MUSIC_HEALTH_URL ""
  elif [ "$kws_active" = "on" ]; then
    set_env_value "$TMP_ENV" RADIO_CORAL_HEALTH_URL "http://coral-kws:8092/health"
    set_env_value "$TMP_ENV" RADIO_MUSIC_HEALTH_URL ""
  else
    set_env_value "$TMP_ENV" RADIO_CORAL_HEALTH_URL ""
    set_env_value "$TMP_ENV" RADIO_MUSIC_HEALTH_URL ""
  fi
  scp_pi "$TMP_ENV" "$SSH_TARGET:$remote_root/.env"
  ssh_pi "chmod 600 '$remote_root/.env' '$remote_root/config/radio.json' '$remote_root/config/sources.json'; chown -R 1000:1000 '$remote_root/runtime' '$remote_root/models'"
  if [ "$RADIO_GAZETTEER_SYNC" = "on" ]; then
    ssh_pi "python3 '$remote_root/tools/gazetteer_sync.py' --root '$remote_root' --seed-only" >/dev/null 2>&1 || true
  fi
  ssh_pi "cd '$remote_root' && docker build --network=host --build-arg INSTALL_TORCH='$RADIO_INSTALL_TORCH' -t '$IMAGE' ."
  if [ "$kws_active" = "on" ] || [ "$coral_monitor" = "on" ] || [ "$music_gate" = "on" ]; then
    ssh_pi "cd '$remote_root' && docker build --network=host -t '$RADIO_KWS_IMAGE' coral_kws"
  fi
  echo "[radio] Pi prepared at $remote_root for source=$source segment=${segment}s"
  echo "[radio] single-node: $(basename "$0") -cutover"
  echo "[radio] multi-node:  $(basename "$0") -multi"
}

wait_for_coral() {
  if ssh_pi 'for _ in $(seq 1 60); do for d in /sys/bus/usb/devices/*; do [ -f "$d/idVendor" ] || continue; if [ "$(cat "$d/idVendor" 2>/dev/null)" = "18d1" ] && [ "$(cat "$d/idProduct" 2>/dev/null)" = "9302" ]; then exit 0; fi; done; sleep 1; done; exit 1' >/dev/null 2>&1; then
    return 0
  fi
  echo "[radio] warning: Coral 18d1:9302 not detected; music-gate will retry" >&2
  return 0
}

cutover_pi() {
  DEVICE=pi
  ask_ssh_target
  ensure_ssh_access
  local remote_root
  local kws_enabled
  local coral_monitor
  local music_gate
  remote_root="$(remote_compose_dir)"
  ssh_pi "test -f '$remote_root/docker-compose.yml'" || fail "Pi is not prepared; run -ll first"
  wait_local_queue
  if [ -n "$(docker compose ps -q radio 2>/dev/null || true)" ]; then
    docker compose stop radio
  fi
  snapshot_local_state
  copy_state_pi "$remote_root"
  ssh_pi "sed -i -e 's|^RADIO_DRY_RUN=.*|RADIO_DRY_RUN=false|' -e 's|^RADIO_PUBLISH_ENABLED=.*|RADIO_PUBLISH_ENABLED=true|' '$remote_root/.env'"
  kws_enabled="$(ssh_pi "sed -n 's/^RADIO_KWS_ENABLED=//p' '$remote_root/.env' | tail -1")"
  coral_monitor="$(ssh_pi "sed -n 's/^RADIO_CORAL_MONITOR=//p' '$remote_root/.env' | tail -1")"
  music_gate="$(ssh_pi "sed -n 's/^RADIO_MUSIC_GATE=//p' '$remote_root/.env' | tail -1")"
  if [ "$kws_enabled" = "on" ] && ssh_pi "test -f '$remote_root/models/kws/model_edgetpu.tflite'"; then
    ssh_pi "cd '$remote_root' && docker compose --profile coral up -d --force-recreate radio coral-kws"
  elif [ "$music_gate" = "on" ] && ssh_pi "test -f '$remote_root/models/kws/yamnet_edgetpu.tflite'"; then
    wait_for_coral
    ssh_pi "cd '$remote_root' && docker compose --profile music-gate up -d --force-recreate radio music-gate"
  elif [ "$coral_monitor" = "on" ] && ssh_pi "test -f '$remote_root/models/kws/yamnet_edgetpu.tflite'"; then
    ssh_pi "cd '$remote_root' && docker compose --profile coral-monitor up -d --force-recreate radio coral-monitor"
  else
    ssh_pi "cd '$remote_root' && docker compose up -d --force-recreate radio"
  fi
  if ! health_remote_live; then
    ssh_pi "cd '$remote_root' && docker compose --profile coral --profile coral-monitor --profile music-gate stop radio coral-kws coral-monitor music-gate" >/dev/null 2>&1 || true
    docker compose up -d radio >/dev/null 2>&1 || true
    fail "Pi cutover failed; local radio restored"
  fi
  if [ "$kws_enabled" = "on" ]; then
    if ! ssh_pi "curl -fsS --max-time 5 http://127.0.0.1:8092/health >/dev/null"; then
      echo "[radio] warning: coral-kws is not healthy; run docker compose logs coral-kws" >&2
    fi
  fi
  if [ -z "$MODEL" ]; then
    local model_path
    model_path="$(ssh_pi "sed -n 's/^ASR_MODEL=//p' '$remote_root/.env' | tail -1")"
    case "$model_path" in
      *medium*) MODEL=medium ;;
      *large*) MODEL=large ;;
      *) MODEL=small ;;
    esac
  fi
  install_agent_remote
  install_monitoring_remote
  install_gazetteer_sync_remote
  echo "[radio] Pi radio is live; local radio stopped"
}

start_pi_live() {
  DEVICE=pi
  ask_ssh_target
  ensure_ssh_access
  local remote_root
  local kws_enabled
  local coral_monitor
  local music_gate
  local source
  local segment
  remote_root="$(remote_compose_dir)"
  ssh_pi "test -f '$remote_root/docker-compose.yml'" || fail "Pi is not prepared; run -ll or -multi first"
  source="$(ssh_pi "sed -n 's/^RADIO_SOURCE=//p' '$remote_root/.env' | tail -1")"
  segment="$(ssh_pi "sed -n 's/^RADIO_SEGMENT_SECONDS=//p' '$remote_root/.env' | tail -1")"
  [ -n "$source" ] || fail "Pi .env has no RADIO_SOURCE; re-run -ll"
  [ -n "$segment" ] || fail "Pi .env has no RADIO_SEGMENT_SECONDS; re-run -ll"
  NODE_ID="${NODE_ID:-$(ssh_pi "sed -n 's/^RADIO_NODE_ID=//p' '$remote_root/.env' | tail -1")}"
  RADIO_ENGINE_ID="${RADIO_ENGINE_ID:-$(ssh_pi "sed -n 's/^RADIO_ENGINE_ID=//p' '$remote_root/.env' | tail -1")}"
  NODE_ID="${NODE_ID:-node-pi-${source//,/-}}"
  RADIO_ENGINE_ID="${RADIO_ENGINE_ID:-radio-pi-${source//,/-}}"
  NODE_LABEL="${NODE_LABEL:-Pi radio ${source}}"
  NODE_HOSTING="${NODE_HOSTING:-LOCAL_PI}"
  ssh_pi "sed -i -e 's|^RADIO_DRY_RUN=.*|RADIO_DRY_RUN=false|' -e 's|^RADIO_PUBLISH_ENABLED=.*|RADIO_PUBLISH_ENABLED=true|' '$remote_root/.env'"
  kws_enabled="$(ssh_pi "sed -n 's/^RADIO_KWS_ENABLED=//p' '$remote_root/.env' | tail -1")"
  coral_monitor="$(ssh_pi "sed -n 's/^RADIO_CORAL_MONITOR=//p' '$remote_root/.env' | tail -1")"
  music_gate="$(ssh_pi "sed -n 's/^RADIO_MUSIC_GATE=//p' '$remote_root/.env' | tail -1")"
  if [ "$kws_enabled" = "on" ] && ssh_pi "test -f '$remote_root/models/kws/model_edgetpu.tflite'"; then
    ssh_pi "cd '$remote_root' && docker compose --profile coral up -d --force-recreate radio coral-kws"
  elif [ "$music_gate" = "on" ] && ssh_pi "test -f '$remote_root/models/kws/yamnet_edgetpu.tflite'"; then
    wait_for_coral
    ssh_pi "cd '$remote_root' && docker compose --profile music-gate up -d --force-recreate radio music-gate"
  elif [ "$coral_monitor" = "on" ] && ssh_pi "test -f '$remote_root/models/kws/yamnet_edgetpu.tflite'"; then
    ssh_pi "cd '$remote_root' && docker compose --profile coral-monitor up -d --force-recreate radio coral-monitor"
  else
    ssh_pi "cd '$remote_root' && docker compose up -d --force-recreate radio"
  fi
  if ! health_remote_live; then
    ssh_pi "cd '$remote_root' && docker compose --profile coral --profile coral-monitor --profile music-gate stop radio coral-kws coral-monitor music-gate" >/dev/null 2>&1 || true
    fail "Pi multi-node start failed; local radio was not touched"
  fi
  if [ -z "$MODEL" ]; then
    local model_path
    model_path="$(ssh_pi "sed -n 's/^ASR_MODEL=//p' '$remote_root/.env' | tail -1")"
    case "$model_path" in
      *medium*) MODEL=medium ;;
      *large*) MODEL=large ;;
      *) MODEL=small ;;
    esac
  fi
  install_agent_remote
  install_monitoring_remote
  install_gazetteer_sync_remote
  echo "[radio] Pi radio is live alongside local source=$source segment=${segment}s"
}

if [ -z "$MODE" ]; then
  ask_mode
fi

case "$MODE" in
  -ll)
    ask_device
    if [ "$DEVICE" = "pi" ]; then
      prepare_pi
    else
      run_here
    fi
    ;;
  -cutover)
    cutover_pi
    ;;
  -multi)
    DEVICE=pi
    prepare_pi
    start_pi_live
    ;;
  -fan)
    DEVICE=pi
    ask_ssh_target
    ensure_ssh_access
    apply_fan_pi "$(remote_compose_dir)"
    ;;
  -fan-off)
    DEVICE=pi
    ask_ssh_target
    ensure_ssh_access
    revert_fan_pi "$(remote_compose_dir)"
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
  -gazetteer)
    [ -n "$PROJECT" ] || fail "GCLOUD_PROJECT or .firebaserc project is required for gazetteer mode"
    export PROJECT RADIO_GAZETTEER_BUCKET RADIO_GAZETTEER_PREFIX
    export RADIO_GAZETTEER_DRY_RUN RADIO_GAZETTEER_LOCATION RADIO_GAZETTEER_REPO
    export RADIO_GAZETTEER_CRON RADIO_GAZETTEER_TIMEZONE RADIO_GAZETTEER_OSM_URL
    export RADIO_GAZETTEER_JOB RADIO_GAZETTEER_SCHEDULER RADIO_GAZETTEER_SA
    bash "$ROOT/cloud/gazetteer/setup.sh" setup
    ;;
  -gazetteer-build)
    [ -n "$PROJECT" ] || fail "GCLOUD_PROJECT or .firebaserc project is required for gazetteer mode"
    export PROJECT RADIO_GAZETTEER_BUCKET RADIO_GAZETTEER_PREFIX
    export RADIO_GAZETTEER_LOCATION RADIO_GAZETTEER_REPO RADIO_GAZETTEER_JOB
    bash "$ROOT/cloud/gazetteer/setup.sh" build
    ;;
  -gazetteer-status)
    [ -n "$PROJECT" ] || fail "GCLOUD_PROJECT or .firebaserc project is required for gazetteer mode"
    export PROJECT RADIO_GAZETTEER_BUCKET RADIO_GAZETTEER_PREFIX
    export RADIO_GAZETTEER_LOCATION RADIO_GAZETTEER_JOB RADIO_GAZETTEER_SCHEDULER
    bash "$ROOT/cloud/gazetteer/setup.sh" status
    ;;
  -gazetteer-remove)
    [ -n "$PROJECT" ] || fail "GCLOUD_PROJECT or .firebaserc project is required for gazetteer mode"
    export PROJECT RADIO_GAZETTEER_BUCKET RADIO_GAZETTEER_PREFIX
    export RADIO_GAZETTEER_LOCATION RADIO_GAZETTEER_JOB RADIO_GAZETTEER_SCHEDULER
    bash "$ROOT/cloud/gazetteer/setup.sh" remove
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
