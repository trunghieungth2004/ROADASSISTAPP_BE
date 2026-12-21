#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PBF="${1:-$ROOT/../valhalla/region.osm.pbf}"
BOUNDARY="${RADIO_GAZETTEER_BOUNDARY:-$ROOT/data/hcmc_boundary.json}"
ADMIN="${RADIO_GAZETTEER_ADMIN_AREAS:-$ROOT/data/hcmc_admin_areas.json}"
OVERRIDES="${RADIO_GAZETTEER_OVERRIDES:-$ROOT/data/gazetteer_overrides.json}"
PYTHON_BIN="${PYTHON_BIN:-python3}"

"$PYTHON_BIN" -c 'import osmium' >/dev/null 2>&1 || {
  echo "pyosmium is required: pip install osmium" >&2
  exit 1
}

"$PYTHON_BIN" "$ROOT/scripts/build_spatialite.py" \
  --pbf "$PBF" \
  --output "$ROOT/data/hcmc_gazetteer.sqlite" \
  --admin "$ADMIN" \
  --overrides "$OVERRIDES" \
  --boundary "$BOUNDARY"

"$PYTHON_BIN" "$ROOT/scripts/validate_spatialite.py" \
  --input "$ROOT/data/hcmc_gazetteer.sqlite" \
  --boundary "$BOUNDARY" \
  --min-entries 30000 \
  --require-metadata \
  --require-scope >/dev/null
