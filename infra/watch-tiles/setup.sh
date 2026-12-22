#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MODE="${1:-}"
PROJECT="${GCLOUD_PROJECT:-${PROJECT:-}}"
LOCATION="${WATCH_TILES_LOCATION:-asia-southeast1}"
REPO="${WATCH_TILES_REPO:-roadassist}"
PREFIX="${WATCH_TILES_PREFIX:-watch-tiles}"
JOB="${WATCH_TILES_JOB:-watch-tiles-refresh}"
SCHEDULER="${WATCH_TILES_SCHEDULER:-watch-tiles-refresh}"
CRON="${WATCH_TILES_CRON:-0 4 * * 0}"
TIMEZONE="${WATCH_TILES_TIMEZONE:-Asia/Ho_Chi_Minh}"
WATCH_OSM_URL="${WATCH_TILES_OSM_URL:-https://download.geofabrik.de/asia/vietnam-latest.osm.pbf}"
THEMES="${WATCH_TILES_THEMES:-light,dark}"
ZMIN="${WATCH_TILES_ZMIN:-14}"
ZMAX="${WATCH_TILES_ZMAX:-17}"
BUCKET="${WATCH_TILES_BUCKET:-}"
PI_TARGET="${WATCH_TILES_PI_TARGET:-archlinux@192.168.50.237}"
PI_ROOT="${WATCH_TILES_PI_ROOT:-/home/archlinux/roadassist-watch-tiles}"
PI_KEY="${WATCH_TILES_SSH_KEY:-$HOME/.ssh/roadassist_pi}"
LOCAL_BUILD="${WATCH_TILES_LOCAL_BUILD:-0}"
KEEP_VERSIONS="${WATCH_TILES_KEEP_VERSIONS:-4}"
PI_SCOPE="${WATCH_TILES_SYSTEMD_SCOPE:-system}"
DRY_RUN="${WATCH_TILES_DRY_RUN:-0}"

usage() {
  echo "usage: $(basename "$0") <setup|build|image|status|remove|pi-install|pi-sync|pi-status|pi-remove> [--purge]" >&2
}

die() {
  echo "[watch-tiles] $*" >&2
  exit 1
}

run() {
  if [ "$DRY_RUN" = "1" ]; then
    printf '[watch-tiles]'
    printf ' %q' "$@"
    printf '\n'
    return 0
  fi
  "$@"
}

resolve_project() {
  if [ -z "$PROJECT" ]; then
    PROJECT="$(node -p "JSON.parse(require('fs').readFileSync('$ROOT/../../.firebaserc','utf8')).projects.default" 2>/dev/null || true)"
  fi
  if [ -z "$BUCKET" ] && [ -n "$PROJECT" ]; then
    BUCKET="${PROJECT}-watch-tiles"
  fi
}

need_project() {
  resolve_project
  if [ "$DRY_RUN" = "1" ]; then
    return 0
  fi
  command -v gcloud >/dev/null || die "gcloud not found"
  [ -n "$PROJECT" ] || die "GCLOUD_PROJECT or .firebaserc is required"
  [ -n "$BUCKET" ] || die "WATCH_TILES_BUCKET or project is required"
  . "$ROOT/../../scripts/lib/gcloud-auth.sh"
  require_gcloud_auth "watch-tiles" || exit 1
}

manifest_url() {
  resolve_project
  if [ -n "${WATCH_TILES_MANIFEST_URL:-}" ]; then
    printf '%s' "$WATCH_TILES_MANIFEST_URL"
  else
    printf 'https://storage.googleapis.com/%s/%s/current/manifest.json' "$BUCKET" "$PREFIX"
  fi
}

image_tag() {
  local digest
  digest="$(cat "$ROOT/build/Dockerfile" "$ROOT/build/build.py" "$ROOT/build/render.html" \
    "$ROOT/build/style-light.json" "$ROOT/build/style-dark.json" "$ROOT/data/hcmc_boundary.json" \
    | sha256sum | cut -c1-12)"
  printf '%s' "${LOCATION}-docker.pkg.dev/${PROJECT}/${REPO}/watch-tiles-${digest}"
}

