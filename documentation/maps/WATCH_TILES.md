# Watch Map Tiles

Static base-map tiles for the RoadAssist watch map. The phone composes the
watch's 432x514 map frame from these tiles and sends it to the watch over XMS;
the watch never fetches tiles directly. The phone's own map remains on
MapTiler.

## Architecture

```text
Cloud Run job watch-tiles-refresh (weekly, default Sunday 04:00 Asia/Ho_Chi_Minh)
  -> gs://<project>-watch-tiles/watch-tiles/versions/<version>/bundle.tar.gz
  -> gs://<project>-watch-tiles/watch-tiles/current/manifest.json
  -> Pi watch-tiles-sync.timer (pull, verify, atomic swap)
  -> /home/archlinux/roadassist-watch-tiles/runtime/watch-tiles/current
  -> Pi gateway Caddy :8080, path /watch-tiles/* (WATCH_TILES_AUTH_TOKEN)
  -> API /map/watch-tiles/... (WATCH_TILES_URL + WATCH_TILES_AUTH_TOKEN)
  -> phone WatchMapRenderer (Canvas tile compositor)
  -> XMS mapMeta/mapChunk frames -> watch
```

`infra/watch-tiles/` is independent from the radio lifecycle. `infra/radio/setup.sh`
does not manage it, and `infra/radio/docker-compose.yml` no longer contains
Caddy or the tile mount. `infra/pi-gateway/` owns the Pi Caddy container on
`127.0.0.1:8080`, serves `/watch-tiles/*` from a read-only mount under
`/srv/watch-tiles`, and proxies Valhalla routes to `valhalla:8002`.

The existing single Tailscale Funnel remains; no second hostname or port is
created. Routing and watch tiles now have separate tokens:
`ROUTING_AUTH_TOKEN` (same value as `VALHALLA_AUTH_TOKEN`) for Valhalla paths
and `WATCH_TILES_AUTH_TOKEN` for `/watch-tiles/*`. Cross-token requests return
`401`. The API uses `WATCH_TILES_URL` and `WATCH_TILES_AUTH_TOKEN` and has no
fallback to routing credentials; the phone never receives either Pi token.

## Coverage and tile format

- Boundary: merged TP. Hồ Chí Minh (`VNM.032`, 6,746.9 km², source OCHA HDX
  COD-AB 2026-12-08, effective 2026-02-18, 14 polygons). This is merged
  TP.HCM coverage, not all of Vietnam.
- Source: Geofabrik `vietnam-latest.osm.pbf`; Planetiler builds OpenMapTiles
  vector tiles; Chromium (under Xvfb with Mesa llvmpipe software GL) and
  MapLibre GL JS render tiles at 256 px per output tile, with tile selection
  clipped to the boundary.
- Output: `light` and `dark` themes, z14-17, 256 px WebP tiles (quality 70 by
  default), plus a versioned gzipped bundle and manifest.
- Attribution: `© OpenStreetMap contributors` (ODbL); OpenMapTiles schema
  attribution applies to the tile build.
- Watch frame composition uses the `light` tile set for the light theme and
  the `dark` tile set for dark and AMOLED themes. 3D tilt is disabled in the
  tile compositor; heading-up and north-up are applied on the phone Canvas.

## Manifest and bundle

`manifest.json` (at `current/manifest.json` and inside each version):

```json
{
  "version": "20261218T040000Z",
  "generatedAt": "2026-12-18T04:10:00+00:00",
  "format": "watch-tiles-v1",
  "tileSize": 256,
  "zoom": {"min": 14, "max": 17},
  "themes": ["light", "dark"],
  "bounds": {"minLat": 8.628, "maxLat": 11.501, "minLng": 106.326, "maxLng": 107.572},
  "tileCount": {"light": 0, "dark": 0},
  "totalTiles": 0,
  "bytes": 0,
  "sha256": "<bundle sha256>",
  "url": "https://storage.googleapis.com/<bucket>/watch-tiles/versions/<version>/bundle.tar.gz",
  "baseUrl": "https://storage.googleapis.com/<bucket>/watch-tiles/current",
  "attribution": "© OpenStreetMap contributors"
}
```

