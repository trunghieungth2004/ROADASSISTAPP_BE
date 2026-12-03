#!/usr/bin/env bash
set -euo pipefail

usage() {
  echo "usage: $(basename "$0") [-cb | -cl | -ll]"
  echo "  -cb  cloud build: build the engine image on the Cloud, deploy on the Cloud"
  echo "  -cl  cloud local: build the engine image on this machine, deploy on the Cloud"
  echo "  -ll  local local: build the engine image on this machine, run it locally"
  echo "  VALHALLA_DATA_REFRESH=on  use GCS tiles + weekly refresh job (local/deploy modes)"
}

FLAG_MODE=""
case "${1:-}" in
  -cb) FLAG_MODE=cloud;;
  -cl) FLAG_MODE=local;;
  -ll) FLAG_MODE=dev;;
  -h|--help)
    usage
    exit 0
    ;;
  -*) echo "[valhalla] unknown option '$1'" >&2; usage; exit 1;;
esac
if [ "$#" -gt 1 ]; then
  echo "[valhalla] too many arguments" >&2
  usage
  exit 1
fi

if [ "${SKIP_VALHALLA_SETUP:-}" = "1" ] || [ "${SKIP_OSRM_SETUP:-}" = "1" ]; then
  echo "[valhalla] setup skipped (SKIP_VALHALLA_SETUP/SKIP_OSRM_SETUP=1)"
  exit 0
fi

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PROJECT="${GCLOUD_PROJECT:-$(node -p "JSON.parse(require('fs').readFileSync('$ROOT/.firebaserc','utf8')).projects.default")}"
LOCATION="${TASK_QUEUE_LOCATION:-asia-southeast1}"
SERVICE="${VALHALLA_SERVICE:-valhalla}"
REPO="${VALHALLA_REPO:-valhalla}"
OSM_URL="${VALHALLA_OSM_URL:-https://download.geofabrik.de/asia/vietnam-latest.osm.pbf}"
CONTAINER="${VALHALLA_CONTAINER:-valhalla-local}"
PORT="${VALHALLA_PORT:-8002}"
DATA_REFRESH="${VALHALLA_DATA_REFRESH:-off}"
TILES_BUCKET="${VALHALLA_TILES_BUCKET:-${PROJECT}-valhalla-tiles}"
TILES_PREFIX="${VALHALLA_TILES_PREFIX:-tiles}"
ENGINE_ID="${VALHALLA_ENGINE_ID:-routing-cloud}"
ENGINE_REGISTRY_URL="${ENGINE_REGISTRY_URL:-}"
ENGINE_MANIFEST_DIR="$ROOT/functions/.engine-registry"
ENGINE_MANIFEST="$ENGINE_MANIFEST_DIR/$ENGINE_ID.json"

MODE="${FLAG_MODE:-${VALHALLA_MODE:-}}"
if [ -z "$MODE" ]; then
  if [ -t 0 ]; then
    echo "[valhalla] select engine mode:"
    echo "  1) cloud - Cloud Build image + Cloud Run engine (default, -cb)"
    echo "  2) local - local docker build + push + Cloud Run engine (-cl)"
    echo "  3) dev   - local docker build + local valhalla container (-ll)"
    read -rp "[valhalla] mode [1/2/3, default 1]: " CHOICE || CHOICE=""
    case "${CHOICE:-}" in
      2) MODE=local;;
      3) MODE=dev;;
      *) MODE=cloud;;
    esac
  else
    MODE=cloud
    echo "[valhalla] non-interactive, defaulting to mode: cloud"
  fi
fi
case "$MODE" in
  cloud|local|dev) ;;
  *) echo "[valhalla] invalid VALHALLA_MODE='$MODE' (want cloud|local|dev)" >&2; exit 1;;
esac
case "$DATA_REFRESH" in
  on|off) ;;
  *) echo "[valhalla] invalid VALHALLA_DATA_REFRESH='$DATA_REFRESH' (want on|off)" >&2; exit 1;;
esac
if [ "$DATA_REFRESH" = "on" ] && [ "$MODE" != "local" ]; then
  echo "[valhalla] data refresh currently requires -cl (local build, cloud deploy)" >&2
  exit 1
fi
if [ "$DATA_REFRESH" = "on" ] && [ "$TILES_PREFIX" != "tiles" ]; then
  echo "[valhalla] data refresh requires VALHALLA_TILES_PREFIX=tiles" >&2
  exit 1
fi
echo "[valhalla] mode: $MODE data-refresh: $DATA_REFRESH"

ENGINE_DOCKERFILE="$ROOT/infra/valhalla/Dockerfile"
if [ "$DATA_REFRESH" = "on" ]; then
  ENGINE_DOCKERFILE="$ROOT/infra/valhalla/Dockerfile.engine"
fi
TAG="vietnam-$(sha256sum "$ENGINE_DOCKERFILE" | cut -c1-12)"
IMAGE_PREFIX="$LOCATION-docker.pkg.dev/$PROJECT/$REPO/valhalla-vietnam"
IMAGE="$IMAGE_PREFIX:$TAG"
PBF="$ROOT/infra/valhalla/region.osm.pbf"

