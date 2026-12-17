#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PBF="${1:-$ROOT/../valhalla/region.osm.pbf}"
BOUNDARY="${RADIO_GAZETTEER_BOUNDARY:-$ROOT/data/hcmc_boundary.json}"
PYTHON_BIN="${PYTHON_BIN:-python3}"

"$PYTHON_BIN" -c 'import osmium' >/dev/null 2>&1 || {
  echo "pyosmium is required: pip install osmium" >&2
  exit 1
}

"$PYTHON_BIN" "$ROOT/scripts/build_gazetteer.py" \
  --pbf "$PBF" \
  --output "$ROOT/data/hcmc_gazetteer.json" \
  --overrides "$ROOT/data/gazetteer_overrides.json" \
  --boundary "$BOUNDARY"

"$PYTHON_BIN" "$ROOT/scripts/build_segments.py" \
  --pbf "$PBF" \
  --output "$ROOT/data/hcmc_segments.json" \
  --boundary "$BOUNDARY"

"$PYTHON_BIN" "$ROOT/scripts/compact_segments.py" \
  --source "$ROOT/data/hcmc_segments.json" \
  --output "$ROOT/../../functions/service/radio/data/segment_index.json"
