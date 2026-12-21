#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
REPO_ROOT="$(cd "$ROOT/../.." && pwd)"
MODE="${1:-setup}"
DRY_RUN="${RADIO_GAZETTEER_DRY_RUN:-0}"
PROJECT="${GCLOUD_PROJECT:-${PROJECT:-}}"
LOCATION="${RADIO_GAZETTEER_LOCATION:-asia-southeast1}"
REPO="${RADIO_GAZETTEER_REPO:-roadassist}"
BUCKET="${RADIO_GAZETTEER_BUCKET:-${PROJECT}-radio-gazetteer}"
PREFIX="${RADIO_GAZETTEER_PREFIX:-gazetteer}"
JOB="${RADIO_GAZETTEER_JOB:-radio-gazetteer-refresh}"
SCHEDULER="${RADIO_GAZETTEER_SCHEDULER:-radio-gazetteer-refresh}"
CRON="${RADIO_GAZETTEER_CRON:-30 0 * * 0}"
TIMEZONE="${RADIO_GAZETTEER_TIMEZONE:-Asia/Ho_Chi_Minh}"
OSM_URL="${RADIO_GAZETTEER_OSM_URL:-https://download.geofabrik.de/asia/vietnam-latest.osm.pbf}"
TAG="builder-$(sha256sum "$ROOT/cloud/gazetteer/Dockerfile" "$ROOT/cloud/gazetteer/refresh.py" "$ROOT/cloud/gazetteer/requirements.txt" "$ROOT/cloud/gazetteer/setup.sh" "$ROOT/scripts/build_spatialite.py" "$ROOT/scripts/validate_spatialite.py" "$ROOT/scripts/requirements-gazetteer.txt" "$ROOT/app/geocode.py" "$ROOT/app/searchtext.py" "$ROOT/app/geodb.py" "$ROOT/app/resolver.py" "$ROOT/app/validation.py" "$ROOT/data/hcmc_boundary.json" "$ROOT/data/hcmc_admin_areas.json" "$ROOT/data/outside_region_lexicon.json" | sha256sum | cut -c1-12)"
IMAGE="${RADIO_GAZETTEER_IMAGE:-${LOCATION}-docker.pkg.dev/${PROJECT}/${REPO}/radio-gazetteer-${TAG}}"

run() {
  if [ "$DRY_RUN" = "1" ]; then
    printf '[gazetteer]'
    printf ' %q' "$@"
    printf '\n'
    return 0
  fi
  "$@"
}

need_project() {
  if [ "$DRY_RUN" = "1" ]; then
    return 0
  fi
  command -v gcloud >/dev/null || {
    echo "[gazetteer] gcloud not found" >&2
    exit 1
  }
  if [ -z "$PROJECT" ]; then
    PROJECT="$(node -p "JSON.parse(require('fs').readFileSync('$REPO_ROOT/.firebaserc','utf8')).projects.default" 2>/dev/null || true)"
  fi
  if [ -z "$PROJECT" ]; then
    echo "[gazetteer] GCLOUD_PROJECT or .firebaserc is required" >&2
    exit 1
  fi
  BUCKET="${RADIO_GAZETTEER_BUCKET:-${PROJECT}-radio-gazetteer}"
  IMAGE="${RADIO_GAZETTEER_IMAGE:-${LOCATION}-docker.pkg.dev/${PROJECT}/${REPO}/radio-gazetteer-${TAG}}"
  . "$REPO_ROOT/scripts/lib/gcloud-auth.sh"
  require_gcloud_auth "gazetteer-refresh" || exit 1
}

service_account() {
  if [ -n "${RADIO_GAZETTEER_SA:-}" ]; then
    printf '%s' "$RADIO_GAZETTEER_SA"
    return 0
  fi
  if [ "$DRY_RUN" = "1" ]; then
    printf 'radio-gazetteer@%s.iam.gserviceaccount.com' "${PROJECT:-project}"
    return 0
  fi
  local number
  number="$(gcloud projects describe "$PROJECT" --format='value(projectNumber)')"
  printf '%s-compute@developer.gserviceaccount.com' "$number"
}

ensure_repo() {
  if [ "$DRY_RUN" = "1" ]; then
    echo "[gazetteer] ensure Artifact Registry $REPO in $LOCATION"
    return 0
  fi
  if gcloud artifacts repositories describe "$REPO" \
    --location="$LOCATION" --project="$PROJECT" >/dev/null 2>&1; then
    return 0
  fi
  run gcloud artifacts repositories create "$REPO" \
    --repository-format=docker \
    --location="$LOCATION" \
    --project="$PROJECT" \
    --description="RoadAssist container images" \
    --quiet
}

ensure_bucket() {
  local service_account="$1"
  if [ "$DRY_RUN" = "1" ]; then
    echo "[gazetteer] ensure public bucket gs://$BUCKET"
    return 0
  fi
  if ! gcloud storage buckets describe "gs://$BUCKET" --project="$PROJECT" >/dev/null 2>&1; then
    run gcloud storage buckets create "gs://$BUCKET" \
      --project="$PROJECT" \
      --location="$LOCATION" \
      --uniform-bucket-level-access
  fi
  run gcloud storage buckets add-iam-policy-binding "gs://$BUCKET" \
    --member="serviceAccount:$service_account" \
    --role="roles/storage.objectAdmin" \
    --project="$PROJECT" >/dev/null
  run gcloud storage buckets add-iam-policy-binding "gs://$BUCKET" \
    --member=allUsers \
    --role="roles/storage.objectViewer" \
    --project="$PROJECT" >/dev/null
}

