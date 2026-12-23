# Infrastructure (GCP)

How the Cloud pieces fit. Application layers are in
[ARCHITECTURE.md](./ARCHITECTURE.md); deploy steps in
[DEPLOY.md](../operations/DEPLOY.md).

```
                         ┌───────────────────────────────┐
                         │  Repo: infra/valhalla/        │
                         │  Dockerfile (Vietnam tiles    │
                         │  baked in, served from tar)   │
                         └───────────────┬───────────────┘
                                         │ gcloud builds submit
                                         │ (only when Dockerfile changes)
                                         ▼
┌──────────────┐        ┌───────────────────────────────┐
│ Cloud Build  │───────▶│  Artifact Registry (docker)   │
└──────────────┘  push  │  asia-southeast1 / valhalla / │
                        │  valhalla-vietnam:<docker-sha>│
                        └───────────────┬───────────────┘
                                         │ gcloud run deploy (on image change)
                                         ▼
                         ┌───────────────────────────────┐
                         │  Cloud Run: valhalla          │
                         │  legacy fallback, not serving  │
                         │  production routing             │
                         └───────────────┬───────────────┘
                                         │ HTTPS (VALHALLA_URL)
                                         ▼
┌─────────────────────────────────────────────────────────────-─────┐
│  Cloud Functions: api (gen 2, asia-southeast1, 512MiB, max 20)    │
│  Express + Firestore + Auth + Storage + FCM + Cloud Tasks client  │
└──────┬───────────────┬──────────────────┬───────────────┬─────────┘
       │               │                  │               │
       ▼               ▼                  ▼               ▼
┌─────────────┐ ┌────────────┐ ┌──────────────────┐ ┌──────────────┐
│ Firestore   │ │ Firebase   │ │ Cloud Tasks      │ │ FCM          │
│ (database)  │ │ Auth       │ │ hazard-push      │ │ (sendEach)   │
└─────────────┘ └────────────┘ └──────────────────┘ └──────────────┘
                                        │ OIDC → POST /push/deliver
                                        ▼
                               (back into api)
```

Routing production moved to the Pi: Tailscale Funnel → Pi gateway Caddy →
Valhalla on `127.0.0.1:8002`. The Cloud Run `valhalla` service is removed; the
weekly `valhalla-tiles-refresh` job remains the tile builder. The same gateway
Caddy also serves `/watch-tiles/*` static files from
`/home/archlinux/roadassist-watch-tiles/runtime/watch-tiles` (mounted
read-only at `/srv/watch-tiles`) for the watch map pipeline, using separate
routing and watch-tiles bearer tokens. Caddy is owned by `infra/pi-gateway/`,
not `infra/radio/`. The diagram above is retained as the historical Cloud Run
layout; the watch tile flow is in [WATCH_TILES.md](../maps/WATCH_TILES.md).

`firebase deploy` runs the functions `predeploy` hook first
(`env:sync-origins` → `env:check` → `lint` → `build` → `test:all`), so the
browser allowlist and env are validated **before** the function deploys.
Engine provisioning is a separate step (`npm run engine:deploy`). Emulator
runs do not trigger predeploy.

