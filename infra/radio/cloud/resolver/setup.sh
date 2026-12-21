#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
REPO_ROOT="$(cd "$ROOT/../.." && pwd)"
MODE="${1:-setup}"
DRY_RUN="${RADIO_RESOLVER_DRY_RUN:-0}"
PROJECT="${GCLOUD_PROJECT:-${PROJECT:-}}"
LOCATION="${RADIO_RESOLVER_LOCATION:-asia-southeast1}"
REPO="${RADIO_RESOLVER_REPO:-roadassist}"
SERVICE="${RADIO_RESOLVER_SERVICE:-radio-geo-resolver}"
IMAGE_NAME="${RADIO_RESOLVER_IMAGE_NAME:-radio-geo-resolver}"
BUCKET="${RADIO_RESOLVER_BUCKET:-${PROJECT}-radio-gazetteer}"
PREFIX="${RADIO_RESOLVER_PREFIX:-gazetteer}"
MANIFEST_URL="${RADIO_RESOLVER_MANIFEST_URL:-https://storage.googleapis.com/${BUCKET}/${PREFIX}/current/manifest.json}"
SECRET_NAME="${RADIO_RESOLVER_SECRET_NAME:-radio-geo-resolver-secret}"
SECRET_VALUE="${RADIO_RESOLVER_SECRET:-}"
MIN_INSTANCES="${RADIO_RESOLVER_MIN_INSTANCES:-0}"
MAX_INSTANCES="${RADIO_RESOLVER_MAX_INSTANCES:-5}"
MEMORY="${RADIO_RESOLVER_MEMORY:-1Gi}"
CPU="${RADIO_RESOLVER_CPU:-1}"
CONCURRENCY="${RADIO_RESOLVER_CONCURRENCY:-40}"
TIMEOUT="${RADIO_RESOLVER_TIMEOUT:-30s}"
TAG="resolver-$(sha256sum "$ROOT/cloud/resolver/Dockerfile" "$ROOT/cloud/resolver/app.py" "$ROOT/cloud/resolver/requirements.txt" "$ROOT/cloud/resolver/setup.sh" "$ROOT/app/geocode.py" "$ROOT/app/searchtext.py" "$ROOT/app/geodb.py" "$ROOT/app/resolver.py" "$ROOT/app/validation.py" "$ROOT/data/outside_region_lexicon.json" | sha256sum | cut -c1-12)"
IMAGE="${RADIO_RESOLVER_IMAGE:-${LOCATION}-docker.pkg.dev/${PROJECT}/${REPO}/${IMAGE_NAME}:${TAG}}"

run() {
  if [ "$DRY_RUN" = "1" ]; then
    printf '[resolver]'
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
    echo "[resolver] gcloud not found" >&2
    exit 1
  }
  if [ -z "$PROJECT" ]; then
    PROJECT="$(node -p "JSON.parse(require('fs').readFileSync('$REPO_ROOT/.firebaserc','utf8')).projects.default" 2>/dev/null || true)"
  fi
  if [ -z "$PROJECT" ]; then
    echo "[resolver] GCLOUD_PROJECT or .firebaserc is required" >&2
    exit 1
  fi
  BUCKET="${RADIO_RESOLVER_BUCKET:-${PROJECT}-radio-gazetteer}"
  IMAGE="${RADIO_RESOLVER_IMAGE:-${LOCATION}-docker.pkg.dev/${PROJECT}/${REPO}/${IMAGE_NAME}:${TAG}}"
  MANIFEST_URL="${RADIO_RESOLVER_MANIFEST_URL:-https://storage.googleapis.com/${BUCKET}/${PREFIX}/current/manifest.json}"
  . "$REPO_ROOT/scripts/lib/gcloud-auth.sh"
  require_gcloud_auth "radio-resolver" || exit 1
}

