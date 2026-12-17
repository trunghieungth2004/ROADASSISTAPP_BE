#!/bin/sh
set -eu

DATA_DIR="/data"
TILES_DIR="$DATA_DIR/tiles/current"
CONFIG="$DATA_DIR/valhalla.json"
MANIFEST="$TILES_DIR/manifest.json"

CHILD=""
LAST=""

snapshot() {
  target="$(readlink -f "$TILES_DIR" 2>/dev/null || true)"
  manifest="$(cat "$MANIFEST" 2>/dev/null || true)"
  printf '%s|%s' "$target" "$manifest"
}

stop() {
  if [ -n "$CHILD" ]; then
    kill "$CHILD" 2>/dev/null || true
  fi
  exit 0
}

write_config() {
  set -- \
    --mjolnir-tile-dir "$TILES_DIR" \
    --mjolnir-tile-extract "$TILES_DIR/tiles.tar" \
    --mjolnir-admin "$TILES_DIR/admins.sqlite"
  if [ -f "$TILES_DIR/timezones.sqlite" ]; then
    set -- "$@" --mjolnir-timezone "$TILES_DIR/timezones.sqlite"
  fi
  valhalla_build_config "$@" > "$CONFIG"
  sed -i 's/"max_exclude_polygons_length": [0-9][0-9]*/"max_exclude_polygons_length": 100000/' "$CONFIG"
  grep -q '"max_exclude_polygons_length": 100000' "$CONFIG"
  sed -i 's/"max_alternates": 2/"max_alternates": 6/' "$CONFIG"
  grep -q '"max_alternates": 6' "$CONFIG"
}

trap stop TERM INT

while true; do
  if [ -f "$TILES_DIR/tiles.tar" ] && [ -f "$TILES_DIR/admins.sqlite" ]; then
    if ! write_config; then
      echo "valhalla config failed; retrying" >&2
      sleep 10
      continue
    fi
    LAST="$(snapshot)"
    valhalla_service "$CONFIG" 2 &
    CHILD=$!
    while kill -0 "$CHILD" 2>/dev/null; do
      sleep 30
      NEW="$(snapshot)"
      if [ "$NEW" != "$LAST" ]; then
        kill "$CHILD" 2>/dev/null || true
        for _ in 1 2 3 4 5 6 7 8; do
          kill -0 "$CHILD" 2>/dev/null || break
          sleep 1
        done
        kill -9 "$CHILD" 2>/dev/null || true
        break
      fi
    done
    wait "$CHILD" 2>/dev/null || true
    CHILD=""
  else
    echo "waiting for valhalla tiles in $TILES_DIR" >&2
    sleep 10
  fi
  sleep 1
done