service_account() {
  if [ -n "${WATCH_TILES_SA:-}" ]; then
    printf '%s' "$WATCH_TILES_SA"
    return 0
  fi
  if [ "$DRY_RUN" = "1" ]; then
    printf 'watch-tiles@%s.iam.gserviceaccount.com' "${PROJECT:-project}"
    return 0
  fi
  local number
  number="$(gcloud projects describe "$PROJECT" --format='value(projectNumber)')"
  printf '%s-compute@developer.gserviceaccount.com' "$number"
}

ensure_repo() {
  if [ "$DRY_RUN" = "1" ]; then
    echo "[watch-tiles] ensure Artifact Registry $REPO in $LOCATION"
    return 0
  fi
  if gcloud artifacts repositories describe "$REPO" --location="$LOCATION" --project="$PROJECT" >/dev/null 2>&1; then
    return 0
  fi
  run gcloud artifacts repositories create "$REPO" \
    --repository-format=docker --location="$LOCATION" --project="$PROJECT" \
    --description="RoadAssist container images" --quiet
}

ensure_bucket() {
  local sa="$1"
  if [ "$DRY_RUN" = "1" ]; then
    echo "[watch-tiles] ensure public bucket gs://$BUCKET"
    return 0
  fi
  if ! gcloud storage buckets describe "gs://$BUCKET" --project="$PROJECT" >/dev/null 2>&1; then
    run gcloud storage buckets create "gs://$BUCKET" --project="$PROJECT" \
      --location="$LOCATION" --uniform-bucket-level-access
  fi
  run gcloud storage buckets add-iam-policy-binding "gs://$BUCKET" \
    --member="serviceAccount:$sa" --role="roles/storage.objectAdmin" --project="$PROJECT" >/dev/null
  run gcloud storage buckets add-iam-policy-binding "gs://$BUCKET" \
    --member=allUsers --role="roles/storage.objectViewer" --project="$PROJECT" >/dev/null
}

build_image() {
  resolve_project
  need_project
  local image
  image="$(image_tag)"
  ensure_repo
  if [ "$DRY_RUN" = "1" ]; then
    echo "[watch-tiles] docker build $image"
    return 0
  fi
  command -v docker >/dev/null || die "docker not found"
  if [ "$LOCAL_BUILD" = "1" ]; then
    run docker build --platform=linux/amd64 -f "$ROOT/build/Dockerfile" -t "$image" "$ROOT"
    run gcloud auth configure-docker "${LOCATION}-docker.pkg.dev" --quiet
    run docker push "$image"
  else
    run gcloud builds submit "$ROOT" \
      --config="$ROOT/cloudbuild.yaml" \
      --substitutions="_IMAGE=$image" \
      --project="$PROJECT" \
      --quiet
  fi
}

ensure_job() {
  local sa="$1"
  local image="$2"
  local env="WATCH_TILES_OSM_URL=$WATCH_OSM_URL@WATCH_TILES_THEMES=$THEMES@WATCH_TILES_ZMIN=$ZMIN@WATCH_TILES_ZMAX=$ZMAX@WATCH_TILES_BUCKET=$BUCKET@WATCH_TILES_PREFIX=$PREFIX@WATCH_TILES_PUBLIC_BASE=https://storage.googleapis.com/$BUCKET/$PREFIX@WATCH_TILES_KEEP_VERSIONS=$KEEP_VERSIONS"
  if [ "$DRY_RUN" = "1" ]; then
    echo "[watch-tiles] ensure Cloud Run job $JOB with image $image"
    return 0
  fi
  if gcloud run jobs describe "$JOB" --region="$LOCATION" --project="$PROJECT" >/dev/null 2>&1; then
    run gcloud run jobs update "$JOB" --image="$image" --region="$LOCATION" --project="$PROJECT" \
      --service-account="$sa" --memory="${WATCH_TILES_MEMORY:-16Gi}" --cpu="${WATCH_TILES_CPU:-8}" \
      --task-timeout="${WATCH_TILES_TIMEOUT:-7200s}" --max-retries=1 --set-env-vars="^@^$env" --quiet
  else
    run gcloud run jobs create "$JOB" --image="$image" --region="$LOCATION" --project="$PROJECT" \
      --service-account="$sa" --memory="${WATCH_TILES_MEMORY:-16Gi}" --cpu="${WATCH_TILES_CPU:-8}" \
      --task-timeout="${WATCH_TILES_TIMEOUT:-7200s}" --max-retries=1 --set-env-vars="^@^$env" --quiet
  fi
}