write_engine_manifest() {
  mkdir -p "$ENGINE_MANIFEST_DIR"
  python3 - "$ENGINE_MANIFEST" "$ENGINE_ID" "$SERVICE" "$LOCATION" "$URL" "$IMAGE" "$TAG" <<'PY'
import json, sys
path, engine_id, service, region, url, image, version = sys.argv[1:]
with open(path, "w", encoding="utf-8") as handle:
    json.dump({
        "engineId": engine_id,
        "kind": "ROUTING",
        "hosting": "CLOUD_RUN",
        "control": "GCP",
        "service": service,
        "region": region,
        "url": url,
        "image": image,
        "version": version,
    }, handle, indent=2)
PY
}

register_engine() {
  write_engine_manifest
  local secret
  secret="$(python3 -c "import json; print(json.load(open('$ROOT/functions/config/engineRegistrySecret.json')).get('secret',''))" 2>/dev/null || true)"
  if [ -z "$secret" ]; then
    echo "[valhalla] engine registration pending: fill functions/config/engineRegistrySecret.json" >&2
    return 0
  fi
  local url="$ENGINE_REGISTRY_URL"
  if [ -z "$url" ]; then
    local api_url
    api_url="$(gcloud run services describe api --region="$LOCATION" \
      --project="$PROJECT" --format='value(status.url)' 2>/dev/null || true)"
    url="${api_url:+$api_url/engines/register}"
  fi
  if [ -z "$url" ]; then
    echo "[valhalla] engine registration pending: API URL not found" >&2
    return 0
  fi
  if curl -fsS --max-time 20 -X POST \
    -H "Content-Type: application/json" \
    -H "X-Engine-Secret: $secret" \
    --data-binary "@$ENGINE_MANIFEST" "$url" >/dev/null; then
    echo "[valhalla] engine registered: $ENGINE_ID"
    rm -f "$ENGINE_MANIFEST"
  else
    echo "[valhalla] engine registration pending; deploy:all will replay $ENGINE_MANIFEST" >&2
  fi
}

fetch_pbf() {
  echo "[valhalla] fetching $OSM_URL"
  curl -fSL --retry 5 --retry-all-errors -C - -o "$PBF" "$OSM_URL"
  curl -fsSL -o "$PBF.md5" "$OSM_URL.md5"
  want="$(awk '{print $1}' "$PBF.md5")"
  got="$(md5sum "$PBF" | awk '{print $1}')"
  if [ "$want" != "$got" ]; then
    echo "[valhalla] checksum mismatch for region.osm.pbf, removing download" >&2
    rm -f "$PBF" "$PBF.md5"
    exit 1
  fi
  echo "[valhalla] checksum OK"
}

if [ "$MODE" != "dev" ]; then
  # shellcheck source=../../scripts/lib/gcloud-auth.sh
  . "$ROOT/scripts/lib/gcloud-auth.sh"
  require_gcloud_auth "valhalla" || exit 1
fi

if [ "$MODE" != "cloud" ]; then
  command -v docker >/dev/null || { echo "[valhalla] docker not found (needed for mode $MODE)" >&2; exit 1; }
  command -v curl >/dev/null || { echo "[valhalla] curl not found (needed for mode $MODE)" >&2; exit 1; }
  command -v md5sum >/dev/null || { echo "[valhalla] md5sum not found (needed for mode $MODE)" >&2; exit 1; }
  FREE_GB="$(df -BG --output=avail "$ROOT" | tail -1 | tr -dc '0-9')"
  if [ "${FREE_GB:-0}" -lt 6 ]; then
    echo "[valhalla] only ${FREE_GB:-0}G free on $ROOT, need 6G+ for a local build. Free space ('docker system prune') and retry." >&2
    exit 1
  fi
  if [ "$DATA_REFRESH" != "on" ]; then
    fetch_pbf
  fi
fi

if [ "$MODE" != "dev" ]; then
gcloud artifacts repositories describe "$REPO" \
  --location="$LOCATION" --project="$PROJECT" >/dev/null 2>&1 || \
  gcloud artifacts repositories create "$REPO" \
    --repository-format=docker --location="$LOCATION" \
    --project="$PROJECT" --quiet
fi

if [ "$MODE" = "dev" ]; then
  if docker image inspect "$IMAGE" >/dev/null 2>&1; then
    echo "[valhalla] local image exists: $IMAGE"
  else
    echo "[valhalla] building $IMAGE locally"
    docker build -f "$ENGINE_DOCKERFILE" -t "$IMAGE" "$ROOT/infra/valhalla"
  fi
  if docker ps -a --format '{{.Names}}' | grep -qx "$CONTAINER"; then
    echo "[valhalla] removing existing container $CONTAINER"
    docker rm -f "$CONTAINER" >/dev/null
  fi
  echo "[valhalla] starting container $CONTAINER"
  docker run -d --name "$CONTAINER" -p "$PORT:8002" "$IMAGE" >/dev/null
  URL="http://localhost:$PORT"
