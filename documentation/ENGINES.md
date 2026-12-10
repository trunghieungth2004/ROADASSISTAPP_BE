# Engines

This page covers the routing engine behavior and the control plane
for the routing and radio engines.

## Routing engine

The backend used to route on a self-hosted OSRM instance with a custom
`motorbike.lua` profile; it now routes on self-hosted Valhalla
(`motor_scooter` costing). The migration decision is recorded in
[ARCHITECTURE.md](./ARCHITECTURE.md); provisioning in
[INFRASTRUCTURE.md](./INFRASTRUCTURE.md) / [DEPLOY.md](./DEPLOY.md).
This section is the usage-facing delta: what behaves differently in the app,
and what the new limits are.

### How a route is solved now

1. Cache lookup by `origin:stops:dest:widthBucket` (unchanged).
2. One `POST /route` to Valhalla (`motor_scooter`, no width params).
3. The geometry is checked against blocking hazard flags and measured
   hazard zones (unchanged hit-testing).
4. On a hit, re-solves carry every blocking circle as `exclude_polygons`,
   so the detour grows natively around the closure. The detour is
   **closure-aware**: each failed attempt merges the zones the re-solve
       newly crossed into the exclusion set and re-solves — up to
    `DETOUR_ATTEMPTS` = 4 attempts (`DETOUR_MAX_ZONES` = 8 zones),
    every attempt reusing the true reported radii (no growth). Anything still blocked returns soft-blocked
    (raw geometry + `hazards`) instead of `409` — except an
    origin/stop/destination sitting inside a flag's circle, which is
    refused with a named `409` (`EndpointBlockedError`: which control
    point + the flag), since no avoidance exists.

The old flow probed up to ~19 OSRM calls per incident (nearest-road
snapping + per-via re-solves) and stitched the winner in as a `via`
waypoint, which produced the backtrack-loop artifacts. The new flow
issues one engine call per option plus at most 4 detour attempts; when
an attempt-0 re-solve threads a gap and discovers 2+ new zones
(cascade), `steerThroughCorridor` (`service/routing/corridor.ts`)
evaluates up to 3 anchored multi-point solves around the blocked
cluster (8 bearings, shortest-duration clean one wins, otherwise the
chained solve stands) — the anchor stays server-side, and the response
has no waypoints to stitch.

### Route alternatives

Stop-less requests send `alternates: 4` (want = `MAX_ROUTE_OPTIONS` = 5)
in the single Valhalla call; Valhalla returns extras at top-level
`alternates[].trip`, parsed by `utils/valhalla.postRoutes` (entries without
a usable shape are skipped; entries with geometry identical to an
already-seen route are dropped by `dedupeRoutes`, so the engine can
never return two copies of the same route). Requests with `stops` omit
`alternates` and return one route. Cache entries store the routes array;
pre-alternatives single-route entries are still readable (legacy read),
and cached arrays are de-duplicated on read as well. The image pins
`max_alternates: 6` (server default is 2 — `alternates: 4` is refused
without it); see `infra/valhalla/Dockerfile`.

Per option, in order: the primary goes through the full hazard +
width-gate pipeline (detour on block). Each alternative gets the same
detour treatment via `buildAlternative` — a blocked alternative is
re-solved with `exclude_polygons`, not dropped on first contact. When an
alternative's detour still fails, it is kept as a soft-blocked option
(raw geometry + `hazards`) instead of disappearing. When several
options' detours converge on the same geometry, the copies are dropped
(`dedupeRoutes` on the final options, first kept) — the engine can
never return two copies of the same route. Width-only blocks
still drop the alternative (physical impossibility). A blocked primary
falls back to the first safe alternative; when nothing is safe, the
primary is returned soft-blocked (raw geometry + `hazards`) rather than
`409`. `active_routes` records the returned primary geometry. Block
decisions are logged as `[routing] primary-blocked / alt-width-drop /
alt-detour-failed / primary-fallback / detour-chained / corridor-steered`
with the route key
(`detour-chained` carries the newly discovered zone ids merged into the
exclusion set; `corridor-steered` carries the adopted steered distance).

