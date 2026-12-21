#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PROJECT="${GCLOUD_PROJECT:-${PROJECT:-}}"
LOCATION="${RADIO_RESOLVER_LOCATION:-asia-southeast1}"
RADIO_ROOT="${RADIO_ROOT:-$ROOT/infra/radio}"
SCOPE="${TEARDOWN_SCOPE:-all}"
ONLY="${TEARDOWN_ONLY:-all}"
APPLY=0
PURGE=0
KEEP_SHARED=1

usage() {
  cat >&2 <<'EOF'
usage: teardown.sh [--dry-run|--apply] [--only engine|radio|gazetteer|resolver|legacy-gazetteer|sqlite-gazetteer|all]
  [--scope local|pi|cloud|all] [--purge] [--include-shared]
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --dry-run) APPLY=0 ;;
    --apply) APPLY=1 ;;
    --only) shift; ONLY="${1:-}" ;;
    --scope) shift; SCOPE="${1:-}" ;;
    --purge) PURGE=1 ;;
    --include-shared) KEEP_SHARED=0 ;;
    -h|--help) usage; exit 0 ;;
    *) usage; exit 1 ;;
  esac
  shift
done

run() {

teardown_gateway() {
  echo "[teardown] Pi gateway"
  run bash "$ROOT/infra/pi-gateway/setup.sh" remove
}

teardown_watch_tiles() {
  echo "[teardown] watch-tiles"
  if scope_has cloud; then
    run env GCLOUD_PROJECT="$PROJECT" WATCH_TILES_PURGE="$([ "$PURGE" = "1" ] && printf on || printf off)" \
      bash "$ROOT/infra/watch-tiles/setup.sh" remove
  fi
  if scope_has pi; then
    echo "[teardown] run on Pi:"
    echo "  sudo bash /home/archlinux/roadassist-watch-tiles/pi/install_pi.sh --root /home/archlinux/roadassist-watch-tiles --uninstall"
    if [ "$PURGE" = "1" ]; then
      echo "  rm -rf /home/archlinux/roadassist-watch-tiles/runtime/watch-tiles"
    fi
  fi
}

if [ "$APPLY" != "1" ]; then
    printf '[teardown]'
    printf ' %q' "$@"
    printf '\n'
    return 0
  fi
  "$@"
}

if [ -z "$PROJECT" ] && [ -f "$ROOT/.firebaserc" ]; then
  PROJECT="$(node -p "JSON.parse(require('fs').readFileSync('$ROOT/.firebaserc','utf8')).projects.default" 2>/dev/null || true)"
fi

want() {
  [ "$ONLY" = "all" ] || [ "$ONLY" = "$1" ]
}

scope_has() {
  [ "$SCOPE" = "all" ] || [ "$SCOPE" = "$1" ]
}

teardown_engine() {
  echo "[teardown] engine"
  run bash "$ROOT/infra/valhalla/remove.sh"
}

teardown_radio() {
  echo "[teardown] radio scope=$SCOPE"
  if scope_has local; then
    run env RADIO_PURGE="$( [ "$PURGE" = "1" ] && printf on || printf off )" \
      bash "$RADIO_ROOT/setup.sh" -remove
  fi
  if scope_has pi; then
    echo "[teardown] Pi remove requires interactive SSH confirmation:"
    echo "  RADIO_SSH_TARGET=<user@host> bash $RADIO_ROOT/setup.sh -remove"
  fi
  if scope_has cloud; then
    run env RADIO_PURGE="$( [ "$PURGE" = "1" ] && printf on || printf off )" \
      bash "$RADIO_ROOT/setup.sh" -remove-cloud
  fi
}

teardown_gazetteer() {
  echo "[teardown] cloud gazetteer job/scheduler"
  if [ -n "$PROJECT" ]; then
    run env GCLOUD_PROJECT="$PROJECT" bash "$RADIO_ROOT/cloud/gazetteer/setup.sh" remove
  else
    run bash "$RADIO_ROOT/setup.sh" -gazetteer-remove
  fi
}

teardown_resolver() {
  echo "[teardown] cloud resolver"
  run env GCLOUD_PROJECT="$PROJECT" bash "$RADIO_ROOT/cloud/resolver/setup.sh" remove
  if [ "$PURGE" = "1" ] && [ -n "$PROJECT" ]; then
    run gcloud secrets delete "${RADIO_RESOLVER_SECRET_NAME:-radio-geo-resolver-secret}" \
      --project="$PROJECT" --quiet
  fi
}

teardown_legacy_gazetteer() {
  echo "[teardown] legacy gazetteer artifacts scope=$SCOPE"
  if scope_has local; then
    run python3 "$RADIO_ROOT/tools/cleanup_legacy_geo.py" \
      --root "$RADIO_ROOT" --mode teardown-legacy --apply --force
  fi
  if scope_has pi; then
    echo "[teardown] run on Pi:"
    echo "  python3 <radio-root>/tools/cleanup_legacy_geo.py --root <radio-root> --mode teardown-legacy --apply --force"
  fi
  if scope_has cloud && [ -n "$PROJECT" ]; then
    echo "[teardown] delete legacy GCS JSON objects per retained version when authorized:"
    echo "  gcloud storage rm gs://$PROJECT-radio-gazetteer/gazetteer/versions/<version>/hcmc_gazetteer.json"
  fi
}

teardown_sqlite_gazetteer() {
  echo "[teardown] SQLite gazetteer artifacts scope=$SCOPE"
  if scope_has local; then
    run python3 "$RADIO_ROOT/tools/cleanup_legacy_geo.py" \
      --root "$RADIO_ROOT" --mode teardown-sqlite --apply --force
  fi
  if scope_has pi; then
    echo "[teardown] run on Pi:"
    echo "  python3 <radio-root>/tools/cleanup_legacy_geo.py --root <radio-root> --mode teardown-sqlite --apply --force"
  fi
  if scope_has cloud && [ "$PURGE" = "1" ] && [ -n "$PROJECT" ]; then
    echo "[teardown] remove versioned GCS artifacts only when explicitly approved:"
    echo "  gcloud storage rm -r gs://$PROJECT-radio-gazetteer/gazetteer"
  fi
}

if [ "$APPLY" != "1" ]; then
  echo "[teardown] dry-run; pass --apply to execute"
fi
if want engine; then teardown_engine; fi
if want resolver; then teardown_resolver; fi
if want gazetteer; then teardown_gazetteer; fi
if want legacy-gazetteer; then teardown_legacy_gazetteer; fi
if want sqlite-gazetteer; then teardown_sqlite_gazetteer; fi
if want watch-tiles; then teardown_watch_tiles; fi
if want gateway; then teardown_gateway; fi
if want radio; then teardown_radio; fi
if [ "$KEEP_SHARED" = "1" ]; then
  echo "[teardown] shared Firestore, Storage, Functions, seeds and Artifact Registry repo kept"
fi
echo "[teardown] complete apply=$APPLY"
