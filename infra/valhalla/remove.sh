#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PROJECT="${GCLOUD_PROJECT:-$(node -p "JSON.parse(require('fs').readFileSync('$ROOT/.firebaserc','utf8')).projects.default")}"
LOCATION="${TASK_QUEUE_LOCATION:-asia-southeast1}"
SERVICE="${VALHALLA_SERVICE:-valhalla}"
REPO="${VALHALLA_REPO:-valhalla}"
CONTAINER="${VALHALLA_CONTAINER:-valhalla-local}"
REFRESH_JOB="${VALHALLA_REFRESH_JOB:-valhalla-tiles-refresh}"
REFRESH_SCHEDULER="${VALHALLA_REFRESH_SCHEDULER:-valhalla-tiles-refresh}"
IMAGE_PREFIX="$LOCATION-docker.pkg.dev/$PROJECT/$REPO/valhalla-vietnam"
ENGINE_ID="${VALHALLA_ENGINE_ID:-routing-cloud}"
ENGINE_MANIFEST="$ROOT/functions/.engine-registry/$ENGINE_ID.json"
ENGINE_DEREGISTER_URL="${ENGINE_DEREGISTER_URL:-}"
TILES_BUCKET="${VALHALLA_TILES_BUCKET:-${PROJECT}-valhalla-tiles}"
TILES_PURGE="${VALHALLA_TILES_PURGE:-off}"

# shellcheck source=../../scripts/lib/gcloud-auth.sh
. "$ROOT/scripts/lib/gcloud-auth.sh"
require_gcloud_auth "valhalla" || exit 1

if command -v docker >/dev/null 2>&1 && \
  docker ps -a --format '{{.Names}}' 2>/dev/null | grep -qx "$CONTAINER"; then
  echo "[valhalla] removing local container $CONTAINER"
  docker rm -f "$CONTAINER" >/dev/null
else
  echo "[valhalla] no local container $CONTAINER, skipping"
fi

if gcloud scheduler jobs describe "$REFRESH_SCHEDULER" \
  --location="$LOCATION" --project="$PROJECT" >/dev/null 2>&1; then
  echo "[valhalla] deleting refresh scheduler $REFRESH_SCHEDULER"
  gcloud scheduler jobs delete "$REFRESH_SCHEDULER" \
    --location="$LOCATION" --project="$PROJECT" --quiet
else
  echo "[valhalla] refresh scheduler not found, skipping"
fi

if gcloud run jobs describe "$REFRESH_JOB" --region="$LOCATION" \
  --project="$PROJECT" >/dev/null 2>&1; then
  echo "[valhalla] deleting refresh job $REFRESH_JOB"
  gcloud run jobs delete "$REFRESH_JOB" --region="$LOCATION" \
    --project="$PROJECT" --quiet
else
  echo "[valhalla] refresh job not found, skipping"
fi

if gcloud run services describe "$SERVICE" --region="$LOCATION" \
  --project="$PROJECT" >/dev/null 2>&1; then
  echo "[valhalla] deleting service $SERVICE"
  gcloud run services delete "$SERVICE" --region="$LOCATION" \
    --project="$PROJECT" --platform=managed --quiet
else
  echo "[valhalla] service $SERVICE not found, skipping"
fi

if gcloud artifacts repositories describe "$REPO" \
  --location="$LOCATION" --project="$PROJECT" >/dev/null 2>&1; then
  IMAGES="$(gcloud artifacts docker images list "$IMAGE_PREFIX" \
    --include-tags --project="$PROJECT" \
    --format='value(version,tags)' 2>/dev/null || true)"
  if [ -z "$IMAGES" ]; then
    echo "[valhalla] no valhalla-vietnam images, skipping"
  else
    echo "$IMAGES" | while IFS=$'\t' read -r digest tags; do
      [ -n "$digest" ] || continue
      first_tag="${tags%%,*}"
      if [ -n "$first_tag" ]; then
        echo "[valhalla] deleting tag $first_tag"
        gcloud artifacts docker tags delete "$IMAGE_PREFIX:$first_tag" \
          --quiet
      fi
      if gcloud artifacts docker images describe "$IMAGE_PREFIX@$digest" \
        --project="$PROJECT" --quiet >/dev/null 2>&1; then
        echo "[valhalla] deleting image $digest"
        gcloud artifacts docker images delete "$IMAGE_PREFIX@$digest" \
          --quiet
      fi
    done
  fi
else
  echo "[valhalla] repository $REPO not found, skipping"
fi

ENV_FILE="$ROOT/functions/.env"
if [ -f "$ENV_FILE" ] && grep -q '^VALHALLA_URL=' "$ENV_FILE"; then
  sed -i '/^VALHALLA_URL=/d' "$ENV_FILE"
  echo "[valhalla] removed VALHALLA_URL from functions/.env"
else
  echo "[valhalla] no VALHALLA_URL in functions/.env, skipping"
fi

if [ -f "$ENGINE_MANIFEST" ]; then
  rm -f "$ENGINE_MANIFEST"
  echo "[valhalla] removed pending manifest $ENGINE_ID"
else
  echo "[valhalla] no pending manifest for $ENGINE_ID, skipping"
fi

SECRET="$(python3 -c "import json; print(json.load(open('$ROOT/functions/config/engineRegistrySecret.json')).get('secret',''))" 2>/dev/null || true)"
if [ -n "$SECRET" ]; then
  DEREGISTER_URL="$ENGINE_DEREGISTER_URL"
  if [ -z "$DEREGISTER_URL" ]; then
    API_URL="$(gcloud run services describe api --region="$LOCATION" \
      --project="$PROJECT" --format='value(status.url)' 2>/dev/null || true)"
    DEREGISTER_URL="${API_URL:+$API_URL/engines/deregister}"
  fi
  if [ -z "$DEREGISTER_URL" ]; then
    echo "[valhalla] engine deregistration pending: API URL not found" >&2
  elif curl -fsS --max-time 20 -X POST \
    -H "Content-Type: application/json" \
    -H "X-Engine-Secret: $SECRET" \
    --data "{\"engineId\":\"$ENGINE_ID\"}" "$DEREGISTER_URL" >/dev/null; then
    echo "[valhalla] engine deregistered: $ENGINE_ID"
  else
    echo "[valhalla] engine deregistration pending; deploy functions and retry" >&2
  fi
else
  echo "[valhalla] engine registry secret is empty; skipping deregistration" >&2
fi

if [ "$TILES_PURGE" = "on" ]; then
  if gcloud storage rm --recursive "gs://$TILES_BUCKET" \
    --project="$PROJECT" --quiet >/dev/null 2>&1; then
    echo "[valhalla] removed tiles bucket gs://$TILES_BUCKET"
  else
    echo "[valhalla] tiles bucket gs://$TILES_BUCKET not removed" >&2
  fi
else
  echo "[valhalla] kept tiles bucket gs://$TILES_BUCKET (VALHALLA_TILES_PURGE=on to remove)"
fi

echo "[valhalla] remove complete"
