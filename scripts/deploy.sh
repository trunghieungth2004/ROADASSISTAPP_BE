#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=lib/gcloud-auth.sh
. "$ROOT/scripts/lib/gcloud-auth.sh"
ENV_FILE="$ROOT/functions/.env"

SNAPSHOT=""
if [ -f "$ENV_FILE" ]; then
  SNAPSHOT="$(grep '^VALHALLA_URL=' "$ENV_FILE" | tail -n 1 || true)"
fi

restore_env() {
  if [ -z "$SNAPSHOT" ]; then
    echo "[deploy] no local VALHALLA_URL to restore"
    return 0
  fi
  if grep -q '^VALHALLA_URL=' "$ENV_FILE" 2>/dev/null; then
    sed -i "s|^VALHALLA_URL=.*|$SNAPSHOT|" "$ENV_FILE"
  else
    printf '%s\n' "$SNAPSHOT" >> "$ENV_FILE"
  fi
  echo "[deploy] restored local $SNAPSHOT"
}
trap restore_env EXIT

command -v node >/dev/null || {
  echo "[deploy] node not found" >&2
  exit 1
}
PROJECT="$(node -p "JSON.parse(require('fs').readFileSync('$ROOT/.firebaserc','utf8')).projects.default")"
echo "[deploy] project: $PROJECT"

do_engine() {
  echo "[deploy] engine (local build, cloud deploy)"
  bash "$ROOT/infra/valhalla/setup.sh" -cl
}

do_push() {
  echo "[deploy] push queues + IAM"
  if GCLOUD_PROJECT="$PROJECT" npm --prefix "$ROOT/functions" run push:setup; then
    echo "[deploy] push queues ready"
  else
    echo "[deploy] WARNING: push setup failed; run manually when needed:" >&2
    echo "  GCLOUD_PROJECT=$PROJECT npm run push:setup    # from functions/" >&2
  fi
  write_deliver_url "PUSH_DELIVER_URL" "/push/deliver"
  write_deliver_url "DISPATCH_DELIVER_URL" "/dispatch/deliver"
}

api_base_url() {
  local region="${FUNCTION_REGION:-asia-southeast1}"
  local url=""
  if command -v gcloud >/dev/null 2>&1; then
    url="$(gcloud run services describe api \
      --region="$region" --project="$PROJECT" \
      --format='value(status.url)' 2>/dev/null || true)"
  fi
  if [ -n "$url" ]; then
    printf '%s' "$url"
  else
    printf 'https://%s-%s.cloudfunctions.net/api' "$region" "$PROJECT"
  fi
}

write_deliver_url() {
  local key="$1"
  local path="$2"
  local url="$(api_base_url)${path}"
  if [ ! -f "$ENV_FILE" ]; then
    printf '%s=%s\n' "$key" "$url" > "$ENV_FILE"
    echo "[deploy] wrote $key to functions/.env"
  elif grep -q "^${key}=" "$ENV_FILE"; then
    sed -i "s|^${key}=.*|${key}=${url}|" "$ENV_FILE"
    echo "[deploy] updated $key in functions/.env"
  else
    printf '%s=%s\n' "$key" "$url" >> "$ENV_FILE"
    echo "[deploy] appended $key to functions/.env"
  fi
  echo "[deploy] $key=$url"
}

do_storage() {
  echo "[deploy] storage bucket + rules"
  if bash "$ROOT/scripts/lib/setup-storage.sh"; then
    echo "[deploy] storage ready"
  else
    echo "[deploy] WARNING: storage setup failed; run manually when needed:" >&2
    echo "  bash scripts/lib/setup-storage.sh    # from the repo root" >&2
  fi
}

do_iam() {
  echo "[deploy] runtime signing permission"
  local number
  number="$(gcloud projects describe "$PROJECT"     --format='value(projectNumber)' 2>/dev/null || true)"
  if [ -z "$number" ]; then
    echo "[deploy] WARNING: could not resolve project number for signing IAM" >&2
    return 0
  fi
  local runtime_sa="${number}-compute@developer.gserviceaccount.com"
  if gcloud iam service-accounts add-iam-policy-binding "$runtime_sa"     --member="serviceAccount:${runtime_sa}"     --role="roles/iam.serviceAccountTokenCreator"     --project="$PROJECT" --quiet >/dev/null 2>&1; then
    echo "[deploy] granted token creator to $runtime_sa"
  else
    echo "[deploy] WARNING: could not grant token creator to $runtime_sa" >&2
    echo "  invoice downloads use Firebase download tokens, so deploy can continue" >&2
  fi
}