The diagram above is the default `cloud` engine mode (`VALHALLA_MODE`
unset in CI). `VALHALLA_MODE=local` builds the same image with local docker
and pushes it to the same repo before the same `gcloud run deploy`;
`VALHALLA_MODE=dev` skips Artifact Registry and Cloud Run entirely and runs
`valhalla_service` in a local `valhalla-local` container (`VALHALLA_URL`
becomes `http://localhost:8002`, emulator-only). The same modes are
selectable as `setup.sh` flags — `-cb` (cloud), `-cl` (local), `-ll` (dev);
an explicit flag beats `VALHALLA_MODE`. Full mode matrix:
[DEPLOY.md](../operations/DEPLOY.md#what-setupsh-does-idempotent-fast-when-unchanged).

## Services

| Service | Region | Shape | Source of truth |
|---|---|---|---|
| `api` (Cloud Functions) | `asia-southeast1` | gen 2 `onRequest`, 512MiB, 120 s, max 20 | `functions/` |
| `valhalla` (Pi 5) | Pi 5, `127.0.0.1:8002` | Pi gateway Caddy + Tailscale Funnel; 8GB Pi | `infra/valhalla/Dockerfile.pi` |
| Pi gateway (`caddy`) | Pi 5, `127.0.0.1:8080` | dedicated ingress/auth, separate routing and watch-tiles tokens | `infra/pi-gateway/` |
| `valhalla-vietnam` (Artifact Registry) | `asia-southeast1` | legacy Cloud Run image, kept for manual recovery | built by `setup.sh` |
| `valhalla-tiles-refresh` (Cloud Run Job + Scheduler) | `asia-southeast1` | opt-in weekly tile build/upload, 8vCPU/16GiB | `infra/valhalla/refresh.sh` |
| `valhalla` tile bucket | `asia-southeast1` | GCS volume for data-refresh mode (`tiles/current/`) | `infra/valhalla/build_tiles.py` |
| `watch-tiles-refresh` (Cloud Run Job + Scheduler) | `asia-southeast1` | weekly merged-TP.HCM z14-17 light/dark WebP build/upload, 16Gi/8vCPU, 2h timeout | `infra/watch-tiles/setup.sh` + `build/` |
| `<project>-watch-tiles` bucket | `asia-southeast1` | public read versioned bundles + `current/manifest.json` | `infra/watch-tiles/build/build.py` |
| Watch tile static route (Pi gateway) | Pi 5, `127.0.0.1:8080`, `/watch-tiles/*` | read-only mount `../roadassist-watch-tiles/runtime/watch-tiles:/srv/watch-tiles:ro`; `WATCH_TILES_AUTH_TOKEN`; same Funnel as Valhalla | `infra/pi-gateway/` + `infra/watch-tiles/pi/` |
| `hazard-push`, `dispatch-push` (Cloud Tasks) | `asia-southeast1` | queues, OIDC invoke; `dispatch-push` also carries the 15-minute mobile-tow offer expiry and 2-minute unfix grace actions | `npm run push:setup` |
| Scheduled functions | `asia-southeast1` | `sweepDispatch` (every 5 minutes: acceptance-SLA rebroadcasts, unfix grace, stale walk-ins, late tows, overdue mobile-tow offers, expired quotes and delay holds, unpaid payment reminders, booking reminders/no-shows), `sweepMaintenance` (every 15 minutes: warranty rework cleanup, chat expiry, stale provider presence), `sweepData` (every 30 minutes: flag expiry, expired active routes, routing-cache rows and engine logs) | `functions/index.ts` (see CACHE.md "Scheduled functions") |
| Firestore / Auth | `asia-southeast1` | database + auth, seed via `db:init` | `functions/` + console |
| Firebase Storage | `US-WEST1` | default bucket `<project>.firebasestorage.app` (photos and invoice PDFs) | console + `scripts/lib/setup-storage.sh` |

Photos and invoice PDFs live in the Firebase Storage default bucket
(`roadassistapp-c2e37.firebasestorage.app`); access is governed by
`rules/storage.rules` (per-user `flags`, signed-in
`dispatch`/`payments`, ≤800 KB image-only writes) and deployed by the
`storage` step of `scripts/deploy.sh` (`firebase deploy --only storage`).
Invoice downloads use Firebase download tokens stored in the PDF object's
`firebaseStorageDownloadTokens` metadata, so they need neither public object
access nor IAM signed URLs. The functions deploy best-effort grants the
runtime service account `roles/iam.serviceAccountTokenCreator` for legacy
signing paths; invoice downloads continue to work if that grant is denied.

## Radio pipeline

`infra/radio/` holds the PhoWhisper radio hazard pipeline. `LL` runs the
Docker Compose stack on a local machine or Pi. `LC` builds locally and deploys
a GCE VM; `CC` builds with Cloud Build and deploys the same VM stack. The VM
uses a persistent data disk for runtime state and model cache, the node agent
for control, and the radio monitoring timers. See
[DEPLOY.md](../operations/DEPLOY.md#radio-cloud-provisioning). The Pi production
node captures VOV91 and VOH3 at 60 seconds with the 30M Zipformer, transcribes,
extracts `FLOOD`/`ACCIDENT`/`OBSTRUCTION` candidates, geocodes against a local
HCMC gazetteer and publishes through the internal API. The Pi is the sole
broadcaster; the local x86 is an on-demand offline replay/benchmark lab with
the 68M Zipformer, not a 24/7 mirror. Gemini
extraction is available through `/radio/extract`; the canonical HCMC
geospatial source is a read-only SQLite + SpatiaLite artifact shared with the
Python `radio-geo-resolver` Cloud Run service. There is no JSON/legacy
resolver fallback; the radio node TUI displays the active SpatiaLite pipeline
and resolver status. See
[SQLITE_GAZETTEER.md](../radio/SQLITE_GAZETTEER.md). A weekly Cloud Run Job
builds and validates the SQLite gazetteer artifact; radio nodes pull the public
manifest during the common 23:00–04:45 downtime and swap with rollback. The
admin/mobile source UI is still pending. The Gemini key lives in the git-crypt protected
`functions/config/gemini.json`; MapTiler uses the same public key as FE/MOBILE
only for the separate `/radio/geocode` utility.
`setup.sh -ll` builds the radio image natively on the Pi; there is no arm64
image transfer.

The same Pi 5 can host the radio stack and Valhalla. The Valhalla image is
multi-architecture, but use an HCMC-only OSM extract and expect a long tile
build. Sizing, memory budgets, CPU pinning and tunnel guidance are in
[RADIO.md](../radio/RADIO.md#raspberry-pi-5).

## Engine control plane

`engine_nodes`, `engines`, `engine_commands` and `engine_logs` back the admin
Engines section. Cloud Run engines register through
`POST /engines/register` or the pending manifest replay in
`scripts/deploy.sh`. Local hosts run `roadassist-node-agent.service` as a
dedicated user with Docker group access; the agent polls outbound and accepts
a fixed command whitelist. New nodes require one-time admin approval.

Local logs are stored for 30 days in `engine_logs`, with known secret values
masked; Cloud Run logs are intended to use Cloud Logging. Full flow,
security and remaining GCP actions are in [control plane](../routing/CONTROL_PLANE.md).

## Env wiring

| Var | Consumer | Set by |
|---|---|---|
| `VALHALLA_URL` | `api` → Pi gateway → Valhalla | `functions/.env` + Tailscale Funnel |
| `VALHALLA_AUTH_TOKEN` | `api` → Pi gateway (routing only) | `functions/config/valhallaRouting.json` → `functions/.env`; Pi gateway `ROUTING_AUTH_TOKEN` |
| `WATCH_TILES_URL`, `WATCH_TILES_AUTH_TOKEN` | `api` → Pi gateway watch tiles (required) | `functions/.env`; no fallback to routing credentials |
| `ROUTING_TUI_SECRET` | `api` → routing TUI feed | `functions/config/routingTui.json` → `functions/.env` |
| `VALHALLA_SYNC_*` | Pi node agent → `valhalla_sync.py` | agent defaults (Pi paths) or `/etc/roadassist-agent.env` |
| `TOLL_PROVIDER`, `VIETMAP_API_KEY`, `VIETMAP_BASE_URL` | `api` → VietMap toll quotes | `functions/config/toll.json` → `setup-secrets` |
| `TOLL_ENABLED`, `TOLL_CACHE_SECONDS`, `VIETMAP_TIMEOUT_MS` | `api` toll behavior | `functions/.env` (manual) |
| `ROUTING_CACHE_TTL_SECONDS` | `api` | `functions/.env` (manual) |
| `ALLOWED_ORIGINS` | `api` | `functions/config/allowedOrigins.json` → `functions/.env` (`env:sync-origins`) |
| `FCM_ENABLED`, `CLOUD_TASKS_ENABLED`, `PUSH_DELIVER_URL`, `TASK_INVOKER_EMAIL`, `TASK_QUEUE_LOCATION` | `api` push paths | `functions/.env` (manual) + `push:setup` |
| `GEMINI_API_KEY`, `GEMINI_MODEL` | `/radio/extract` | `functions/config/gemini.json` → `setup-secrets` |
| `RADIO_GEO_RESOLVER_URL`, `RADIO_GEO_RESOLVER_AUTH`, `RADIO_GEO_RESOLVER_AUDIENCE`, `RADIO_GEO_RESOLVER_SECRET`, `RADIO_GEO_RESOLVER_TIMEOUT_MS` | `/radio/extract` | `functions/.env` (manual; required Spatialite resolver) |
| `RADIO_FALLBACK_CONFIDENCE`, `RADIO_GEMINI_MAX_ATTEMPTS`, `RADIO_GEMINI_RETRY_BASE_MS`, `RADIO_GEMINI_CIRCUIT_FAILURES`, `RADIO_GEMINI_CIRCUIT_COOLDOWN_MS`, `RADIO_GEMINI_QUOTA_COOLDOWN_MS`, `RADIO_CLOUDFLARE_TIMEOUT_MS` | `/radio/extract` | `functions/.env` (manual; fallback parity, 429 retry and quota circuit) |
| `MAPTILER_KEY`, `MAPTILER_GEOCODE_*` | `/radio/geocode` only | `functions/config/maptiler.json` → `setup-secrets` (same key as FE/MOBILE) |
| `RADIO_INGEST_SECRET` | `/radio/publish`, `/radio/extract`, `/radio/geocode` | `functions/config/radioIngestSecret.json` → `setup-secrets` |
| `ENGINE_REGISTRY_SECRET` | `/engines/register` | `functions/config/engineRegistrySecret.json` → `setup-secrets` |
| `RADIO_DEPLOY_MODE`, `RADIO_MODEL`, `RADIO_DEVICE`, `RADIO_SSH_TARGET` | `deploy.sh` radio step | shell |
| `VALHALLA_DATA_REFRESH`, `VALHALLA_TILES_BUCKET` | engine setup | shell |
| `WATCH_TILES_*` (bucket/job/cron/pi target/keep versions) | `infra/watch-tiles/setup.sh` | shell or `infra/watch-tiles/.env.example` values |
| `ROUTING_AUTH_TOKEN`, `WATCH_TILES_AUTH_TOKEN`, `WATCH_TILES_DIR`, `RADIO_NETWORK` | Pi gateway Caddy | `infra/pi-gateway/.env` |
| `GCLOUD_PROJECT` | scripts (`setup.sh`, `push:setup`) | shell (defaults to `.firebaserc`) |

`functions/.env` is gitignored; `functions/.env.example` documents every var.