ensure_scheduler() {
  local sa="$1"
  if [ "$DRY_RUN" = "1" ]; then
    echo "[watch-tiles] ensure scheduler $SCHEDULER at $CRON $TIMEZONE"
    return 0
  fi
  gcloud projects add-iam-policy-binding "$PROJECT" \
    --member="serviceAccount:$sa" --role="roles/run.developer" --quiet >/dev/null
  local uri="https://run.googleapis.com/v2/projects/$PROJECT/locations/$LOCATION/jobs/$JOB:run"
  if gcloud scheduler jobs describe "$SCHEDULER" --location="$LOCATION" --project="$PROJECT" >/dev/null 2>&1; then
    run gcloud scheduler jobs update http "$SCHEDULER" --location="$LOCATION" --project="$PROJECT" \
      --schedule="$CRON" --time-zone="$TIMEZONE" --uri="$uri" --http-method=POST \
      --oauth-service-account-email="$sa" --message-body="{}" --quiet
  else
    run gcloud scheduler jobs create http "$SCHEDULER" --location="$LOCATION" --project="$PROJECT" \
      --schedule="$CRON" --time-zone="$TIMEZONE" --uri="$uri" --http-method=POST \
      --oauth-service-account-email="$sa" --message-body="{}" --quiet
  fi
}

cloud_setup() {
  need_project
  local sa
  sa="$(service_account)"
  build_image
  local image
  image="$(image_tag)"
  ensure_bucket "$sa"
  ensure_job "$sa" "$image"
  ensure_scheduler "$sa"
  run gcloud run jobs execute "$JOB" --region="$LOCATION" --project="$PROJECT" --wait
  echo "watch tiles manifest: $(manifest_url)"
}

cloud_build() {
  need_project
  run gcloud run jobs execute "$JOB" --region="$LOCATION" --project="$PROJECT" --wait
}

cloud_status() {
  need_project
  run gcloud run jobs describe "$JOB" --region="$LOCATION" --project="$PROJECT" \
    --format='value(name,status.lastConditionType)'
  run gcloud scheduler jobs describe "$SCHEDULER" --location="$LOCATION" --project="$PROJECT" \
    --format='value(name,state,schedule,timeZone)'
  echo "manifest: $(manifest_url)"
}

cloud_remove() {
  need_project
  run gcloud scheduler jobs delete "$SCHEDULER" --location="$LOCATION" --project="$PROJECT" --quiet || true
  run gcloud run jobs delete "$JOB" --region="$LOCATION" --project="$PROJECT" --quiet || true
  if [ "${WATCH_TILES_PURGE:-off}" = "on" ]; then
    run gcloud storage rm --recursive "gs://$BUCKET/$PREFIX" --project="$PROJECT" --quiet || true
  else
    echo "[watch-tiles] kept gs://$BUCKET/$PREFIX"
  fi
}

ssh_pi() {
  ssh -i "$PI_KEY" -o BatchMode=yes -o ConnectTimeout=10 "$PI_TARGET" "$@"
}

scp_pi() {
  scp -q -i "$PI_KEY" -o BatchMode=yes "$@"
}

rsync_pi() {
  rsync -az --delete -e "ssh -i $PI_KEY -o BatchMode=yes" "$@"
}