The bundle extracts to `<theme>/<z>/<x>/<y>.webp` paths plus `manifest.json`.
The Pi keeps the extracted versions under
`/home/archlinux/roadassist-watch-tiles/runtime/watch-tiles/versions/<version>`
and points the `current` symlink at the active version.

## Build cadence

Tiles are rebuilt weekly by default, matching the routing and gazetteer
artifact pattern, so OSM road changes reach the watch map without manual
rebuilds. Settings:

| Variable | Default |
|---|---|
| `WATCH_TILES_LOCATION` | `asia-southeast1` |
| `WATCH_TILES_REPO` | `roadassist` |
| `WATCH_TILES_BUCKET` | `<project>-watch-tiles` |
| `WATCH_TILES_PREFIX` | `watch-tiles` |
| `WATCH_TILES_JOB` / `WATCH_TILES_SCHEDULER` | `watch-tiles-refresh` |
| `WATCH_TILES_CRON` | `0 4 * * 0` |
| `WATCH_TILES_TIMEZONE` | `Asia/Ho_Chi_Minh` |
| `WATCH_TILES_THEMES` | `light,dark` |
| `WATCH_TILES_ZMIN` / `WATCH_TILES_ZMAX` | `14` / `17` |
| `WATCH_TILES_OSM_URL` | Geofabrik Vietnam latest PBF |
| `WATCH_TILES_MEMORY` / `WATCH_TILES_CPU` / `WATCH_TILES_TIMEOUT` | `16Gi` / `8` / `7200s` |
| `WATCH_TILES_KEEP_VERSIONS` | `4` versions retained in GCS |
| `WATCH_TILES_LOCAL_BUILD` | `0` (Cloud Build; `1` builds/pushes locally) |
| `WATCH_TILES_PI_TARGET` | `archlinux@192.168.50.237` |
| `WATCH_TILES_PI_ROOT` | `/home/archlinux/roadassist-watch-tiles` |
| `WATCH_TILES_SSH_KEY` | `~/.ssh/roadassist_pi` |
| `WATCH_TILES_SYSTEMD_SCOPE` | `system` (or `user` when sudo is unavailable and linger is enabled) |

## Commands

```bash
cd ROADASSISTAPP_BE
export GCLOUD_PROJECT=roadassistapp-c2e37

bash infra/watch-tiles/setup.sh setup      # image, bucket, job, scheduler, first build
bash infra/watch-tiles/setup.sh build      # run the Cloud Run job now
bash infra/watch-tiles/setup.sh image      # build/push only
bash infra/watch-tiles/setup.sh status
bash infra/watch-tiles/setup.sh remove     # remove scheduler/job; keeps bucket unless WATCH_TILES_PURGE=on

bash infra/watch-tiles/setup.sh pi-install # units and first sync (WATCH_TILES_SYSTEMD_SCOPE=user for user units)
bash infra/watch-tiles/setup.sh pi-sync
bash infra/watch-tiles/setup.sh pi-status
bash infra/watch-tiles/setup.sh pi-remove  # remove units; keeps tile data unless --purge
```

`setup.sh pi-install` copies `infra/watch-tiles/pi/` and
`infra/watch-tiles/tools/` to the Pi, creates `runtime/watch-tiles/versions`,
installs `watch-tiles-sync.service`, `watch-tiles-sync.timer`,
`watch-tiles-health.service` and `watch-tiles-health.timer`, and runs the
first sync. With `WATCH_TILES_SYSTEMD_SCOPE=user` it installs user units under
`~/.config/systemd/user` without sudo; the default installs system units.
`WATCH_TILES_DRY_RUN=1` prints cloud commands without executing them.

## Pi sync and cleanup

`pi/watch_tiles_sync.py`:

- takes `runtime/watch-tiles/sync.lock` and exits if another sync is active;
- fetches the manifest, validates `format: watch-tiles-v1`, version, themes,
  URL, and SHA-256;
- downloads the bundle with a size check, verifies SHA-256, safely extracts
  (rejects absolute paths, `..`, links, and special files);
- validates every theme directory and tile counts against the manifest;
- swaps the `current` symlink atomically only after validation; keeps the
  previous version when anything fails;
