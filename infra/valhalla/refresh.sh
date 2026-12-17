#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
. "$ROOT/scripts/lib/gcloud-auth.sh"
require_gcloud_auth "valhalla-refresh" || exit 1

PROJECT="${GCLOUD_PROJECT:-$(node -p "JSON.parse(require('fs').readFileSync('$ROOT/.firebaserc','utf8')).projects.default")}"
LOCATION="${TASK_QUEUE_LOCATION:-asia-southeast1}"
REPO="${VALHALLA_REPO:-valhalla}"
BUCKET="${VALHALLA_TILES_BUCKET:-${PROJECT}-valhalla-tiles}"
PUBLIC_BUCKET="${VALHALLA_PUBLIC_BUCKET:-${BUCKET}-public}"
PREFIX="${VALHALLA_TILES_PREFIX:-tiles}"
PUBLIC_PREFIX="${VALHALLA_PUBLIC_PREFIX:-current}"
JOB="${VALHALLA_REFRESH_JOB:-valhalla-tiles-refresh}"
SCHEDULER="${VALHALLA_REFRESH_SCHEDULER:-valhalla-tiles-refresh}"
CRON="${VALHALLA_REFRESH_CRON:-0 3 * * 0}"
TIMEZONE="${VALHALLA_REFRESH_TIMEZONE:-Asia/Ho_Chi_Minh}"
OSM_URL="${VALHALLA_OSM_URL:-https://download.geofabrik.de/asia/vietnam-latest.osm.pbf}"
PROJECT_NUMBER="$(gcloud projects describe "$PROJECT" --format='value(projectNumber)')"
RUNTIME_SA="${VALHALLA_REFRESH_SA:-${PROJECT_NUMBER}-compute@developer.gserviceaccount.com}"
BUILDER_TAG="builder-$(sha256sum "$ROOT/infra/valhalla/Dockerfile.builder" | cut -c1-12)"
BUILDER_IMAGE="$LOCATION-docker.pkg.dev/$PROJECT/$REPO/valhalla-$BUILDER_TAG"
MODE="${1:-setup}"

ensure_repo() {
  gcloud artifacts repositories describe "$REPO" \
    --location="$LOCATION" --project="$PROJECT" >/dev/null 2>&1 || \
    gcloud artifacts repositories create "$REPO" \
      --repository-format=docker --location="$LOCATION" \
      --project="$PROJECT" --quiet
}

ensure_bucket() {
  for bucket in "$BUCKET" "$PUBLIC_BUCKET"; do
    if ! gcloud storage buckets describe "gs://$bucket" --project="$PROJECT" >/dev/null 2>&1; then
      gcloud storage buckets create "gs://$bucket" \
        --project="$PROJECT" --location="$LOCATION" --uniform-bucket-level-access
    fi
    gcloud storage buckets add-iam-policy-binding "gs://$bucket" \
      --member="serviceAccount:$RUNTIME_SA" \
      --role="roles/storage.objectAdmin" --project="$PROJECT" >/dev/null
  done
  gcloud storage buckets add-iam-policy-binding "gs://$PUBLIC_BUCKET" \
    --member="allUsers" --role="roles/storage.objectViewer" \
    --project="$PROJECT" >/dev/null
}

ensure_job() {
  local env="VALHALLA_OSM_URL=$OSM_URL,VALHALLA_TILES_BUCKET=$BUCKET,VALHALLA_PUBLIC_BUCKET=$PUBLIC_BUCKET,VALHALLA_TILES_PREFIX=$PREFIX,VALHALLA_PUBLIC_PREFIX=$PUBLIC_PREFIX"
  if gcloud run jobs describe "$JOB" --region="$LOCATION" --project="$PROJECT" >/dev/null 2>&1; then
    gcloud run jobs update "$JOB" --image="$BUILDER_IMAGE" --region="$LOCATION" \
      --project="$PROJECT" --service-account="$RUNTIME_SA" \
      --memory=16Gi --cpu=8 --task-timeout=2h --max-retries=1 \
      --set-env-vars="$env" --quiet
  else
    gcloud run jobs create "$JOB" --image="$BUILDER_IMAGE" --region="$LOCATION" \
      --project="$PROJECT" --service-account="$RUNTIME_SA" \
      --memory=16Gi --cpu=8 --task-timeout=2h --max-retries=1 \
      --set-env-vars="$env" --quiet
  fi
}

ensure_scheduler() {
  gcloud projects add-iam-policy-binding "$PROJECT" \
    --member="serviceAccount:$RUNTIME_SA" --role="roles/run.developer" \
    --quiet >/dev/null
  local uri="https://run.googleapis.com/v2/projects/$PROJECT/locations/$LOCATION/jobs/$JOB:run"
  if gcloud scheduler jobs describe "$SCHEDULER" --location="$LOCATION" --project="$PROJECT" >/dev/null 2>&1; then
    gcloud scheduler jobs update http "$SCHEDULER" --location="$LOCATION" \
      --project="$PROJECT" --schedule="$CRON" --time-zone="$TIMEZONE" \
      --uri="$uri" --http-method=POST --oauth-service-account-email="$RUNTIME_SA" \
      --message-body="{}" --quiet
  else
    gcloud scheduler jobs create http "$SCHEDULER" --location="$LOCATION" \
      --project="$PROJECT" --schedule="$CRON" --time-zone="$TIMEZONE" \
      --uri="$uri" --http-method=POST --oauth-service-account-email="$RUNTIME_SA" \
      --message-body="{}" --quiet
  fi
}

build_builder() {
  ensure_repo
  gcloud auth configure-docker "$LOCATION-docker.pkg.dev" --quiet
  docker build -f "$ROOT/infra/valhalla/Dockerfile.builder" \
    -t "$BUILDER_IMAGE" "$ROOT/infra/valhalla"
  docker push "$BUILDER_IMAGE"
}

run_now() {
  gcloud run jobs execute "$JOB" --region="$LOCATION" \
    --project="$PROJECT" --wait
}

case "$MODE" in
  setup)
    build_builder
    ensure_bucket
    ensure_job
    ensure_scheduler
    run_now
    ;;
  build)
    run_now
    ;;
  *)
    echo "usage: $(basename "$0") [setup|build]" >&2
    exit 1
    ;;
esac

echo "valhalla tiles bucket: gs://$BUCKET/$PREFIX/current/tiles.tar"
echo "valhalla public current: https://storage.googleapis.com/$PUBLIC_BUCKET/$PUBLIC_PREFIX/manifest.json"