Cost: still a bounded number of engine HTTP calls (`alternates: 4`
ride in the one base call; detours add at most 4 per blocked option,
plus up to 3 corridor-steering solves on cascade paths that discover
2+ new zones);
measured live at ~34–48 ms for 3 routes vs ~24–39 ms for 1 (≈10–15 ms
delta — the engine is self-hosted, so no per-call cost change). `409`
now only fires for width-only blocks, an origin/stop/destination inside
a flag zone (`EndpointBlockedError`), unreachable engine, or no engine
path.

### What changed in app usage

| Behavior | Before (OSRM) | Now (Valhalla) |
|---|---|---|
| Fresh-route `source` | `"osrm"` | `"valhalla"` (`"cache"` / `"detour"` unchanged) |
| Detour `via` | `{lat, lng}` waypoint clients could display | always absent (`null`) — there is no waypoint; FE already guards on it |
| Detour `hazards` | blocking zones of the base route | same |
| `distanceMeters` / `durationSeconds` | OSRM MLD + Lua scooter speeds | Valhalla `motor_scooter` costing — expect small differences for the same OD |
| Width shaping | engine-side: OSM `width`/`maxwidth` classes excluded per bucket (`exclude=narrowonly[,mediumonly]`) | engine is width-agnostic; the app probes width after the solve (`probeWidth`, 20 m pseudo-radius) and merges tight or blocking zones into the warnings |
| Untagged narrow OSM ways | avoided for MEDIUM/WIDE buckets | routable |
| No-route mapping | `code: NoRoute` → `404` | `error 442` → `404` (same app behavior) |
| Endpoint inside a closure | `409` after the probe loop burned calls | `409` naming the control point + flag (`EndpointBlockedError`), no detour attempted |
| Stops | up to 10, one call | up to 10, one call (`locations` in order) |

### Limits

| Limit | Value | Notes |
|---|---|---|
| Stops per request | 10 (app validation) | engine allows 50 locations; app stays the binding constraint |
| Route options | up to 5 (`MAX_ROUTE_OPTIONS`), stop-less requests only | `alternates: 4` in the one Valhalla call (needs image `max_alternates: 6`); identical engine alternates are dropped (`dedupeRoutes`, also applied to cached arrays); blocked options return soft-blocked with `hazards` instead of `409` |
| Route distance | 500 km (engine `max_distance`, `motor_scooter`) | **new**: OSRM had no cap — intercity routes (e.g. HCMC → Hanoi) are refused by the engine and surface as `500`, not `404`/`409` |
| Avoidance budget | 100 km total `exclude_polygons` circumference (raised from the 10 km default in our image) | ~79 simultaneous 200 m flood circles; past it the engine 400s and the API returns `500` |
| Detour attempts | up to 4 chained attempts (`DETOUR_ATTEMPTS`), each re-solving with every zone discovered so far at true reported radii (no growth), then soft-blocked return; on a cascade (2+ new zones at attempt 0, two-point requests only) up to 3 anchored corridor solves are tried first and the shortest clean one wins | was up to 3 via-probing passes + `409`. Observed live: a concave wall of exclusion circles leaves near-tied engine corridors, and the unpinned solve can descend a side street and loop back (U-turn-shaped double-pass) while staying time-optimal — steering picks the cleaner-looking thread at equal cost, never a genuinely shorter one; outsized detours in dev almost always trace to the caller's own `"1"` flags (data, not code) |
| Detour extra distance | +15 km over base, then soft-blocked return (width-only blocks → `409`) | unchanged |
| Engine timeout | 15 s + 1 retry | unchanged (cold-boot tolerance) |
| Width gate radius | 20 m around incompatible segments | unchanged |
| Hazard radii / types / statuses | `FLOOD` 200 m, `OBSTRUCTION`/`ACCIDENT` 100 m; `"2"`/`"3"` (+ own `"1"`) | unchanged |
| Cache TTL | 30 d default, 90 d recommended prod | unchanged; detours stay uncached |

