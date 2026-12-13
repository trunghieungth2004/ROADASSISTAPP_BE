# Routing deployment

Routing uses the self-hosted Valhalla image in `infra/valhalla/`. The engine
runs scale-to-zero on Cloud Run and is registered through the engine control
plane.

## Modes

| `VALHALLA_MODE` | Build | Host |
|---|---|---|
| `cloud` | Cloud Build | Cloud Run |
| `local` | local Docker build | Cloud Run |
| `dev` | local Docker build | local `valhalla_service` container |

## Setup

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
- Cache: `routing_cache`, 30-day TTL; production recommends 90 days
- Valhalla timeout: 15 seconds with one retry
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
cd infra/valhalla
./tools/routetop/run --cloud
```

`routetop` shows engine status, revision, image, instance bounds, smoke
latency and recent logs. The setup script also runs a Valhalla route smoke
test with a hazard exclusion polygon.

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
