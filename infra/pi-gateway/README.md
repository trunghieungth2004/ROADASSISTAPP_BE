# Pi gateway

Dedicated ingress and authentication layer for API-to-Pi traffic. It owns the
Pi Caddy container on `127.0.0.1:8080` and serves both routing and watch tiles
with separate bearer tokens.

## Routes

- `/watch-tiles/*` -> read-only tile directory under `/srv/watch-tiles`
  (including the `current` symlink), authenticated with `WATCH_TILES_AUTH_TOKEN`.
- All other paths -> `valhalla:8002`, authenticated with `ROUTING_AUTH_TOKEN`.

The existing Tailscale Funnel (`https://routing-pi.tail6d9e76.ts.net`) continues
to proxy to `http://127.0.0.1:8080`; no second Funnel or hostname is added.

## Files

- `config/Caddyfile` - route and token policy.
- `docker-compose.yml` - Caddy container, attached to `roadassist-radio_default`.
- `.env` - deployed on the Pi with mode `0600`; contains both tokens and the
  tile directory path.
- `runtime/` - Caddy state directories.

## Deployment

```bash
bash infra/pi-gateway/setup.sh sync
```

Create `/home/archlinux/roadassist-pi-gateway/.env` on the Pi, stop the legacy
`roadassist-radio-caddy-1` container, then start the gateway:

```bash
bash infra/pi-gateway/setup.sh deploy
```

Set Functions runtime variables:

```text
WATCH_TILES_URL=https://routing-pi.tail6d9e76.ts.net/watch-tiles/current
WATCH_TILES_AUTH_TOKEN=<same value as gateway>
```

The routing environment stays on `VALHALLA_URL` and `VALHALLA_AUTH_TOKEN`;
`ROUTING_AUTH_TOKEN` on the gateway has the same value as
`VALHALLA_AUTH_TOKEN`.

## Operations

```bash
bash infra/pi-gateway/setup.sh status
bash infra/pi-gateway/setup.sh logs
bash infra/pi-gateway/setup.sh restart
bash infra/pi-gateway/setup.sh remove
```

`setup.sh` targets the Pi over SSH by default. Override `GATEWAY_PI_TARGET`,
`GATEWAY_PI_ROOT`, or `GATEWAY_SSH_KEY` as needed.

## Verification

```bash
curl -i -H "Authorization: Bearer $ROUTING_TOKEN" \
  http://127.0.0.1:8080/status

curl -i -H "Authorization: Bearer $WATCH_TILES_AUTH_TOKEN" \
  http://127.0.0.1:8080/watch-tiles/current/manifest.json

curl -i -H "Authorization: Bearer $ROUTING_TOKEN" \
  http://127.0.0.1:8080/watch-tiles/current/manifest.json
```

The last request must return `401`; the watch token must also return `401` for
Valhalla paths such as `/status`.