pi_install() {
  local url
  url="$(manifest_url)"
  [ -n "$url" ] || die "manifest URL is required"
  ssh_pi "mkdir -p '$PI_ROOT/pi' '$PI_ROOT/tools' '$PI_ROOT/runtime/watch-tiles/versions'"
  rsync_pi --exclude '__pycache__' --exclude '*.pyc' "$ROOT/pi/" "$PI_TARGET:$PI_ROOT/pi/"
  rsync_pi --exclude '__pycache__' --exclude '*.pyc' --exclude '.venv' "$ROOT/tools/" "$PI_TARGET:$PI_ROOT/tools/"
  scp_pi "$ROOT/README.md" "$PI_TARGET:$PI_ROOT/README.md"
  if [ "$DRY_RUN" = "1" ]; then
    echo "[watch-tiles] ssh $PI_TARGET install units for $url"
    return 0
  fi
  local webhook="${WATCH_TILES_ALERT_WEBHOOK:-}"
  if [ "$PI_SCOPE" = "user" ]; then
    ssh_pi "bash '$PI_ROOT/pi/install_pi.sh' --root '$PI_ROOT' --user '${WATCH_TILES_SERVICE_USER:-archlinux}' --manifest-url '$url' --webhook '$webhook' --scope user"
  else
    ssh -tt -i "$PI_KEY" -o BatchMode=yes "$PI_TARGET" \
      "sudo bash '$PI_ROOT/pi/install_pi.sh' --root '$PI_ROOT' --user '${WATCH_TILES_SERVICE_USER:-archlinux}' --manifest-url '$url' --webhook '$webhook' --scope system"
  fi
  ssh_pi "python3 '$PI_ROOT/pi/watch_tiles_sync.py' --root '$PI_ROOT' --manifest-url '$url' --keep 2"
}

pi_sync() {
  local url
  url="$(manifest_url)"
  [ -n "$url" ] || die "manifest URL is required"
  ssh_pi "python3 '$PI_ROOT/pi/watch_tiles_sync.py' --root '$PI_ROOT' --manifest-url '$url' --keep 2"
}

pi_status() {
  ssh_pi "python3 - <<'PY'
import json, os, subprocess
from pathlib import Path
root = Path('$PI_ROOT/runtime/watch-tiles')
state = root / 'state.json'
print('state:', state.read_text() if state.exists() else 'missing')
current = root / 'current'
print('current:', os.readlink(current) if current.is_symlink() else 'missing')
if current.exists():
    for theme in ('light', 'dark'):
        p = (current / theme).resolve()
        n = sum(1 for _ in p.rglob('*.webp')) if p.exists() else 0
        print(theme, n)
cmd = ['systemctl','--user','is-active','watch-tiles-sync.timer'] if '$PI_SCOPE' == 'user' else ['systemctl','is-active','watch-tiles-sync.timer']
print(subprocess.run(cmd, capture_output=True, text=True).stdout.strip())
PY"
}

pi_remove() {
  local purge="${1:-}"
  if [ "$PI_SCOPE" = "user" ]; then
    ssh_pi "bash '$PI_ROOT/pi/install_pi.sh' --root '$PI_ROOT' --uninstall --scope user"
  else
    ssh -tt -i "$PI_KEY" -o BatchMode=yes "$PI_TARGET" \
      "sudo bash '$PI_ROOT/pi/install_pi.sh' --root '$PI_ROOT' --uninstall --scope system"
  fi
  if [ "$purge" = "--purge" ]; then
    ssh_pi "rm -rf '$PI_ROOT/runtime/watch-tiles'"
  fi
  echo "[watch-tiles] removed Pi sync units; tile data kept unless --purge"
}

case "$MODE" in
  setup)
    cloud_setup
    ;;
  build)
    cloud_build
    ;;
  image)
    build_image
    ;;
  status)
    cloud_status
    ;;
  remove)
    cloud_remove
    ;;
  pi-install)
    pi_install
    ;;
  pi-sync)
    pi_sync
    ;;
  pi-status)
    pi_status
    ;;
  pi-remove)
    pi_remove "${2:-}"
    ;;
  -h|--help|"")
    usage
    exit 0
    ;;
  *)
    usage
    exit 1
    ;;
esac