ensure_repo() {
  if [ "$DRY_RUN" = "1" ]; then
    echo "[resolver] ensure Artifact Registry $REPO in $LOCATION"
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

resolver_service_account() {
  if [ -n "${RADIO_RESOLVER_SA:-}" ]; then
    printf '%s' "$RADIO_RESOLVER_SA"
    return 0
  fi
  if [ "$DRY_RUN" = "1" ]; then
    printf 'resolver@%s.iam.gserviceaccount.com' "${PROJECT:-project}"
    return 0
  fi
  local number
  number="$(gcloud projects describe "$PROJECT" --format='value(projectNumber)')"
  printf '%s-compute@developer.gserviceaccount.com' "$number"
}

ensure_secret() {
  if [ "$DRY_RUN" = "1" ]; then
    echo "[resolver] ensure secret $SECRET_NAME"
    return 0
  fi
  if ! gcloud secrets describe "$SECRET_NAME" --project="$PROJECT" >/dev/null 2>&1; then
    if [ -z "$SECRET_VALUE" ]; then
      echo "[resolver] secret $SECRET_NAME missing; set RADIO_RESOLVER_SECRET" >&2
      exit 1
    fi
    run gcloud secrets create "$SECRET_NAME" \
      --project="$PROJECT" \
      --replication-policy=automatic \
      --quiet
    printf '%s' "$SECRET_VALUE" | run gcloud secrets versions add "$SECRET_NAME" \
      --project="$PROJECT" \
      --data-file=- \
      --quiet
  elif [ -n "$SECRET_VALUE" ]; then
    printf '%s' "$SECRET_VALUE" | run gcloud secrets versions add "$SECRET_NAME" \
      --project="$PROJECT" \
      --data-file=- \
      --quiet
  fi
  local account
  account="$(resolver_service_account)"
  run gcloud secrets add-iam-policy-binding "$SECRET_NAME" \
    --project="$PROJECT" \
    --member="serviceAccount:$account" \
    --role="roles/secretmanager.secretAccessor" \
    --quiet >/dev/null
}

ensure_invoker() {
  if [ "$DRY_RUN" = "1" ]; then
    echo "[resolver] ensure run.invoker on $SERVICE"
    return 0
  fi
  local account
  account="${RADIO_RESOLVER_INVOKER_SA:-$(resolver_service_account)}"
  run gcloud run services add-iam-policy-binding "$SERVICE" \
    --region="$LOCATION" \
    --project="$PROJECT" \
    --member="serviceAccount:$account" \
    --role="roles/run.invoker" \
    --quiet >/dev/null
}

build_image() {
  ensure_repo
  if [ "$DRY_RUN" = "1" ]; then
    echo "[resolver] docker build --platform=linux/amd64 -f $ROOT/cloud/resolver/Dockerfile -t $IMAGE $ROOT"
    return 0
  fi
  command -v docker >/dev/null || {
    echo "[resolver] docker not found" >&2
    exit 1
  }
  run gcloud auth configure-docker "$LOCATION-docker.pkg.dev" --quiet
  run docker build --platform=linux/amd64 \
    -f "$ROOT/cloud/resolver/Dockerfile" \
    -t "$IMAGE" \
    "$ROOT"
  run docker push "$IMAGE"
}

deploy_service() {
  ensure_secret
  if [ "$DRY_RUN" = "1" ]; then
    echo "[resolver] deploy Cloud Run service $SERVICE"
    return 0
  fi
  local env_vars="RADIO_GAZETTEER_MANIFEST_URL=$MANIFEST_URL,RADIO_RESOLVER_REFRESH_SECONDS=300"
  run gcloud run deploy "$SERVICE" \
    --image="$IMAGE" \
    --region="$LOCATION" \
    --project="$PROJECT" \
    --platform=managed \
    --no-allow-unauthenticated \
    --ingress=all \
    --memory="$MEMORY" \
    --cpu="$CPU" \
    --min-instances="$MIN_INSTANCES" \
    --max-instances="$MAX_INSTANCES" \
    --concurrency="$CONCURRENCY" \
    --timeout="$TIMEOUT" \
    --set-env-vars="$env_vars" \
    --set-secrets="RADIO_RESOLVER_SECRET=$SECRET_NAME:latest" \
    --quiet
  ensure_invoker
}

status() {
  need_project
  run gcloud run services describe "$SERVICE" \
    --region="$LOCATION" \
    --project="$PROJECT" \
    --format='value(status.url,status.latestReadyRevisionName,status.conditions[0].status)'
}

remove() {
  need_project
  run gcloud run services delete "$SERVICE" \
    --region="$LOCATION" \
    --project="$PROJECT" \
    --quiet
}

case "$MODE" in
  setup)
    need_project
    build_image
    deploy_service
    status
    ;;
  build)
    need_project
    build_image
    ;;
  deploy)
    need_project
    deploy_service
    status
    ;;
  status)
    status
    ;;
  remove)
    remove
    ;;
  *)
    echo "usage: $(basename "$0") [setup|build|deploy|status|remove]" >&2
    exit 1
    ;;
esac