do_functions() {
  echo "[deploy] functions"
  do_iam
  firebase deploy --only functions --project="$PROJECT"
}

do_engines() {
  local dir="$ROOT/functions/.engine-registry"
  local region="${FUNCTION_REGION:-asia-southeast1}"
  local api_url
  api_url="$(gcloud run services describe api --region="$region" \
    --project="$PROJECT" --format='value(status.url)' 2>/dev/null || true)"
  local url="${ENGINE_REGISTRY_URL:-${api_url:+$api_url/engines/register}}"
  if [ -z "$url" ]; then
    echo "[deploy] could not resolve API URL for engine registration" >&2
    return 1
  fi
  local secret
  secret="$(python3 -c "import json; print(json.load(open('$ROOT/functions/config/engineRegistrySecret.json')).get('secret',''))" 2>/dev/null || true)"
  if [ -z "$secret" ]; then
    echo "[deploy] engine registry secret is empty; skipping registrations" >&2
    return 0
  fi
  if [ ! -d "$dir" ]; then
    echo "[deploy] no pending engine registrations"
    return 0
  fi
  local found=0
  local failed=0
  for file in "$dir"/*.json; do
    [ -e "$file" ] || continue
    found=1
    if curl -fsS --max-time 20 -X POST \
      -H "Content-Type: application/json" \
      -H "X-Engine-Secret: $secret" \
      --data-binary "@$file" "$url" >/dev/null; then
      echo "[deploy] registered $(basename "$file")"
      rm -f "$file"
    else
      echo "[deploy] failed to register $(basename "$file"); keeping it" >&2
      failed=1
    fi
  done
  if [ "$found" = "0" ]; then
    echo "[deploy] no pending engine registrations"
  fi
  if [ "$failed" = "1" ]; then
    echo "[deploy] some engine registrations are still pending" >&2
  fi
  return 0
}

do_radio() {
  local mode="${RADIO_DEPLOY_MODE:-}"
  if [ -z "$mode" ]; then
    if [ -t 0 ]; then
      echo "[deploy] radio mode:"
      echo "  1) LL - build locally, run here or on the Pi"
      echo "  2) LC - local build, cloud host (not implemented)"
      echo "  3) CC - cloud build, cloud host (not implemented)"
      echo "  4) Skip"
      local choice
      read -rp "Radio mode [1/2/3/4, default 1]: " choice || choice=""
      case "${choice:-}" in
        2) mode=lc ;;
        3) mode=cc ;;
        4) mode=off ;;
        *) mode=ll ;;
      esac
    elif [ "$RADIO_ONLY" = "1" ]; then
      mode=ll
    else
      mode=off
    fi
  fi
  if [ "$mode" = "off" ]; then
    echo "[deploy] radio skipped"
    return 0
  fi
  case "$mode" in
    ll)
      echo "[deploy] radio LL (build on dev, host local/Pi)"
      bash "$ROOT/infra/radio/setup.sh" -ll
      ;;
    lc|cc)
      echo "[deploy] radio $mode is not implemented yet" >&2
      return 1
      ;;
    *)
      echo "[deploy] invalid RADIO_DEPLOY_MODE='$mode' (want off|ll|lc|cc)" >&2
      return 1
      ;;
  esac
}

do_indexes() {
  echo "[deploy] firestore indexes"
  if firebase deploy --only firestore:indexes --project="$PROJECT"; then
    echo "[deploy] indexes ready"
  else
    echo "[deploy] WARNING: index deploy failed; functions deployment was not blocked." >&2
    echo "  firebase deploy --only firestore:indexes --project=$PROJECT" >&2
  fi
}

do_seeds() {
  echo "[deploy] role/status seeds"
  npm --prefix "$ROOT/functions" run db:init
}

STEPS=("engine" "push" "storage" "functions" "engines" "radio" "indexes" "seeds")
LABELS=("Engine (local build, cloud deploy)" "Push queues + IAM" "Storage bucket + rules" "Functions" "Engine registrations" "Radio pipeline (RADIO_DEPLOY_MODE)" "Firestore indexes" "Role/status seeds")

WANT=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --only)
      shift
      case "${1:-}" in
        engine|push|storage|functions|engines|radio|indexes|seeds) WANT="$WANT $1" ;;
        *)
          echo "usage: deploy.sh [--only engine|push|storage|functions|engines|radio|indexes|seeds]..." >&2
          exit 1
          ;;
      esac
      ;;
    -h|--help)
      echo "usage: deploy.sh [--only engine|push|storage|functions|engines|radio|indexes|seeds]..." >&2
      echo "  no flags + terminal: numbered menu" >&2
      echo "  no flags + no terminal: full flow" >&2
      exit 0
      ;;
    *)
      echo "usage: deploy.sh [--only engine|push|storage|functions|engines|radio|indexes|seeds]..." >&2
      exit 1
      ;;
  esac
  shift
done

if [ -z "$WANT" ] && [ -t 0 ]; then
  echo "Deploy steps:"
  i=1
  for label in "${LABELS[@]}"; do
    echo "  $i) $label"
    i=$((i + 1))
  done
  printf 'Select [default: all]: '
  read -r choice || choice=""
  if [ -z "$choice" ] || [ "$choice" = "all" ] || [ "$choice" = "a" ]; then
    WANT=" engine push storage functions engines radio indexes seeds"
  else
    WANT=""
    # shellcheck disable=SC2206
    toks=(${choice//,/ })
    for tok in "${toks[@]}"; do
      case "$tok" in
        [1-8]-[1-8])
          lo="${tok%-*}"
          hi="${tok#*-}"
          if [ "$lo" -gt "$hi" ]; then
            tmp="$lo"; lo="$hi"; hi="$tmp"
          fi
          n="$lo"
          while [ "$n" -le "$hi" ]; do
            WANT="$WANT ${STEPS[$((n - 1))]}"
            n=$((n + 1))
          done
          ;;
        [1-8]) WANT="$WANT ${STEPS[$((tok - 1))]}" ;;
        *)
          echo "[deploy] invalid selection: $tok" >&2
          exit 1
          ;;
      esac
    done
    if [ -z "$WANT" ]; then
      echo "[deploy] nothing selected" >&2
      exit 1
    fi
  fi
fi

if [ -z "$WANT" ]; then
  WANT=" engine push storage functions engines radio indexes seeds"
fi

WANT_TRIMMED="$(echo $WANT)"
RADIO_ONLY=0
if [ "$WANT_TRIMMED" = "radio" ]; then
  RADIO_ONLY=1
fi

has_step() {
  local wanted="$1"
  local item
  for item in $WANT; do
    if [ "$item" = "$wanted" ]; then
      return 0
    fi
  done
  return 1
}

require_gcloud_auth "deploy" || exit 1
if has_step functions || has_step storage || has_step indexes || has_step seeds; then
  command -v firebase >/dev/null || {
    echo "[deploy] firebase CLI not found" >&2
    exit 1
  }
fi
if has_step engine || has_step radio; then
  command -v docker >/dev/null || {
    echo "[deploy] docker not found" >&2
    exit 1
  }
fi

if has_step functions; then
  echo "[deploy] env (origins + secrets + check)"
  bash "$ROOT/scripts/lib/sync-allowed-origins.sh" || exit 1
  bash "$ROOT/scripts/lib/setup-secrets.sh" || exit 1
  bash "$ROOT/scripts/lib/check-env.sh" || exit 1
fi

ORDERED=""
for step in engine push storage functions engines radio indexes seeds; do
  if has_step "$step"; then
    ORDERED="$ORDERED $step"
  fi
done

TOTAL="$(echo "$ORDERED" | wc -w)"
i=0
for step in $ORDERED; do
  i=$((i + 1))
  echo "[deploy] step $i/$TOTAL: $step"
  "do_$step"
done

echo "[deploy] done (local VALHALLA_URL restored by trap)"
echo "[deploy] manual when needed:"
echo "  npm run valhalla:remove           # tear down the engine"
