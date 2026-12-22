# Routing deployment

Routing uses the self-hosted Valhalla image in `infra/valhalla/`. Production
routing runs on the Pi behind Tailscale Funnel and the Pi gateway Caddy. The Cloud Run engine
is no longer the serving path; the Cloud Run job still builds tiles weekly for
the Pi to pull.

## Modes

| `VALHALLA_MODE` | Build | Host |
|---|---|---|
| `cloud` | Cloud Build | Cloud Run |
| `local` | local Docker build | Cloud Run |
| `dev` | local Docker build | local `valhalla_service` container |

## Pi deployment

```text
Tailscale Funnel
  https://routing-pi.tail6d9e76.ts.net
    -> Pi gateway Caddy 127.0.0.1:8080 (ROUTING_AUTH_TOKEN)
    -> Valhalla 127.0.0.1:8002
```

Valhalla still runs from the radio Compose `routing` profile; Caddy is owned by
`infra/pi-gateway/`:

```bash
cd /home/archlinux/roadassist-radio
docker compose --profile routing up -d valhalla
bash /home/archlinux/roadassist-pi-gateway/setup.sh deploy
```

Tile data is pulled from the public current bucket:

```text
https://storage.googleapis.com/roadassistapp-c2e37-valhalla-tiles-public/current/manifest.json
```

The Pi runs `routing-sync.timer` on Sunday 03:30 and 06:00
Asia/Ho_Chi_Minh. `valhalla_sync.py` verifies checksums, writes
`manifest.json` into the version directory, atomically swaps the tile version
and state, restarts only Valhalla, verifies local `/status` and rolls back to
the previous version on failure. Install all routing timers with:

```bash
cd /home/archlinux/valhalla
sudo tools/install_monitoring.sh --root "$PWD" --user archlinux
```

Admins can also queue an immediate Pi sync through
`POST /admin/engines/routing/sync` (`VALHALLA_SYNC` agent command) after a
tile build. The Pi gateway Caddy writes JSON access logs to stdout, enforces
a 2 MB request body limit, and strips the upstream wildcard CORS header;
Valhalla and gateway Caddy both expose Docker healthchecks.

The routing API token is stored in the git-crypt protected
`functions/config/valhallaRouting.json` and synced into `functions/.env` as
`VALHALLA_AUTH_TOKEN`. On the Pi, the gateway reads
`ROUTING_AUTH_TOKEN` from `/home/archlinux/roadassist-pi-gateway/.env` (`600`);
set it to the same value. The gateway Caddy requires
`Authorization: Bearer <routing token>` for Valhalla paths and
`Authorization: Bearer <watch token>` for `/watch-tiles/*`, returning `401`
otherwise. After changing tokens, recreate the gateway Caddy:

```bash
cd /home/archlinux/roadassist-pi-gateway
docker compose up -d --force-recreate caddy
```

Watch tiles are mounted read-only from
`../roadassist-watch-tiles/runtime/watch-tiles:/srv/watch-tiles:ro` by the
gateway, using a separate `WATCH_TILES_AUTH_TOKEN`. `/route` still proxies to
Valhalla unchanged; no second Funnel path, port, or hostname is created.
Tile build, Pi sync, auth, and cleanup live in
[WATCH_TILES.md](../maps/WATCH_TILES.md); radio `setup.sh` and
`infra/radio/docker-compose.yml` do not manage Caddy or watch tiles.

## Legacy Cloud Run setup

```bash
bash infra/valhalla/setup.sh -cl
```

Use `-cb` for a Cloud Build image, `-cl` for a local build pushed to Cloud
Run, or `-ll` for a local engine. The setup provisions the image, Cloud Run
service, `VALHALLA_URL`, optional weekly tile refresh and the engine registry
manifest. It runs a route smoke test before registering the engine. Full
provisioning details are in [Deploy](../operations/DEPLOY.md) and
[Infrastructure](../architecture/INFRASTRUCTURE.md).

## Runtime

- Image: `valhalla-vietnam`, tiles baked at build and served from `tiles.tar`
- Cloud Run: 4 GiB / 2 vCPU, `:8002`, max 2 instances
- Cache: `routing_cache`, 30-day TTL; production recommends 90 days; entries
  older than `routing_meta/tiles` `tilesetLastModified` (refreshed by
  `sweepData` from Valhalla `/status`) are invalidated
- Valhalla timeout: 15 seconds, 3 attempts with 250/500 ms backoff
- Hazard detours: up to 4 attempts with `exclude_polygons`
- Route options: up to 5 stop-less, 1 with stops

The API contract is [API → Routing](../api/API.md#post-routes-auth-rider-license). The request flow is
[Routing pipeline](../backend/PIPELINES.md#routing-pipeline).

## Registration

`infra/valhalla/setup.sh` writes
`functions/.engine-registry/routing-cloud.json` and calls
`POST /engines/register`. `ENGINE_REGISTRY_SECRET` comes from
`functions/config/engineRegistrySecret.json`.

See [Control plane](./CONTROL_PLANE.md) for engine records, node approval and
command handling.

## Validation

```bash
cd infra/valhalla/tools/routetop
./pi-tui.sh
```

`routetop` tunnels to the Pi and shows engine status and tiles age, Pi
hardware, Valhalla and Pi gateway Caddy container telemetry, tile-sync
telemetry, 24-hour probe availability, the 30 most recent live routes (newest
first; enter opens the route detail with steps and stop coordinates), smoke
latency and Valhalla or Pi gateway Caddy logs. The setup script also runs a Valhalla route smoke test with a
hazard exclusion polygon.

## Teardown

```bash
bash infra/valhalla/remove.sh
```

This removes the local container, Cloud Run service, refresh job, scheduler,
Artifact Registry images and the `VALHALLA_URL` line, deregisters the engine and
keeps the tiles bucket unless `VALHALLA_TILES_PURGE=on`.

## Related

- [Routing engine](./ENGINE.md)
- [Control plane](./CONTROL_PLANE.md)
- [Monitoring](./MONITORING.md)
- [Operations deploy](../operations/DEPLOY.md)
- [Infrastructure](../architecture/INFRASTRUCTURE.md)
