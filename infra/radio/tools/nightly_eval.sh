#!/bin/sh
set -eu
ROOT="${RADIO_ROOT:-$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)}"
SERVICE="${RADIO_CONTAINER:-roadassist-radio-radio-1}"
if command -v docker >/dev/null 2>&1 && [ "$(docker inspect -f '{{.State.Running}}' "$SERVICE" 2>/dev/null || true)" = "true" ]; then
  exec docker exec "$SERVICE" python /app/tools/nightly_eval.py --root /app --runtime-dir /data "$@"
fi
exec python3 "$ROOT/tools/nightly_eval.py" --root "$ROOT" "$@"