elif ! gcloud artifacts docker images describe "$IMAGE" \
  --project="$PROJECT" --quiet >/dev/null 2>&1; then
  if [ "$MODE" = "local" ]; then
    echo "[valhalla] building $IMAGE locally"
    gcloud auth configure-docker "$LOCATION-docker.pkg.dev" --quiet
    docker build -f "$ENGINE_DOCKERFILE" -t "$IMAGE" "$ROOT/infra/valhalla"
    echo "[valhalla] pushing $IMAGE"
    docker push "$IMAGE"
  else
    echo "[valhalla] building $IMAGE"
    gcloud builds submit "$ROOT/infra/valhalla" --project="$PROJECT" \
      --config="$ROOT/infra/valhalla/cloudbuild.yaml" \
      --substitutions="_OSM_URL=$OSM_URL,_IMAGE=$IMAGE" --quiet
  fi
else
  echo "[valhalla] image exists: $IMAGE"
fi

if [ "$DATA_REFRESH" = "on" ]; then
  echo "[valhalla] preparing GCS tiles + weekly refresh"
  VALHALLA_TILES_BUCKET="$TILES_BUCKET" VALHALLA_TILES_PREFIX="$TILES_PREFIX" \
    bash "$ROOT/infra/valhalla/refresh.sh" setup
fi

if [ "$MODE" != "dev" ]; then
echo "[valhalla] deploying $SERVICE"
DEPLOY_ARGS=(
  "$SERVICE"
  "--image=$IMAGE"
  "--region=$LOCATION"
  "--project=$PROJECT"
  "--platform=managed"
  "--port=8002"
  "--memory=4Gi"
  "--cpu=2"
  "--min-instances=0"
  "--max-instances=2"
  "--allow-unauthenticated"
)
if [ "$DATA_REFRESH" = "on" ]; then
  DEPLOY_ARGS+=(
    "--add-volume=name=valhalla-tiles,type=cloud-storage,bucket=$TILES_BUCKET"
    "--add-volume-mount=volume=valhalla-tiles,mount-path=/gcs"
  )
fi
gcloud run deploy "${DEPLOY_ARGS[@]}" --quiet

URL="$(gcloud run services describe "$SERVICE" --region="$LOCATION" \
  --project="$PROJECT" --format='value(status.url)')"
if [ -z "$URL" ]; then
  echo "[valhalla] service has no URL (no healthy revision)" >&2
  exit 1
fi
fi
ENV_FILE="$ROOT/functions/.env"
touch "$ENV_FILE"
if grep -q '^OSRM_URL=' "$ENV_FILE"; then
  sed -i '/^OSRM_URL=/d' "$ENV_FILE"
fi
if grep -q '^VALHALLA_URL=' "$ENV_FILE"; then
  sed -i "s|^VALHALLA_URL=.*|VALHALLA_URL=$URL|" "$ENV_FILE"
else
  printf '\nVALHALLA_URL=%s\n' "$URL" >> "$ENV_FILE"
fi
echo "[valhalla] VALHALLA_URL=$URL"

SMOKE_BODY='{"locations":[{"lat":10.7626,"lon":106.6602},{"lat":10.7758,"lon":106.7019}],"costing":"motor_scooter","exclude_polygons":[[[107.2,10.3],[107.201,10.3],[107.201,10.301],[107.2,10.301],[107.2,10.3]]]}'
for i in $(seq 1 10); do
  if curl -fsS --max-time 45 -X POST -H 'Content-Type: application/json' \
    -d "$SMOKE_BODY" "$URL/route" 2>/dev/null | \
    grep -Eq '"status":[[:space:]]*0'; then
    echo "[valhalla] smoke OK"
    echo "[valhalla] pruning stale images"
    if [ "$MODE" = "dev" ]; then
      docker images --format '{{.Repository}}:{{.Tag}} {{.ID}}' | while read -r ref id; do
        case "$ref" in
          "$IMAGE_PREFIX:"*)
            if [ "$ref" != "$IMAGE" ]; then
              echo "[valhalla] removing stale local image $ref"
              docker rmi "$id" 2>/dev/null || true
            fi
            ;;
        esac
      done
      exit 0
    fi
    LIVE_DIGEST="$(gcloud artifacts docker images describe "$IMAGE" \
      --project="$PROJECT" --format='value(image_summary.digest)')"
    {
      gcloud artifacts docker images list "$IMAGE_PREFIX" \
        --include-tags --project="$PROJECT" \
        --format='value(version,tags)' 2>/dev/null || true
    } | while IFS=$'\t' read -r digest tags; do
      [ -n "$digest" ] || continue
      if [ "$digest" = "$LIVE_DIGEST" ]; then
        echo "[valhalla] keeping live image $digest"
        continue
      fi
      case ",$tags," in
        *",$TAG,"*) echo "[valhalla] keeping $TAG";;
        *)
          echo "[valhalla] deleting stale image $digest (${tags:-untagged})"
          gcloud artifacts docker images delete "$IMAGE_PREFIX@$digest" \
            --quiet
          ;;
      esac
    done
    register_engine
    exit 0
  fi
  echo "[valhalla] smoke attempt $i/10 failed, retrying in 30s..."
  sleep 30
done
echo "[valhalla] engine smoke test failed" >&2
exit 1
