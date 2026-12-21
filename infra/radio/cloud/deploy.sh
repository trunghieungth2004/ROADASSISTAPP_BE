#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO_ROOT="$(cd "$ROOT/../.." && pwd)"
MODE="${1:-deploy}"
DRY_RUN="${RADIO_CLOUD_DRY_RUN:-0}"
BUILD="${RADIO_CLOUD_BUILD:-local}"

PROJECT="${GCLOUD_PROJECT:-${PROJECT:-}}"
LOCATION="${FUNCTION_REGION:-asia-southeast1}"
ZONE="${RADIO_CLOUD_ZONE:-asia-southeast1-b}"
VM="${RADIO_CLOUD_VM:-roadassist-radio}"
DISK="${RADIO_CLOUD_DISK:-roadassist-radio-data}"
DISK_SIZE="${RADIO_CLOUD_DISK_SIZE:-100GB}"
DISK_TYPE="${RADIO_CLOUD_DISK_TYPE:-pd-balanced}"
MACHINE="${RADIO_CLOUD_MACHINE:-e2-standard-2}"
IMAGE_REPO="${RADIO_CLOUD_IMAGE_REPO:-roadassist}"
IMAGE_NAME="${RADIO_CLOUD_IMAGE_NAME:-radio}"
IMAGE_TAG="${RADIO_IMAGE_TAG:-$(date -u +%Y%m%d%H%M%S)}"
IMAGE="${RADIO_CLOUD_IMAGE:-${LOCATION}-docker.pkg.dev/${PROJECT}/${IMAGE_REPO}/${IMAGE_NAME}:${IMAGE_TAG}}"
FIREWALL="${RADIO_CLOUD_FIREWALL:-roadassist-radio-iap-ssh}"
TAGS="${RADIO_CLOUD_TAGS:-roadassist-radio}"
CLOUD_DIR="${RADIO_CLOUD_DIR:-/opt/radio}"
DATA_MOUNT="${RADIO_CLOUD_DATA_MOUNT:-/data}"
BOOT_SIZE="${RADIO_CLOUD_BOOT_SIZE:-50GB}"
SERVICE_ACCOUNT="${RADIO_CLOUD_SERVICE_ACCOUNT:-}"
RADIO_AGENT="${RADIO_AGENT:-on}"
RADIO_MONITORING="${RADIO_MONITORING:-on}"
RADIO_ALERT_WEBHOOK="${RADIO_ALERT_WEBHOOK:-}"
RADIO_GAZETTEER_SYNC="${RADIO_GAZETTEER_SYNC:-off}"
RADIO_GAZETTEER_BUCKET="${RADIO_GAZETTEER_BUCKET:-}"
RADIO_GAZETTEER_PREFIX="${RADIO_GAZETTEER_PREFIX:-gazetteer}"
RADIO_GAZETTEER_MANIFEST_URL="${RADIO_GAZETTEER_MANIFEST_URL:-}"
MONITORING_USER="${RADIO_CLOUD_MONITORING_USER:-root}"
RADIO_MODEL="${RADIO_MODEL:-zipformer-vi-70k-int8}"
RADIO_MODEL_SHORT="${RADIO_MODEL_SHORT:-zipformer-68m}"
CLOUD_ASR_BACKEND="${RADIO_CLOUD_ASR_BACKEND:-sherpa}"
CLOUD_ASR_MODEL="${RADIO_CLOUD_ASR_MODEL:-/models/zipformer-vi-70k-int8}"
BACKEND_URL="${BACKEND_URL:-}"
NODE_ID="${NODE_ID:-${RADIO_NODE_ID:-node-radio-cloud}}"
NODE_LABEL="${NODE_LABEL:-${RADIO_NODE_LABEL:-Radio cloud host}}"
NODE_HOSTING="${NODE_HOSTING:-LOCAL_DEV}"
RADIO_ENGINE_ID="${RADIO_ENGINE_ID:-radio-cloud}"
ENABLE_VALHALLA="${ENABLE_VALHALLA:-0}"
VALHALLA_ENGINE_ID="${VALHALLA_ENGINE_ID:-routing-cloud}"
VALHALLA_SERVICE="${VALHALLA_SERVICE:-valhalla}"
REMOTE_USER="${RADIO_CLOUD_USER:-}"
BUNDLE=""
TMP_DIR=""

