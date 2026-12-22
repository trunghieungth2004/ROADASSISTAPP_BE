# watchtop

Textual dashboard for the watch tiles sync, latest manifest, gateway status,
and actual rendered tiles.

```bash
./run
./run --once
./pi-tui.sh
```

`./run` creates `.venv` and installs `requirements.txt` (Textual, Rich,
Pillow). `--once` prints a JSON snapshot suitable for monitoring and alerts;
`pi-tui.sh` collects the snapshot from the Pi over SSH while rendering locally.
Tokens are read from the token file or environment and are never printed.

## Status view

The structured view auto-refreshes every 25 seconds while active and refreshes
in a background thread, so SSH/HTTP collection, sync, verify, and logs never
block the UI. The top **PI RESOURCES** card shows the Pi's CPU/load, RAM, disk,
temperature, 12V fan, official Pi fan, throttle state, uptime and model; it is
collected in the same status snapshot as the watch tile metadata (and also
appears in `--once` under `host`). Fan URL defaults to Pi-local
`http://127.0.0.1:8095` (`--fan-url` / `WATCHTOP_FAN_URL`).

Sections:

- **LAST PULL** — result, pull time, version, previous version, manifest URL
- **LATEST MANIFEST / BUNDLE** — latest GCS version, current match, generated
  time, bundle name/size/SHA-256, and version/sha256/bytes/tile-count checks
- **TILES** — total and light/dark counts, expected manifest counts, zoom/theme
  coverage, bounds, disk usage/free space, and retained versions
- **SERVICE** — gateway HTTP status/version/latency and systemd timer
  state/next/last run
- **ACTION** — current busy state and last sync/verify result/error

The separate `watch-tiles-health.timer` writes automated audit snapshots to
`runtime/watch-tiles/health/latest.json` and `health.jsonl`; `watchtop` reads
both files and the sync state heartbeat (`lastCheckAt`, `lastCheckStatus`,
`lastCheckedVersion`, `lastError`). The header shows both sync age and
heartbeat age, the `HEALTH AUDIT` section shows result/checks/problems,
24-hour failure count and latest failure time, and the service section shows
both `watch-tiles-sync.timer` and `watch-tiles-health.timer` states with
next/last times. Fresh no-op checks keep the badge healthy even when the
active tile version is old; failed checks or failed audits report `WARN`,
and missing/expired state reports `STALE`/`ERROR`. `v` verification includes
last-check status, heartbeat age and health-audit status.

`v` runs real verification: state/current consistency, non-zero tiles,
manifest fetch/version match, bundle bytes and SHA-256, expected tile counts and
total, and gateway version when configured. `s` runs sync after confirmation
and reports the result. `l` opens a scrollable log viewer with `r` reload.

## Keys

| Key | Action |
|---|---|
| `r` | Refresh status and latest manifest |
| `p` / `Enter` | Open the tile preview |
| `s` | Run watch-tiles sync now (confirm) |
| `v` | Verify bundle, counts, SHA-256, and gateway |
| `l` | Open scrollable sync logs |
| `?` | Help |
| `q` | Quit |

### Tile preview

The preview is a full-screen slippy-map viewport. It computes every tile
intersecting the current center/zoom/canvas (typically ~5×4 tiles), stitches
them into one map image, crops to the terminal aspect ratio, and draws
truecolor half-block cells with a center crosshair. Tiles are read from the
local root or batched into one SSH call for the Pi's current version, with a
160-tile LRU cache, progressive edge updates, and clear missing/out-of-coverage
handling. If Pillow is unavailable it falls back to metadata without crashing.

| Key | Action |
|---|---|
| arrows | Pan the map viewport |
| `+` / `-` | Zoom in / out preserving the geographic center |
| `t` | Toggle light / dark theme |
| `r` | Reload visible tiles |
| `0` / `Home` | Recenter on Ho Chi Minh City |
| `Esc` / `q` | Close preview |

The default view centers on Ho Chi Minh City at zoom 16 (clamped to the
manifest zoom range). Metadata shows theme, zoom, center coordinates, visible
tile grid, loaded/missing counts, loaded bytes, and fetch status; the header
shows version and manifest match.
