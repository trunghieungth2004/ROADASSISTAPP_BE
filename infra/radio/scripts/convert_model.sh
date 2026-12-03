#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

MODEL="${1:-small}"
FORCE="${FORCE:-0}"
case "$MODEL" in
  small|medium|large) ;;
  *)
    echo "usage: $(basename "$0") [small|medium|large]" >&2
    exit 1
    ;;
esac

OUT="models/phowhisper-${MODEL}-ct2"
if [ -d "$OUT" ] && [ "$FORCE" != "1" ]; then
  echo "[radio] CTranslate2 model already exists: $OUT"
  exit 0
fi

mkdir -p models
docker compose run --rm radio \
  ct2-transformers-converter \
  --model "vinai/PhoWhisper-${MODEL}" \
  --output_dir "/models/phowhisper-${MODEL}-ct2" \
  --quantization int8

echo "[radio] converted $OUT"
