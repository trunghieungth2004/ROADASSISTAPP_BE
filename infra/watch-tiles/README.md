# Watch tiles

Static map tiles for the RoadAssist watch map. The API exposes them to the
phone through Firebase-authenticated endpoints; the Pi gateway serves the
static files to the API with a dedicated watch-tiles token.

Canonical architecture, schema, env reference, runbook, and troubleshooting
live in [documentation/maps/WATCH_TILES.md](../../documentation/maps/WATCH_TILES.md).

## Architecture

```text
Cloud Run job watch-tiles-refresh (weekly)
  -> gs://<project>-watch-tiles/watch-tiles/current/manifest.json
  -> Pi watch-tiles-sync.timer (pull, verify, atomic swap)
  -> /home/archlinux/roadassist-watch-tiles/runtime/watch-tiles/current
  -> Pi gateway Caddy :8080 /watch-tiles/* (WATCH_TILES_AUTH_TOKEN)
  -> API /map/watch-tiles/... (WATCH_TILES_URL + WATCH_TILES_AUTH_TOKEN)
  -> phone tile renderer -> watch
```

`infra/pi-gateway/` owns Caddy and ingress auth. `infra/radio/` no longer
contains Caddy or mounts watch tiles. The module has its own bucket, job,
scheduler, Pi timer, token, and teardown.

## Cloud job

`build/Dockerfile` contains Planetiler, headless Chromium (Playwright) and
Pillow. The job downloads the Geofabrik Vietnam extract, builds OpenMapTiles
vector tiles, renders the merged TP.HCM boundary at z14-17 for the `light` and
`dark` watch styles as WebP tiles, bundles them with `manifest.json`, uploads
versioned artifacts plus `current/manifest.json`, sets immutable cache headers
on versioned files and no-cache on the current manifest, and prunes old
versions to `WATCH_TILES_KEEP_VERSIONS` (default 4).

```bash
export GCLOUD_PROJECT=roadassistapp-c2e37
bash infra/watch-tiles/setup.sh setup
bash infra/watch-tiles/setup.sh build
bash infra/watch-tiles/setup.sh status
bash infra/watch-tiles/setup.sh remove
```

Defaults: bucket `<project>-watch-tiles`, job/scheduler `watch-tiles-refresh`,
cron `0 4 * * 0` in `Asia/Ho_Chi_Minh`, themes `light,dark`, zooms `14-17`.

## Pi install

```bash
WATCH_TILES_SYSTEMD_SCOPE=user bash infra/watch-tiles/setup.sh pi-install
bash infra/watch-tiles/setup.sh pi-sync
bash infra/watch-tiles/setup.sh pi-status
bash infra/watch-tiles/setup.sh pi-remove
```

`pi-install` copies `pi/` and `tools/` to
`/home/archlinux/roadassist-watch-tiles`, installs sync and 15-minute health
units (`watch-tiles-sync.service/.timer` and
`watch-tiles-health.service/.timer`) as system units (or user units with
`WATCH_TILES_SYSTEMD_SCOPE=user` when sudo is unavailable and linger is
enabled), runs the first sync, and installs the `watchtop` status script.
Tile data lives under `runtime/watch-tiles/versions/<version>` with a
`current` symlink; sync verifies SHA-256, extracts atomically, and keeps two
versions. Sync runs Sunday 05:15–15:15 on the odd hours plus Monday 05:15;
the watchdog writes `runtime/watch-tiles/health/latest.json` and
`health.jsonl`, checks manifest freshness/gateway serving/disk free, and
sends transition alerts via `WATCH_TILES_ALERT_WEBHOOK`.

## Auth and gateway

The Pi gateway verifies `WATCH_TILES_AUTH_TOKEN` for `/watch-tiles/*` and
`ROUTING_AUTH_TOKEN` for Valhalla routes. The API uses `WATCH_TILES_URL` and
`WATCH_TILES_AUTH_TOKEN`; it has no fallback to routing credentials. The phone
never receives the Pi tokens.

## Watchtop TUI

```bash
cd infra/watch-tiles/tools/watchtop
./run
./run --once
./pi-tui.sh
```

`watchtop` shows the tile status badge, version/current symlink, state age,
tile counts, sizes, disk free space, versions kept, manifest match, timer
state, gateway probe, and recent sync logs. It can refresh, run a sync,
verify status, show logs, and print `--once` JSON for monitoring.

## API endpoints

- `GET /map/watch-tiles/manifest` (Firebase auth required)
- `GET /map/watch-tiles/:theme/:z/:x/:y` (Firebase auth required, returns `image/webp`)

## Tests

```bash
python3 -m unittest discover -s infra/watch-tiles/tests
python3 -m unittest discover -s infra/watch-tiles/tools/watchtop/tests
```