- prunes versions to two (current plus one previous) and writes `state.json`;
- records `lastCheckAt`, `lastCheckStatus`, `lastCheckedVersion` and
  `lastError` on every check, including up-to-date and failed runs;
- exits without swapping when the current version is already active.

`watch-tiles-sync.timer` runs Sunday 05:15, 07:15, 09:15, 11:15, 13:15 and
15:15 plus Monday 05:15 Asia/Ho_Chi_Minh, with `Persistent=true`. The extra
weekday catch-up polls are cheap no-ops when the manifest is unchanged, but
pick up builds that finish late or failed syncs. The sync needs no service
restart; Caddy serves the swapped `current` symlink directly.

`watch-tiles-health.timer` runs `pi/watch_audit.py` every 15 minutes. It
checks state/current/manifest consistency, heartbeat age, remote manifest
freshness and sync lag, sample light/dark tiles on disk, authenticated
gateway manifest and tile responses, and free disk space (2 GiB minimum).
Results are written under `runtime/watch-tiles/health/` (`latest.json`,
`health.jsonl`, retained 30 days). Failures send a transition webhook
(`WATCH_TILES_ALERT_WEBHOOK`, falling back to routing/radio alert webhook)
and exit non-zero.

Disk notes: the Pi currently has a 59 GB SD card with about 33 GB free; two
versions of merged-TP.HCM light + dark tiles use about 1.78 GB (207,236
files). Monitor disk/inode use and move the runtime to NVMe/USB if a longer
retention or larger coverage is needed; old Docker images are reclaimable
separately. On the current Pi `watch-tiles-sync.timer` and
`watch-tiles-health.timer` are active user units (`linger` enabled); the
15-minute audit writes `runtime/watch-tiles/health/latest.json` with
`ok: true`, checks authenticated gateway manifest/tile responses, and updates
the sync heartbeat on no-op runs.

Cleanup:

- `setup.sh remove` deletes the scheduler and Cloud Run job; the bucket is kept
  unless `WATCH_TILES_PURGE=on`.
- `setup.sh pi-remove` disables and removes the sync and health units; tile
  data stays unless `--purge` is passed. Pass `WATCH_TILES_SYSTEMD_SCOPE=user` for user
  units.
- The Pi gateway owns the `/watch-tiles/*` route and mount; an empty tile
  directory returns `404` for tile paths. Radio, Valhalla, and their units are
  not modified by this module.
- Cloud uploads are versioned with `public, max-age=31536000, immutable`; the
  current manifest is `no-cache, max-age=0`; old versions beyond
  `WATCH_TILES_KEEP_VERSIONS` are pruned after a successful upload.

## API endpoints

Both endpoints require the normal Firebase user token (`requireAuth`):

- `GET /map/watch-tiles/manifest` — returns the raw manifest JSON (not the
  canonical success envelope), `Cache-Control: public, max-age=300`.
- `GET /map/watch-tiles/:theme/:z/:x/:y` — returns `image/webp` bytes,
  `Cache-Control: public, max-age=86400`. `theme` is `light` or `dark`; `z`
  is `0..22`; `x`/`y` must be in `0..2^z-1`.

Upstream calls require `WATCH_TILES_URL` and `WATCH_TILES_AUTH_TOKEN`; there is
no fallback to routing URL or token. Upstream timeout is 5 s, with one retry
inside that deadline for transient connection failures. Status codes:
`400` invalid theme/coordinate, `401` missing/invalid user token, `404`
missing tile, `502` upstream unavailable/invalid/not configured, `504`
upstream timeout.

## Watchtop TUI

`infra/watch-tiles/tools/watchtop/` provides a Textual status dashboard and
`--once` JSON snapshot:

```bash
cd infra/watch-tiles/tools/watchtop
./run
./run --once
./pi-tui.sh
```