cleanup() {
  if [ -n "$TMP_DIR" ] && [ -d "$TMP_DIR" ]; then
    rm -rf "$TMP_DIR"
  fi
}
trap cleanup EXIT

run() {
  if [ "$DRY_RUN" = "1" ]; then
    printf '[radio-cloud]'
    printf ' %q' "$@"
    printf '\n'
    return 0
  fi
  "$@"
}

run_shell() {
  local command="$1"
  if [ "$DRY_RUN" = "1" ]; then
    printf '[radio-cloud] sh -c %q\n' "$command"
    return 0
  fi
  sh -c "$command"
}

need_cloud() {
  if [ "$DRY_RUN" = "1" ]; then
    return 0
  fi
  command -v gcloud >/dev/null || {
    echo "[radio-cloud] gcloud not found" >&2
    exit 1
  }
  . "$REPO_ROOT/scripts/lib/gcloud-auth.sh"
  require_gcloud_auth "radio-cloud" || exit 1
  if [ -z "$PROJECT" ]; then
    PROJECT="$(node -p "JSON.parse(require('fs').readFileSync('$REPO_ROOT/.firebaserc','utf8')).projects.default" 2>/dev/null || true)"
  fi
  if [ -z "$PROJECT" ]; then
    echo "[radio-cloud] project is required (GCLOUD_PROJECT or .firebaserc)" >&2
    exit 1
  fi
  IMAGE="${RADIO_CLOUD_IMAGE:-${LOCATION}-docker.pkg.dev/${PROJECT}/${IMAGE_REPO}/${IMAGE_NAME}:${IMAGE_TAG}}"
  if [ -z "$RADIO_GAZETTEER_BUCKET" ]; then
    RADIO_GAZETTEER_BUCKET="${PROJECT}-radio-gazetteer"
  fi
  if [ -z "$RADIO_GAZETTEER_MANIFEST_URL" ]; then
    RADIO_GAZETTEER_MANIFEST_URL="https://storage.googleapis.com/${RADIO_GAZETTEER_BUCKET}/${RADIO_GAZETTEER_PREFIX}/current/manifest.json"
  fi
}

ensure_repo() {
  if [ "$DRY_RUN" = "1" ]; then
    echo "[radio-cloud] ensure Artifact Registry $IMAGE_REPO in $LOCATION"
    return 0
  fi
  if gcloud artifacts repositories describe "$IMAGE_REPO" \
    --location="$LOCATION" --project="$PROJECT" >/dev/null 2>&1; then
    return 0
  fi
  run gcloud artifacts repositories create "$IMAGE_REPO" \
    --repository-format=docker \
    --location="$LOCATION" \
    --project="$PROJECT" \
    --description="RoadAssist container images" \
    --quiet
}

ensure_firewall() {
  if [ "$DRY_RUN" = "1" ]; then
    echo "[radio-cloud] ensure IAP SSH firewall $FIREWALL"
    return 0
  fi
  if gcloud compute firewall-rules describe "$FIREWALL" \
    --project="$PROJECT" >/dev/null 2>&1; then
    return 0
  fi
  run gcloud compute firewall-rules create "$FIREWALL" \
    --project="$PROJECT" \
    --direction=INGRESS \
    --action=ALLOW \
    --rules=tcp:22 \
    --source-ranges=35.235.240.0/20 \
    --target-tags="$TAGS" \
    --description="IAP SSH for radio host" \
    --quiet
}

ensure_disk() {
  if [ "$DRY_RUN" = "1" ]; then
    echo "[radio-cloud] ensure data disk $DISK in $ZONE"
    return 0
  fi
  if gcloud compute disks describe "$DISK" \
    --zone="$ZONE" --project="$PROJECT" >/dev/null 2>&1; then
    return 0
  fi
  run gcloud compute disks create "$DISK" \
    --project="$PROJECT" \
    --zone="$ZONE" \
    --size="$DISK_SIZE" \
    --type="$DISK_TYPE" \
    --quiet
}