ensure_job() {
  local service_account="$1"
  local env="GAZETTEER_OSM_URL=$OSM_URL,GAZETTEER_BUCKET=$BUCKET,GAZETTEER_PREFIX=$PREFIX,GAZETTEER_ADMIN_AREAS=/app/data/hcmc_admin_areas.json,GAZETTEER_MIN_ENTRIES=30000,GAZETTEER_MAX_AMBIGUOUS_RATIO=0.15,GAZETTEER_MAX_ENTRY_DROP=0.10,GAZETTEER_PUBLISH_CURRENT=${RADIO_GAZETTEER_PUBLISH_CURRENT:-1}"
  if [ "$DRY_RUN" = "1" ]; then
    echo "[gazetteer] ensure Cloud Run job $JOB with image $IMAGE"
    return 0
  fi
  if gcloud run jobs describe "$JOB" --region="$LOCATION" --project="$PROJECT" >/dev/null 2>&1; then
    run gcloud run jobs update "$JOB" \
      --image="$IMAGE" \
      --region="$LOCATION" \
      --project="$PROJECT" \
      --service-account="$service_account" \
      --memory=4Gi \
      --cpu=2 \
      --task-timeout=1800s \
      --max-retries=1 \
      --set-env-vars="$env" \
      --quiet
  else
    run gcloud run jobs create "$JOB" \
      --image="$IMAGE" \
      --region="$LOCATION" \
      --project="$PROJECT" \
      --service-account="$service_account" \
      --memory=4Gi \
      --cpu=2 \
      --task-timeout=1800s \
      --max-retries=1 \
      --set-env-vars="$env" \
      --quiet
  fi
}

ensure_scheduler() {
  local service_account="$1"
  if [ "$DRY_RUN" = "1" ]; then
    echo "[gazetteer] ensure scheduler $SCHEDULER at $CRON $TIMEZONE"
    return 0
  fi
  gcloud projects add-iam-policy-binding "$PROJECT" \
    --member="serviceAccount:$service_account" \
    --role="roles/run.developer" \
    --quiet >/dev/null
  local uri="https://run.googleapis.com/v2/projects/$PROJECT/locations/$LOCATION/jobs/$JOB:run"
  if gcloud scheduler jobs describe "$SCHEDULER" --location="$LOCATION" --project="$PROJECT" >/dev/null 2>&1; then
    run gcloud scheduler jobs update http "$SCHEDULER" \
      --location="$LOCATION" \
      --project="$PROJECT" \
      --schedule="$CRON" \
      --time-zone="$TIMEZONE" \
      --uri="$uri" \
      --http-method=POST \
      --oauth-service-account-email="$service_account" \
      --message-body="{}" \
      --quiet
  else
    run gcloud scheduler jobs create http "$SCHEDULER" \
      --location="$LOCATION" \
      --project="$PROJECT" \
      --schedule="$CRON" \
      --time-zone="$TIMEZONE" \
      --uri="$uri" \
      --http-method=POST \
      --oauth-service-account-email="$service_account" \
      --message-body="{}" \
      --quiet
  fi
}

build_image() {
  ensure_repo
  if [ "$DRY_RUN" = "1" ]; then
    echo "[gazetteer] docker build -t $IMAGE $ROOT"
    return 0
  fi
  command -v docker >/dev/null || {
    echo "[gazetteer] docker not found" >&2
    exit 1
  }
  run gcloud auth configure-docker "$LOCATION-docker.pkg.dev" --quiet
  run docker build --platform=linux/amd64 -f "$ROOT/cloud/gazetteer/Dockerfile" -t "$IMAGE" "$ROOT"
  run docker run --rm --entrypoint python3 "$IMAGE" -c "import sqlite3, osmium, google.cloud.storage; from app.geodb import load_spatialite; c=sqlite3.connect(':memory:'); print(load_spatialite(c), c.execute('select spatialite_version()').fetchone())"
  run docker push "$IMAGE"
}

run_now() {
  run gcloud run jobs execute "$JOB" \
    --region="$LOCATION" \
    --project="$PROJECT" \
    --wait
}

status() {
  need_project
  run gcloud run jobs describe "$JOB" \
    --region="$LOCATION" \
    --project="$PROJECT" \
    --format='value(name,status.lastConditionType)'
  run gcloud scheduler jobs describe "$SCHEDULER" \
    --location="$LOCATION" \
    --project="$PROJECT" \
    --format='value(name,state,schedule,timeZone)'
  echo "manifest: https://storage.googleapis.com/$BUCKET/$PREFIX/current/manifest.json"
}

remove() {
  need_project
  run gcloud scheduler jobs delete "$SCHEDULER" \
    --location="$LOCATION" \
    --project="$PROJECT" \
    --quiet
  run gcloud run jobs delete "$JOB" \
    --region="$LOCATION" \
    --project="$PROJECT" \
    --quiet
}

case "$MODE" in
  setup)
    need_project
    service_account="$(service_account)"
    build_image
    ensure_bucket "$service_account"
    ensure_job "$service_account"
    ensure_scheduler "$service_account"
    run_now
    ;;
  build)
    need_project
    run_now
    ;;
  image)
    need_project
    build_image
    ;;
  status)
    status
    ;;
  remove)
    remove
    ;;
  *)
    echo "usage: $(basename "$0") [setup|build|image|status|remove]" >&2
    exit 1
    ;;
esac

echo "gazetteer manifest: https://storage.googleapis.com/$BUCKET/$PREFIX/current/manifest.json"