It shows a **PI RESOURCES** card (CPU/load, RAM, disk, temperature, 12V fan,
Pi fan, throttle, uptime/model) plus a structured status view with last pull,
latest GCS manifest, bundle name/size/SHA-256, expected versus on-disk tile
counts, zoom/themes and bounds, retained versions, disk free, gateway
HTTP/latency, sync heartbeat/check state, health-audit result/checks/problems
and 24-hour failures, both sync and health timer schedules, and last
sync/verify actions. It reads `runtime/watch-tiles/health/latest.json` and
`health.jsonl` alongside `state.json`; fresh no-op checks keep the badge
healthy, failed checks/audits show `WARN`, and missing/expired state shows
`STALE`/`ERROR`. Host metrics are collected on the Pi in the same SSH status
snapshot (and included under `host` in `--once`). Status auto-refreshes while
active; status collection, sync, verify, and logs run in background workers
with busy state.

Keys: `r` refresh, `p`/`Enter` preview tiles, `s` run sync (confirm), `v` real
verify of state/current/tiles/manifest/bytes/SHA-256/counts/gateway, `l`
scrollable logs with reload, `?` help, `q` quit. The preview is a full-screen
dynamic map viewport covering all visible tiles around the center (typically
~5×4 tiles), stitched and rendered with Pillow truecolor half-block cells and
a center crosshair. Tiles are read from the current Pi version (local or
batched over SSH), cached, and progressively updated as you pan. Preview keys:
arrows pan, `+`/`-` zoom preserving center, `t` light/dark, `r` reload,
`0`/`Home` recenter, `Esc`/`q` close. Missing/out-of-coverage tiles render a
neutral background with visible counts. `pi-tui.sh` collects snapshots from
the Pi over SSH while rendering locally. Tokens are read from a token file or
environment and never printed. The wrapper installs Textual, Rich, and Pillow
in `.venv`.

## Phone and watch side

- `ROADASSISTAPP_MOBILE/modules/watch-bridge/.../WatchMapRenderer.kt` fetches
  tiles via the API using the Firebase token configured by
  `WatchBridge.configureWatchTiles(baseUrl, token)`, caches them in an LruCache
  and `cacheDir/watch-tiles/`, composites 432x514 frames with heading-up or
  north-up rotation plus route/destination overlays, JPEG encodes, and sends
  them through the existing XMS `mapMeta`/`mapChunk`/`mapAck` protocol.
- `ROADASSIST_COMPANION` displays the static frame as Map + turns (default),
  full map, or text-only, with the text card kept visible until the first
  frame exists. Protocol details: `ROADASSIST_COMPANION/documentation/MAP_FRAMES.md`.
- Phone map/search stay on MapTiler; `ROADASSISTAPP_FE` does not consume these
  tiles.

## Verification and troubleshooting

Tests:

```bash
(cd functions && npx jest test/unit/utils/watchTiles.test.ts --runInBand)
python3 -m unittest discover -s infra/watch-tiles/tests -v
cd infra/watch-tiles/tools/watchtop && ./run --help >/dev/null
.venv/bin/python -m unittest discover -s tests -v
```

Manual checks after deployment:

```bash
curl -i -H "Authorization: Bearer $WATCH_TILES_AUTH_TOKEN" \
  http://127.0.0.1:8080/watch-tiles/current/manifest.json
curl -i -H "Authorization: Bearer $WATCH_TILES_AUTH_TOKEN" \
  https://routing-pi.tail6d9e76.ts.net/watch-tiles/current/light/16/52000/35000.webp
curl -i -H "Authorization: Bearer $VALHALLA_AUTH_TOKEN" \
  http://127.0.0.1:8080/status
```

| Symptom | Check |
|---|---|
| 401 from `/watch-tiles/*` | `WATCH_TILES_AUTH_TOKEN` bearer header is required; routing token must fail |
| 401 from routing paths | `ROUTING_AUTH_TOKEN` / `VALHALLA_AUTH_TOKEN` is required; watch token must fail |
| 404 for valid tile | Tile z/x/y outside generated coverage, or `runtime/watch-tiles/current` not populated |
| 502/504/not configured from API | `WATCH_TILES_URL`, `WATCH_TILES_AUTH_TOKEN`, gateway container, Funnel, and Pi tile route |
| Sync SHA mismatch | Re-run `pi-sync`; previous version stays current |
| Caddy mount missing | Check `infra/pi-gateway` compose mount and recreate gateway Caddy |
| Phone map not appearing | Watch text fallback works; check phone `RoadAssistMap` logs and Watch screen “Last frame” state |