ensure_vm() {
  if [ "$DRY_RUN" = "1" ]; then
    echo "[radio-cloud] ensure VM $VM in $ZONE"
    return 0
  fi
  if gcloud compute instances describe "$VM" \
    --zone="$ZONE" --project="$PROJECT" >/dev/null 2>&1; then
    return 0
  fi
  local args=(
    compute instances create "$VM"
    --project="$PROJECT"
    --zone="$ZONE"
    --machine-type="$MACHINE"
    --image-family=debian-12
    --image-project=debian-cloud
    --boot-disk-size="$BOOT_SIZE"
    --tags="$TAGS"
    --scopes=cloud-platform
    --metadata-from-file=startup-script="$ROOT/cloud/startup.sh"
    --metadata=radio-data-disk="$DISK",radio-region="$LOCATION",radio-project="$PROJECT"
    --disk=name="$DISK",device-name="$DISK",mode=rw,boot=no,auto-delete=no
    --quiet
  )
  if [ -n "$SERVICE_ACCOUNT" ]; then
    args+=(--service-account="$SERVICE_ACCOUNT")
  fi
  run gcloud "${args[@]}"
}

build_local() {
  if [ "$DRY_RUN" = "1" ]; then
    echo "[radio-cloud] docker buildx build --platform linux/amd64 --build-arg INSTALL_TORCH=0 --push -t $IMAGE $ROOT"
    return 0
  fi
  command -v docker >/dev/null || {
    echo "[radio-cloud] docker not found" >&2
    exit 1
  }
  docker buildx version >/dev/null 2>&1 || {
    echo "[radio-cloud] docker buildx is required" >&2
    exit 1
  }
  run gcloud auth configure-docker "$LOCATION-docker.pkg.dev" --quiet
  run docker buildx build \
    --platform linux/amd64 \
    --build-arg INSTALL_TORCH=0 \
    --push \
    -t "$IMAGE" \
    "$ROOT"
}

build_cloud() {
  run gcloud builds submit "$ROOT" \
    --project="$PROJECT" \
    --config="$ROOT/cloudbuild.yaml" \
    --substitutions="_IMAGE=$IMAGE" \
    --quiet
}

