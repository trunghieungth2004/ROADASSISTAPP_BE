#!/bin/sh
set -eu

MANIFEST="/gcs/tiles/current/manifest.json"
LAST=""
CHILD=""

stop() {
  if [ -n "$CHILD" ]; then
    kill "$CHILD" 2>/dev/null || true
  fi
  exit 0
}

trap stop TERM INT

while true; do
  if [ -f "$MANIFEST" ]; then
    CURRENT="$(cat "$MANIFEST" 2>/dev/null || true)"
    if [ -n "$LAST" ] && [ "$CURRENT" != "$LAST" ]; then
      if [ -n "$CHILD" ]; then
        kill "$CHILD" 2>/dev/null || true
        wait "$CHILD" 2>/dev/null || true
      fi
    fi
    LAST="$CURRENT"
  fi
  valhalla_service /data/valhalla.json 2 &
  CHILD=$!
  while kill -0 "$CHILD" 2>/dev/null; do
    sleep 60
    if [ -f "$MANIFEST" ]; then
      NEW="$(cat "$MANIFEST" 2>/dev/null || true)"
      if [ "$NEW" != "$LAST" ]; then
        kill "$CHILD" 2>/dev/null || true
        break
      fi
    fi
  done
  wait "$CHILD" 2>/dev/null || true
  CHILD=""
  sleep 1
done
