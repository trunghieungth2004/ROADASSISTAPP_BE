#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PBF="${1:-$ROOT/../valhalla/region.osm.pbf}"
OUT="${2:-$ROOT/data/hcmc_gazetteer.json}"
BOUNDARY="${RADIO_GAZETTEER_BOUNDARY:-$ROOT/data/hcmc_boundary.json}"
PYTHON_BIN="${PYTHON_BIN:-python3}"

"$PYTHON_BIN" -c 'import osmium' >/dev/null 2>&1 || {
  echo "pyosmium is required: pip install osmium" >&2
  exit 1
}

"$PYTHON_BIN" "$ROOT/scripts/build_gazetteer.py" \
  --pbf "$PBF" \
  --output "$OUT" \
  --overrides "$ROOT/data/gazetteer_overrides.json" \
  --boundary "$BOUNDARY"