make_bundle() {
  TMP_DIR="$(mktemp -d)"
  BUNDLE="$TMP_DIR/radio-bundle.tgz"
  cp "$ROOT/docker-compose.yml" "$TMP_DIR/docker-compose.yml"
  cp "$ROOT/.env" "$TMP_DIR/.env"
  cp -R "$ROOT/config" "$TMP_DIR/config"
  mkdir -p "$TMP_DIR/tools" "$TMP_DIR/deploy" "$TMP_DIR/models" "$TMP_DIR/scripts" "$TMP_DIR/data" "$TMP_DIR/app"
  cp "$ROOT/scripts/validate_spatialite.py" "$TMP_DIR/scripts/"
  cp "$ROOT/app/__init__.py" "$TMP_DIR/app/"
  cp "$ROOT/app/geocode.py" "$TMP_DIR/app/"
  cp "$ROOT/app/geodb.py" "$TMP_DIR/app/"
  cp "$ROOT/app/resolver.py" "$TMP_DIR/app/"
  cp "$ROOT/app/validation.py" "$TMP_DIR/app/"
  cp "$ROOT/data/hcmc_boundary.json" "$TMP_DIR/data/"
  cp "$ROOT/data/hcmc_admin_areas.json" "$TMP_DIR/data/"
  cp -R "$ROOT/models/zipformer-vi-70k-int8" "$TMP_DIR/models/"
  cp "$ROOT/tools/healthcheck.py" "$TMP_DIR/tools/"
  cp "$ROOT/tools/coverage.py" "$TMP_DIR/tools/"
  cp "$ROOT/tools/audit_daily.py" "$TMP_DIR/tools/"
  cp "$ROOT/tools/install_monitoring.sh" "$TMP_DIR/tools/"
  cp "$ROOT/tools/gazetteer_sync.py" "$TMP_DIR/tools/"
  cp "$ROOT/tools/install_gazetteer_sync.sh" "$TMP_DIR/tools/"
  cp "$ROOT"/deploy/*.service "$TMP_DIR/deploy/"
  cp "$ROOT"/deploy/*.timer "$TMP_DIR/deploy/"
  cp -R "$ROOT/../node-agent" "$TMP_DIR/node-agent"
  RADIO_IMAGE="$IMAGE" RADIO_RUNTIME_DIR="./runtime" RADIO_MODELS_DIR="./models" RADIO_BIND_ADDR="127.0.0.1" RADIO_DNS_PRIMARY="1.1.1.1" RADIO_DNS_SECONDARY="8.8.8.8" CLOUD_ASR_BACKEND="$CLOUD_ASR_BACKEND" CLOUD_ASR_MODEL="$CLOUD_ASR_MODEL" RADIO_GAZETTEER_SYNC="$RADIO_GAZETTEER_SYNC" RADIO_GAZETTEER_MANIFEST_URL="$RADIO_GAZETTEER_MANIFEST_URL" python3 - "$TMP_DIR/.env" <<'PY'
import os
import sys
from pathlib import Path
path = Path(sys.argv[1])
values = {
    "RADIO_IMAGE": os.environ["RADIO_IMAGE"],
    "RADIO_RUNTIME_DIR": os.environ["RADIO_RUNTIME_DIR"],
    "RADIO_MODELS_DIR": os.environ["RADIO_MODELS_DIR"],
    "RADIO_BIND_ADDR": os.environ["RADIO_BIND_ADDR"],
    "RADIO_DNS_PRIMARY": os.environ["RADIO_DNS_PRIMARY"],
    "RADIO_DNS_SECONDARY": os.environ["RADIO_DNS_SECONDARY"],
    "ASR_BACKEND": os.environ["CLOUD_ASR_BACKEND"],
    "ASR_MODEL": os.environ["CLOUD_ASR_MODEL"],
    "RADIO_GAZETTEER_PATH": (
        "/data/gazetteer/current/hcmc_gazetteer.sqlite"
        if os.environ["RADIO_GAZETTEER_SYNC"] == "on"
        else "/app/data/hcmc_gazetteer.sqlite"
    ),
    "RADIO_GAZETTEER_MANIFEST_URL": os.environ["RADIO_GAZETTEER_MANIFEST_URL"],
}
lines = path.read_text(encoding="utf-8").splitlines()
index = {line.split("=", 1)[0]: i for i, line in enumerate(lines) if "=" in line}
for key, value in values.items():
    line = f"{key}={value}"
    if key in index:
        lines[index[key]] = line
    else:
        lines.append(line)
path.write_text("\n".join(lines) + "\n", encoding="utf-8")
PY
  tar -C "$TMP_DIR" -czf "$BUNDLE" \
    docker-compose.yml .env config tools deploy node-agent models scripts data app
}

remote_user() {
  if [ -n "$REMOTE_USER" ]; then
    printf '%s' "$REMOTE_USER"
    return 0
  fi
  if [ "$DRY_RUN" = "1" ]; then
    printf 'archlinux'
    return 0
  fi
  gcloud compute ssh "$VM" \
    --project="$PROJECT" \
    --zone="$ZONE" \
    --tunnel-through-iap \
    --command="id -un" 2>/dev/null | tr -d '\r' | tail -n 1
}

cloud_ssh() {
  local command="$1"
  if [ "$DRY_RUN" = "1" ]; then
    printf '[radio-cloud] ssh %s: %s\n' "$VM" "$command"
    return 0
  fi
  gcloud compute ssh "$VM" \
    --project="$PROJECT" \
    --zone="$ZONE" \
    --tunnel-through-iap \
    --command="$command"
}

deploy_image() {
  local user
  user="$(remote_user)"
  [ -n "$user" ] || {
    echo "[radio-cloud] could not resolve remote user" >&2
    exit 1
  }
  make_bundle
  run gcloud compute scp "$BUNDLE" "$VM:/tmp/radio-bundle.tgz" \
    --project="$PROJECT" \
    --zone="$ZONE" \
    --tunnel-through-iap
  local prepare
  prepare="sudo rm -rf '$CLOUD_DIR' && sudo mkdir -p '$CLOUD_DIR' '$DATA_MOUNT/runtime' '$DATA_MOUNT/models' && sudo tar xzf /tmp/radio-bundle.tgz -C '$CLOUD_DIR' && if [ -d '$CLOUD_DIR/models' ]; then sudo cp -a '$CLOUD_DIR/models/.' '$DATA_MOUNT/models/'; sudo rm -rf '$CLOUD_DIR/models'; fi && sudo chown -R '$user' '$CLOUD_DIR' '$DATA_MOUNT/runtime' '$DATA_MOUNT/models' && sudo ln -sfn '$DATA_MOUNT/runtime' '$CLOUD_DIR/runtime' && sudo ln -sfn '$DATA_MOUNT/models' '$CLOUD_DIR/models' && sudo gcloud auth configure-docker '$LOCATION-docker.pkg.dev' --quiet && cd '$CLOUD_DIR' && sudo docker compose --env-file '$CLOUD_DIR/.env' -f '$CLOUD_DIR/docker-compose.yml' up -d --no-build"
  cloud_ssh "$prepare"
  local attempt
  for attempt in $(seq 1 30); do
    if cloud_ssh "curl -fsS http://127.0.0.1:8090/health >/dev/null"; then
      return 0
    fi
    sleep 5
  done
  echo "[radio-cloud] health check failed on $VM" >&2
  exit 1
}

install_agent() {
  if [ "$RADIO_AGENT" = "off" ]; then
    return 0
  fi
  if [ -z "$BACKEND_URL" ]; then
    echo "[radio-cloud] BACKEND_URL is empty; skipping node agent" >&2
    return 0
  fi
  local env_string
  env_string="$(printf "BACKEND_URL=%q NODE_ID=%q NODE_LABEL=%q NODE_HOSTING=%q COMPOSE_DIR=%q COMPOSE_FILE=%q RADIO_ENGINE_ID=%q RADIO_SERVICE=%q RADIO_MODEL=%q ENABLE_VALHALLA=%q VALHALLA_ENGINE_ID=%q VALHALLA_SERVICE=%q RADIO_UID=%q RADIO_GID=%q" \
    "$BACKEND_URL" "$NODE_ID" "$NODE_LABEL" "$NODE_HOSTING" "$CLOUD_DIR" "docker-compose.yml" "$RADIO_ENGINE_ID" "radio" "$RADIO_MODEL" "$ENABLE_VALHALLA" "$VALHALLA_ENGINE_ID" "$VALHALLA_SERVICE" "1000" "1000")"
  cloud_ssh "sudo env $env_string bash '$CLOUD_DIR/node-agent/install.sh'"
}

install_monitoring() {
  if [ "$RADIO_MONITORING" = "off" ]; then
    return 0
  fi
  local user
  user="$(remote_user)"
  cloud_ssh "sudo bash '$CLOUD_DIR/tools/install_monitoring.sh' --root '$CLOUD_DIR' --user '$MONITORING_USER' --port 8090 --webhook '$RADIO_ALERT_WEBHOOK'"
}

install_gazetteer_sync() {
  if [ "$RADIO_GAZETTEER_SYNC" != "on" ]; then
    cloud_ssh "sudo bash '$CLOUD_DIR/tools/install_gazetteer_sync.sh' --uninstall" >/dev/null 2>&1 || true
    return 0
  fi
  local user
  user="$(remote_user)"
  [ -n "$RADIO_GAZETTEER_MANIFEST_URL" ] || {
    echo "[radio-cloud] gazetteer manifest URL is empty; skipping sync" >&2
    return 0
  }
  cloud_ssh "sudo -u '$user' python3 '$CLOUD_DIR/tools/gazetteer_sync.py' --root '$CLOUD_DIR' --seed-only" || true
  cloud_ssh "sudo bash '$CLOUD_DIR/tools/install_gazetteer_sync.sh' --root '$CLOUD_DIR' --user '$user' --manifest-url '$RADIO_GAZETTEER_MANIFEST_URL'"
}

deploy() {
  need_cloud
  ensure_repo
  ensure_firewall
  ensure_disk
  ensure_vm
  case "$BUILD" in
    local) build_local ;;
    cloud) build_cloud ;;
    *) echo "[radio-cloud] invalid build mode: $BUILD" >&2; exit 1 ;;
  esac
  deploy_image
  install_agent
  install_monitoring
  install_gazetteer_sync
}

remove_cloud() {
  need_cloud
  run gcloud compute instances delete "$VM" \
    --project="$PROJECT" \
    --zone="$ZONE" \
    --quiet
  if [ "${RADIO_PURGE:-off}" = "on" ]; then
    run gcloud compute disks delete "$DISK" \
      --project="$PROJECT" \
      --zone="$ZONE" \
      --quiet
  fi
}

status_cloud() {
  need_cloud
  run gcloud compute instances describe "$VM" \
    --project="$PROJECT" \
    --zone="$ZONE" \
    --format="value(status,networkInterfaces[0].networkIP)"
  cloud_ssh "curl -fsS http://127.0.0.1:8090/health" || true
}

case "$MODE" in
  deploy) deploy ;;
  remove) remove_cloud ;;
  status) status_cloud ;;
  build-local) need_cloud; ensure_repo; build_local ;;
  build-cloud) need_cloud; ensure_repo; build_cloud ;;
  *)
    echo "[radio-cloud] usage: $0 deploy|remove|status|build-local|build-cloud" >&2
    exit 1
    ;;
esac