### Routing engine settings

What the engine is, how it is configured, and what the app assumes.
Sources: `infra/valhalla/Dockerfile`, `infra/valhalla/setup.sh`,
`functions/utils/valhalla.ts`, `functions/service/routingService.ts`,
`functions/service/routing/detour.ts`.

#### Image (`infra/valhalla/Dockerfile`)

- Base `ghcr.io/valhalla/valhalla:latest`; OSM extract baked at build
  time (default `asia/vietnam-latest.osm.pbf`, overridable via `OSM_URL`
  build arg). Tiles/admins/extract are built into the image
  (`valhalla_build_tiles` / `valhalla_build_admins` /
  `valhalla_build_extract`, served from `tiles.tar`).
- Engine config (`/data/valhalla.json`) is patched at build time:
  - `"max_alternates": 6` (server default is 2) — required for the
    app's `alternates: 4`. Requests above the server cap are refused.
  - `"max_exclude_polygons_length": 100000` (meters; raised from the
    10 km default) — the avoidance budget (~79 simultaneous 200 m
    flood circles; past it the engine 400s and the API returns `500`).
- Runtime: serves on `:8002` (`valhalla_service /data/valhalla.json`).
- Opt-in weekly refresh (`VALHALLA_DATA_REFRESH=on`) uses
  `infra/valhalla/Dockerfile.engine`: no baked tiles, GCS volume at `/gcs`,
  and `entrypoint.sh` restarts `valhalla_service` when
  `tiles/current/manifest.json` changes. `refresh.sh` builds/uploads the
  data with a Cloud Run Job; the engine image is not rebuilt weekly.

#### Provisioning (`infra/valhalla/setup.sh`)

- Three modes via `VALHALLA_MODE`: `cloud` (Cloud Build image +
  Cloud Run engine, default), `local` (local docker build + push +
  Cloud Run engine), `dev` (local docker build + local `valhalla-local`
  container on `VALHALLA_PORT`, default `8002`).
- Local-dev note: editing `/data/valhalla.json` inside a running
  container only takes effect after `docker restart <container>`; the
  edit lives in the container's writable layer until the container is
  removed or rebuilt, so bake durable changes into the Dockerfile sed.

#### App client (`functions/utils/valhalla.ts`)

- Costing is per-request (`costingForVehicle`): `motor_scooter` for
  two-wheelers, `auto` for `CAR`/`VAN`/`TRUCK` — both built-in profiles,
  no custom profile to maintain, no second instance. Car riders get
  motorways, car speeds, and OSM height/access rules; detours, closures,
  and `exclude_polygons` are costing-agnostic and unchanged. Route
  distance is capped by the engine at ~500 km for `motor_scooter`
  (intercity ODs surface as `500`); stock `auto` service limits already
  cover intercity distances. `VALHALLA_AUTO_MAX_DISTANCE` is an optional
  ops guard: when set, `auto` requests beyond that straight-line OD
  distance are rejected with `400` before touching the engine (unset by
  default).
- `POST {VALHALLA_URL}/route`, `VALHALLA_TIMEOUT_MS = 15000` with one
  fetch retry (cold-boot tolerance for a scale-to-zero engine).
- `alternates: want - 1` (capped at `MAX_ALTERNATES = 4`), stop-less
  requests only; extras arrive as top-level `alternates[].trip`
  (shape-less entries skipped, identical geometries dropped by
  `dedupeRoutes`: 32 sampled vertices rounded to 5 decimals).
- A trip whose merged shape has fewer than two coordinates (origin and
  destination collapsing to the same spot) is rejected as `404`
  `"No route found"` before any route is returned or cached — clients
  never receive a one-point `LineString`.
- `exclude_polygons` is sent as **raw rings** — an array of
  `[lng, lat]` point lists (`circleToRing`, `RING_STEPS` = 32 plus the
  closing vertex). This engine rejects the wrapped
  `{polygon, attribute}` shape with a 400, so do not "fix" the wire
  format without re-verifying against the running engine.

#### App caps

