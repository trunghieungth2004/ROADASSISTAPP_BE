# VietMap toll integration

VietMap supplies toll pricing. Valhalla remains the router. All VietMap calls are server-side; FE and Mobile only call the RoadAssist API.

## Credentials

Register at <https://maps.vietmap.vn/console-v2/register>. Verify the email within 24 hours. The second email, **Account Registration Information**, contains:

- **Services key** — Map APIs; backend only.
- **Tilemap key** — client map SDK; not used by this integration.

The keys are not interchangeable. A Map API called with the tilemap key returns `423`.

## Secret storage

The services key lives in `functions/config/toll.json`, encrypted by git-crypt:

```json
{
  "provider": "vietmap",
  "vietmap": {
    "apiKey": "SERVICES_KEY",
    "baseUrl": "https://maps.vietmap.vn"
  },
  "tollTally": {
    "apiKey": ""
  }
}
```

`functions/.gitattributes` contains:

```text
functions/config/toll.json filter=git-crypt diff=git-crypt
```

`scripts/lib/setup-secrets.sh` reads the JSON and writes `TOLL_PROVIDER`, `VIETMAP_API_KEY`, `VIETMAP_BASE_URL`, and optionally `TOLLTALLY_API_KEY` into `functions/.env`. It never prints values. If the key is empty, toll pricing stays disabled; if git-crypt is locked, the script fails.

Rotate a leaked key in **Consumers → Detail** before writing the new value. Never commit plaintext JSON or `.env`.

## Runtime settings

```text
TOLL_ENABLED=true
TOLL_PROVIDER=vietmap
VIETMAP_API_KEY=...
VIETMAP_BASE_URL=https://maps.vietmap.vn
VIETMAP_TIMEOUT_MS=5000
TOLL_CACHE_SECONDS=86400
```

`TOLL_ENABLED` is a feature flag, not a secret. Keep it `false` until staging validation.

## Endpoints used

### Route v4

```bash
curl -G 'https://maps.vietmap.vn/api/route/v4' \
  --data-urlencode 'apikey=SERVICES_KEY' \
  --data-urlencode 'point=10.776,106.700' \
  --data-urlencode 'point=10.970,107.180' \
  --data-urlencode 'vehicle=car' \
  --data-urlencode 'annotations=toll'
```

`point` is `lat,lng`. The response supplies `toll_cost`, `tolls[].price`, `type`, and `lat`/`lng`. Route v4 prices VietMap’s own route, so the RoadAssist response labels it an estimate.

### match-tolls

```bash
curl -X POST 'https://maps.vietmap.vn/api/match-tolls?apikey=SERVICES_KEY&vehicle=1' \
  -H 'Content-Type: application/json' \
  -d '[[106.700,10.776],[106.750,10.850],[107.180,10.970]]'
```

The body is an ordered array of `[lng,lat]` points. `vehicle=1` is the car class. The backend samples the Valhalla geometry to at most 200 points. Sparse start/end points return `400 ERROR_INVALID_PATH`. The response supplies station IDs, names, entry/exit roles, and prices, but no coordinates.

## RoadAssist API

- `POST /routes` — primary route `tolls` object; `avoidTolls`, `includeTolls`.
- `POST /routes/tolls` — on-demand quote for a selected alternative; geometry plus origin/destination fallback.
- `tolls.stations[]` — `id`, `name`, `address`, `type`, `price`, and optional `lat`/`lng`.
- Bike/foot — `applicable: false`, no provider call.
- `avoidTolls` — Valhalla `use_tolls: 0` + `toll_booth_penalty: 1800`; warning when tolls remain.

## Caching

Toll quotes are stored in the `toll_quotes` collection for `TOLL_CACHE_SECONDS` (default 24 hours). The key covers provider, vehicle class/capacity, and rounded points or geometry. Cache read failures fall through to the provider.

## Limits observed

- Route v4 car HCMC → Dầu Giây: 113,000 VND; 2-ton truck: 169,000 VND.
- Bike: 0 VND, no tolls.
- HCMC → Phan Thiết: 205,000 VND across two stations.
- `match-tolls` on a sampled 75 km geometry: 113,000 VND; no coordinates.
- Trial accounts have per-API daily caps; Traffic and Driving Alert are off by default.
