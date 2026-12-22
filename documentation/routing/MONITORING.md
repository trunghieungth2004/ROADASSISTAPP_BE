# Routing TUI and monitoring

Routing monitoring is host-side and read-only by default. It probes the
public Valhalla engine and keeps history under `infra/valhalla/runtime/`.

### routetop

```bash
cd /home/archlinux/ROADASSISTAPP_BE/infra/valhalla
./tools/routetop/run
./tools/routetop/run --cloud
./tools/routetop/run --once
```

Local Pi view with hardware, routing telemetry and logs:

```bash
cd /home/archlinux/ROADASSISTAPP_BE/infra/valhalla/tools/routetop
./pi-tui.sh
```

This tunnels Valhalla, the radio `/health` endpoint, and the fan API
(`18093 -> Pi:8095`) over SSH and probes the Pi over SSH for container stats,
tile sync state, health-probe history and logs. `routetop` and `radiotop`
share the same Textual theme, header/status strip, resource cards, tabbed
table, scrollable dialogs, help screen and key conventions.

The TUI shows:

```text
Valhalla status, version and tiles age (red/STALE when the health probe reports stale tiles)
last smoke status, latency, distance, duration and age
latest health-probe result, error text and probe age
recent live POST /routes requests, newest first: origin/destination, distance,
  duration, source, hazards/warnings/stops flags, cache state and options
  (enter opens a fully scrollable detail view with stop coordinates)
Pi CPU, load, RAM, disk, temperature, custom 12V fan duty/RPM/mode, official
  Pi fan PWM/RPM, throttle and model (hardware only; no radio service fields)
Valhalla/Pi gateway Caddy container status, health, memory/limit, CPU and restarts
tile version, sync age, current symlink, manifest presence and retained sizes
24-hour probe availability, smoke p95, latest probe age/result and max gap,
  plus `tiles STALE` / `latest FAILED` and the last probe error
Valhalla or Pi gateway Caddy logs from the Pi, with warn/error filtering and auto-refresh
legacy Cloud Run revision when --cloud is used
```

The tab badge reports `OK`, `WARN` (stale tiles or failed/latest probe error)
or `ERR` (Valhalla status unreachable).

The Routes tab reads `/internal/routing/routes` with
`X-Routing-TUI-Secret`; the secret comes from the git-crypt protected
`functions/config/routingTui.json`. The feed keeps the 30 most recent routes;
a repeated cached request bumps the matching entry instead of adding a new
row. The Logs tab auto-loads when activated, pulls `docker logs` from the Pi
over SSH and refreshes while active.

Direct mode reads `VALHALLA_URL` and `VALHALLA_AUTH_TOKEN` from the environment
or `functions/.env`. The bearer token is only attached to Valhalla requests,
never to the radio health endpoint or the routing API.

Keys:

```text
r                    refresh status, hardware, routes and telemetry
s                    run route smoke
l / 2                open Logs and load recent Pi logs
v                    cycle log service (valhalla / pi gateway caddy)
f                    cycle log filter (all / warn+error)
1                    open Routes
enter                open route detail
question mark        help
q                    quit
```

### Pi health probes

The Pi runs `routing-health.service` every five minutes through the
`routing-health.timer` systemd unit against
`https://routing-pi.tail6d9e76.ts.net`, loading the bearer token from
`/home/archlinux/roadassist-radio/.valhalla.env`. History is written to
`/home/archlinux/valhalla/runtime/routing-health/` and retained for 30 days.
The smoke probe validates route status, distance and duration bounds. A local
`http://127.0.0.1:8002/status` probe is available for engine-only checks.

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
failed smoke route is `routing health degraded`. Tiles older than
`ROUTING_TILES_STALE_DAYS` (default 9 days) also mark the probe failed with a
`routing tiles stale` error and `tilesStale: true` in history. Recovery is
sent after a failed state. Set `ROUTING_ALERT_WEBHOOK` for transition alerts.
Cached Firestore routes are checked against the tile timestamp stored in
`routing_meta/tiles`; the 30-minute `sweepData` job refreshes it from Valhalla
`/status` `tileset_last_modified` (5 s timeout, failures preserve the previous
value). When the tile set is newer than an entry's `cachedAt`, that route is
re-solved and the same `routing_cache` document is overwritten. No Valhalla
call is added to the route cache-hit path. Admin can still force a full clear
with `POST /admin/engines/routing/cache/clear`.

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
routing-sync.timer      Sunday 03:30 and 06:00 (idempotent retry)
```

The sync timer runs `valhalla_sync.py`, verifies manifests and checksums,
writes `manifest.json` into the new version, atomically switches the version
and state, restarts Valhalla, verifies `/status` and rolls back on failure.
The health unit loads `.valhalla.env` for the bearer token. Duplicate user
crontab entries for routing health and tile sync are not needed once these
timers are installed.

Remove them with:

```bash
sudo tools/install_monitoring.sh --uninstall
```

The Pi routing engine stays warm; Cloud Run scale-to-zero is legacy only. Use
the Pi health timer plus an external Funnel probe for availability, and alert
on 5xx rate, route smoke failures and missing heartbeats.

### Admin UI

Engines section:

- Pending node approvals
- Node cards with heartbeat, host, metrics and revoke
- Engine cards for `routing-cloud` and `radio-dev`
- Radio start/stop/restart, pause/resume publish, diagnostics, logs
- Routing smoke test, restart, tile sync, diagnostics, logs
- Log dialog with raw text and download
- 15-second overview refresh

Pi routing restart, tile sync, logs and smoke use the node agent. Tile
build refresh (`/admin/engines/routing/refresh`) still triggers the Cloud Run
tile-build job; `/admin/engines/routing/sync` queues `VALHALLA_SYNC` on the Pi
to pull the current manifest immediately. Cloud Run legacy actions retain the
GCP adapter.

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