`MAX_ROUTE_OPTIONS = 5` (stop-less), `DETOUR_ATTEMPTS = 4`
(closed growing exclusion set per detour, true reported radii,
`DETOUR_MAX_ZONES = 8`),
`MAX_EXTRA_DISTANCE_METERS = 15000` over base, width pseudo-radius
20 m (`WIDTH_PSEUDO_RADIUS_METERS`), hazard radii `FLOOD` 200 m /
`OBSTRUCTION`+`ACCIDENT` 100 m with per-flag `radiusMeters` flooring up.

### Operational side-by-side

| | Before (OSRM) | Now (Valhalla) |
|---|---|---|
| Image | `osrm-motorbike`, 4.94 GB (graph baked at build) | `valhalla-vietnam`, 2.19 GB (tiles baked at build, served from `tiles.tar`) |
| Runtime RAM | ~2.8 GiB | ~1 GiB |
| Cloud Run shape | 8Gi / 2 vCPU, `:5000` | 4Gi / 2 vCPU, `:8002` |
| Profile | custom `motorbike.lua` (speeds + width classes) | built-in `motor_scooter`, no profile to maintain |
| Provisioning | `infra/osrm/setup.sh` (`OSRM_MODE`, `OSRM_URL`) | `infra/valhalla/setup.sh` (`VALHALLA_MODE`, `VALHALLA_URL`), same 3 modes |
| Posture | scale-to-zero, max 2 | unchanged |

Rollback: the `osrm-local` container is stopped (image retained locally and
in Artifact Registry); restarting it and pointing `VALHALLA_URL` back is
*not* sufficient — the request/response contract differs, so a rollback
also needs the pre-migration `routingService` + `detour*` code (still in
git history).

## Control plane

Admin management for the routing engine and the radio pipeline. The registry
is hosting-agnostic: Cloud Run engines use the GCP adapter, local engines use
the node agent.

### Current scope

- Routing: Valhalla on Cloud Run.
- Radio: Docker Compose on the dev machine, Pi, or a GCE VM (LC/CC).
- Future: a Pi node can host radio and Valhalla; the same agent manages both.

### Records

`engine_nodes`:

```json
{
  "id": "node-dev",
  "label": "Dev radio host",
  "hosting": "LOCAL_DEV",
  "status": "ONLINE",
  "agentVersion": "0.1.0",
  "capabilities": ["RADIO"],
  "metrics": {"load1": 0.4, "memory": {}, "disk": {}, "temperatureC": null},
  "approvedAt": "...",
  "approvedBy": "<admin uid>",
  "lastHeartbeat": "..."
}
```

`engines`:

```json
{
  "id": "radio-dev",
  "kind": "RADIO",
  "hosting": "LOCAL_DEV",
  "control": "AGENT",
  "nodeId": "node-dev",
  "status": "ONLINE",
  "model": "vinai/PhoWhisper-small"
}
```

```json
{
  "id": "routing-cloud",
  "kind": "ROUTING",
  "hosting": "CLOUD_RUN",
  "control": "GCP",
  "service": "valhalla",
  "region": "asia-southeast1",
  "url": "https://...",
  "image": "...",
  "version": "..."
}
```

### Registration

#### Cloud Run

`infra/valhalla/setup.sh` writes
`functions/.engine-registry/routing-cloud.json` after the smoke test and tries
`POST /engines/register` directly. If the endpoint is unavailable, the
manifest stays. `scripts/deploy.sh` has an `engines` step after functions that
replays every pending manifest and deletes successful ones.

This handles first deploy ordering:

```text
engine → push → storage → functions → engines → radio → indexes → seeds
```

`scripts/deploy.sh --only engines` retries pending registrations.

#### Local node

The agent calls `POST /nodes/register` with a 64-character secret. A new node
starts `PENDING`; commands are refused until an admin approves it in the
Engines panel. Re-registration with the same node ID and secret is accepted
after approval.

The node secret is stored in `/etc/roadassist-agent.env`, mode 600.

### Agent

`infra/node-agent/agent.py` runs as a system service:

