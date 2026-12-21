# Routing

The routing stack is a self-hosted Valhalla engine on the Pi, exposed through
Tailscale Funnel and Pi gateway Caddy, and called by `POST /routes`. Tiles are built by a
weekly Cloud Run job and pulled from GCS by the Pi. The backend resolves cache → Valhalla → hazard gate → width
gate, then records the live route for hazard push.

## Documents

- [Routing engine](./ENGINE.md) — Valhalla behavior, limits and costs
- [Control plane](./CONTROL_PLANE.md) — engine/node registry, agent, commands and teardown
- [Monitoring](./MONITORING.md) — routetop, health probes, history and gaps
- [Deployment](./DEPLOY.md) — engine provisioning, registration and validation

## Related

- [Watch map tiles](../maps/WATCH_TILES.md) — static watch tiles served through this same Funnel/Pi gateway Caddy/bearer-token line

- [Routing API](../api/API.md#post-routes-auth-rider-license)
- [Routing pipeline](../backend/PIPELINES.md#routing-pipeline)
- [Architecture](../architecture/ARCHITECTURE.md)
- [Infrastructure](../architecture/INFRASTRUCTURE.md)
- [Caching](../backend/CACHE.md)
- [Deploy](../operations/DEPLOY.md)