```text
roadassist-node-agent.service
User=roadassist-agent
SupplementaryGroups=docker
```

Install from the compose directory:

```bash
sudo BACKEND_URL=https://api-pgjgmzblba-as.a.run.app \
  NODE_ID=node-dev \
  NODE_LABEL="Local radio host" \
  NODE_HOSTING=LOCAL_DEV \
  COMPOSE_DIR=/home/archlinux/ROADASSISTAPP_BE/infra/radio \
  RADIO_ENGINE_ID=radio-dev \
  RADIO_SERVICE=radio \
  RADIO_MODEL=vinai/PhoWhisper-small \
  ENABLE_VALHALLA=0 \
  bash /home/archlinux/ROADASSISTAPP_BE/infra/node-agent/install.sh
```

The installer creates the dedicated user, generates a secret when absent,
writes the systemd unit, adds the Docker group and starts the service. It
keeps `runtime/` and `models/` owned by the invoking user (or `RADIO_UID` /
`RADIO_GID`) so the radio container can still write its SQLite queue; the
agent only needs read access to the compose file and `.env`.

Re-running the installer reuses `NODE_ID`, `NODE_SECRET` and the other
settings from `/etc/roadassist-agent.env` unless they are passed explicitly,
so an approved node is not re-registered with a new secret.

Fixed command whitelist:

```text
RADIO_STATUS
RADIO_START
RADIO_STOP
RADIO_RESTART
RADIO_PAUSE_PUBLISH
RADIO_RESUME_PUBLISH
RADIO_LOGS
RADIO_DIAGNOSTICS
RADIO_TEST_TRANSCRIBE
RADIO_TEST_PROCESS
RADIO_SOURCES_STATUS
RADIO_SOURCE_SET
VALHALLA_STATUS
VALHALLA_RESTART
VALHALLA_SMOKE
VALHALLA_LOGS
NODE_DIAGNOSTICS
```

No arbitrary shell. Commands expire after two minutes.

Pause/resume uses `runtime/pause_publish`; the radio publisher writes a
`paused` dry-run decision while the file exists.

Test audio comes from a short-lived Storage signed URL; the agent writes it
under `runtime/uploads`, runs the radio CLI, deletes the local file and
returns the JSON result.

### Logs

Local logs are fetched with:

```text
docker compose logs --no-color --tail=N --since=...
```

Known secret values are masked. The result is stored in `engine_logs` with a
30-day `expiresAt`; admins can download it from the Engines panel. Every
download is audited.

Cloud Run logs come from Cloud Logging through
`POST /admin/engines/routing/logs`; the same admin viewer displays and
downloads them. The Cloud Run adapter also supports restart (same image, new
revision), tile-refresh job execution, smoke tests and routing-cache clear.

### Admin API

```text
POST /admin/engines/overview
POST /admin/engines/nodes/approve
POST /admin/engines/nodes/revoke
POST /admin/engines/command
POST /admin/engines/commands
POST /admin/engines/logs
POST /admin/engines/logs/download
POST /admin/engines/logs/list
POST /admin/engines/routing/refresh
POST /admin/engines/routing/logs
POST /admin/engines/routing/restart
POST /admin/engines/routing/smoke
POST /admin/engines/routing/cache/clear
```

Node-agent API:

```text
POST /nodes/register
POST /nodes/deregister
POST /nodes/heartbeat
POST /nodes/commands/next
POST /nodes/commands/result
```

Engine registration:

```text
POST /engines/register
POST /engines/deregister
X-Engine-Secret: ENGINE_REGISTRY_SECRET
```

### Teardown

- `infra/valhalla/remove.sh` deletes the local container, Cloud Run service,
  refresh job and scheduler, Artifact Registry images, the `VALHALLA_URL`
  line and any pending `functions/.engine-registry/<id>.json` manifest. It
  deregisters the engine record and keeps the tiles bucket unless
  `VALHALLA_TILES_PURGE=on`.
- `infra/node-agent/uninstall.sh` stops the service, deregisters the node
  with its stored secret, and removes the unit, environment file and agent
  directory. `REMOVE_USER=on` also removes the service user.
- `infra/radio/setup.sh -remove` uninstalls the monitoring timers and node
  agent, then stops the Compose stack and removes the radio image. Runtime,
  models, `.env` and `config/radio.json` are kept unless `RADIO_PURGE=on`.
  `-remove-cloud` deletes the cloud VM and optionally the data disk.
- Expired `engine_logs` rows are deleted by the `sweepData` scheduled
  function, so the 30-day retention is enforced in storage as well as at
  read time.

## Routing TUI and monitoring

Routing monitoring is host-side and read-only by default. It probes the
public Valhalla engine and keeps history under `infra/valhalla/runtime/`.

### routetop

```bash
cd /home/archlinux/ROADASSISTAPP_BE/infra/valhalla
./tools/routetop/run
./tools/routetop/run --cloud
./tools/routetop/run --once
```

The TUI shows:

```text
Valhalla status, version and tiles age
Cloud Run revision, image and instance bounds when --cloud is used
last smoke status, latency, distance and duration
recent Cloud Run logs
```

Keys:

```text
r   refresh status
s   run route smoke
l   load recent Cloud Run logs
q   quit
```

### Health probes

`tools/routing_health.py` runs every five minutes:

```text
GET  VALHALLA_URL/status
POST VALHALLA_URL/route    fixed HCMC smoke OD
```

It writes:

```text
runtime/routing-health/health.jsonl
runtime/routing-health/latest.json
```

A status-only failure is `routing health failed`. A reachable engine with a
failed smoke route is `routing health degraded`. Recovery is sent after a
failed state. Set `ROUTING_ALERT_WEBHOOK` for transition alerts.

### Audit and coverage

```bash
python3 tools/routing_audit.py --root "$PWD" --days 2 --cloud
python3 tools/routing_coverage.py --root "$PWD" --days 2
```

`routing-audit/latest.json` reports probe availability, degraded/failed
counts, smoke success, p50/p95/p99 latency, versions, status codes and probe
gaps. `routing-coverage/latest.json` reports probes by hour and smoke success.

### Timers

```bash
sudo tools/install_monitoring.sh --root "$PWD" --user "$USER"
systemctl list-timers 'routing-*'
```

Installed units:

```text
routing-health.timer    every 5 minutes
routing-audit.timer     daily 06:20
routing-coverage.timer  daily 06:25
```

Remove them with:

```bash
sudo tools/install_monitoring.sh --uninstall
```

Cloud Run is scale-to-zero, so zero idle instances is normal. Use Cloud
Monitoring uptime checks and alert policies for host-independent alerts,
5xx rate, cold starts and p95 latency.

### Admin UI

Engines section:

- Pending node approvals
- Node cards with heartbeat, host, metrics and revoke
- Engine cards for `routing-cloud` and `radio-dev`
- Radio start/stop/restart, pause/resume publish, diagnostics, logs
- Routing smoke test, restart, diagnostics, logs
- Log dialog with raw text and download
- 15-second overview refresh

Cloud Run routing actions use the GCP adapter: restart the same image as a
new revision, trigger tile refresh, read Cloud Logging, run a smoke test and
clear the routing cache. Agent commands are only used for local hosts.

### Security

- `ENGINE_REGISTRY_SECRET` is git-crypt protected in
  `functions/config/engineRegistrySecret.json` and synced by
  `npm run setup:secrets`.
- Node secrets are per-host, hashed in Firestore, and never returned by the
  admin API.
- New nodes need one admin approval.
- Node commands are a fixed whitelist with a two-minute TTL.
- The agent runs as a dedicated user with Docker group access; the compose
  path is fixed.
- Log downloads are audited and retained for 30 days.

### Remaining work

- Previous-revision rollback and Cloud Run traffic controls.
- Settings surface for radio auto-publish/confidence/windows and routing
  timeout/cache.
- Diagnostic bundle packaging.
- Optional agent fallback for tile builds when the Cloud Run Job fails.
