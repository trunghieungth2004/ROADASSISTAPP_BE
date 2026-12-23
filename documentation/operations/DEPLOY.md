# Deploy

First-time and routine deploys of the RoadAssist backend. Cloud layout is
described in [INFRASTRUCTURE.md](../architecture/INFRASTRUCTURE.md).

## One command

```bash
npm run deploy:all   # from functions/
```

Runs, in order: routing engine (`setup.sh -cl`: local docker build, push,
Cloud Run deploy, smoke test) → push queues + IAM (`push:setup`, both
queues; warn-and-continue) → storage bucket + rules
(`scripts/lib/setup-storage.sh`: enable APIs, verify/create the default
bucket, `firebase deploy --only storage`; warn-and-continue) →
`firebase deploy --only functions` → engine registrations (`engines`;
replays `functions/.engine-registry/*.json`) → radio (`RADIO_DEPLOY_MODE`,
off by default) → `firebase deploy --only firestore:indexes`
(warn-and-continue, so
an index API failure cannot block the function deploy) → `db:init` (role/status
seeds). The push step also
writes `PUSH_DELIVER_URL` / `DISPATCH_DELIVER_URL` into `functions/.env`
when absent (never overwrites). Before the functions step it also syncs
`functions/config/allowedOrigins.json` into `ALLOWED_ORIGINS` and validates
the env. Toll credentials live in `functions/config/toll.json` (git-crypt) and
are synced by `scripts/lib/setup-secrets.sh` into `TOLL_PROVIDER`,
`VIETMAP_API_KEY`, and `VIETMAP_BASE_URL`. `npm run valhalla:remove` remains the only
manual op (engine teardown). Every script that shells out to
`gcloud` (`deploy.sh`, `infra/valhalla/setup.sh`, `infra/valhalla/remove.sh`,
`push:setup`, `setup-storage.sh`) first proves the credential works via
`gcloud auth print-access-token` (shared `scripts/lib/gcloud-auth.sh` /
`functions/scripts/gcloudAuth.ts`) — re-run `gcloud auth login` on failure.
Full engine teardown (local
container, Cloud Run service, images, `.env` URL) is `npm run
engine:remove` (`infra/valhalla/remove.sh`; `valhalla:remove` alias).

Partial runs: `bash scripts/deploy.sh --only engine --only push`
(repeatable flags, canonical order kept), or bare `scripts/deploy.sh` on a
terminal for a numbered multi-select menu (`1 3`, `2-4`, `all`, empty =
all). Headless without flags runs everything. Use `--only functions` to
deploy functions without touching Firestore indexes, or `--only indexes`
to retry indexes alone.

The script snapshots your local `VALHALLA_URL` from `functions/.env`
first and restores it afterwards (trap-guarded, so even a failed deploy
can't leave it behind) — otherwise the deploy would repoint your next
emulator run at Cloud Run. Fast path for function-only changes:
`npm run deploy` (the `firebase.json` predeploy hook no longer touches
the engine — gates only: origins sync, `env:check`, `lint`, `build`,
`test:all`). Engine only:
`npm run engine:deploy` (`-cl`); local engine for emulator work:
`npm run engine:dev` (`-ll`, writes `VALHALLA_URL=http://localhost:8002`).
Raw `firebase deploy` likewise skips engine provisioning: run `npm run
engine:deploy` first when the Dockerfile changed. The legacy
`SKIP_VALHALLA_SETUP=1`/`SKIP_OSRM_SETUP=1` flags are still honored by
`setup.sh` for direct invocations.

## Prerequisites

- `gcloud` authed against `roadassistapp-c2e37` (override with `GCLOUD_PROJECT`), with billing enabled.
- APIs enabled (one time):
  ```bash
  gcloud services enable artifactregistry.googleapis.com \
    cloudbuild.googleapis.com run.googleapis.com \
    --project=roadassistapp-c2e37
  ```
- `firebase` CLI authed, Node 22, `functions/` dependencies installed.
- `docker` with 6G+ free disk (the `-cl` engine build runs locally).
- Firestore database created in `asia-southeast1` (console, one time).
- Firebase Storage default bucket: the `storage` deploy step enables
  `firebasestorage.googleapis.com` / `storage.googleapis.com`, verifies (or
  creates) `roadassistapp-c2e37.firebasestorage.app`, and deploys
  `rules/storage.rules` — no manual console step required.

## Deploy

```bash
firebase deploy
```

The functions `predeploy` hook (see `firebase.json`) runs, in order:
1. `lint`, `build`, `test:all` — gates.

Engine provisioning is not part of predeploy: run `npm run
engine:deploy` (or full `npm run deploy:all`) beforehand so
`VALHALLA_URL` in `functions/.env` points at a live engine — otherwise
the deployed functions keep whatever URL `.env` already has.

## What setup.sh does (idempotent, fast when unchanged)

Engine mode is picked by `VALHALLA_MODE` (`cloud` default, `local`, `dev`),
or directly by flag — `setup.sh -cb` (cloud build, cloud deploy),
`-cl` (local build, cloud deploy), `-ll` (local build, local run);
an explicit flag beats `VALHALLA_MODE`, and `-h` prints usage:
unset + TTY prompts (`1/2/3`), unset + non-TTY (predeploy hook, CI)
defaults to `cloud` so deploys never hang on input. `local` builds the
image with local docker and pushes it to Artifact Registry (skips the
Cloud Build bill, needs docker + 6G+ free disk — the tile build peaks
~3 GB). `dev` builds locally and runs `valhalla_service` in a local
`valhalla-local` container instead of deploying Cloud Run, writing
`VALHALLA_URL=http://localhost:8002` (emulator/dev only — deployed
functions cannot reach `localhost`).

1. Image tag = sha of `infra/valhalla/Dockerfile`
   (`vietnam-<12 hex>`), so backend-only commits skip the rebuild.
2. Ensures the Artifact Registry repo
   `asia-southeast1-docker.pkg.dev/<project>/valhalla/valhalla-vietnam`
   (cloud/local only).
3. Fetches the Vietnam extract with resume + md5 check
   (`curl` in setup.sh for local/dev, a `busybox` step in
   cloudbuild.yaml for cloud mode — never `ADD <url>` in the
   Dockerfile, whose ETag revalidation BuildKit chokes on) into
   `infra/valhalla/region.osm.pbf` (gitignored), then builds
   (`gcloud builds submit` in cloud mode, `docker build` +
   `docker push` in local mode, `docker build` in dev mode) only when
   the tag is absent — extract → `valhalla_build_tiles`
   (`motor_scooter` needs no custom profile) → `valhalla_build_admins`
   → `valhalla_build_extract`, tiles baked into the image as
   `tiles.tar` (served from the tar so cold starts stay fast).
4. Declares the Cloud Run `valhalla` service
   (`--min-instances=0 --max-instances=2 --memory=4Gi --cpu=2`, 4Gi fits
   the Vietnam tiles in RAM at boot; Cloud Run requires ≥2 vCPU
   for 4Gi) — new revision only on change —
   then fails fast when the service has no URL yet.
5. Writes `VALHALLA_URL=<service url>` into `functions/.env` (line replace,
   dropping any legacy `OSRM_URL=` line).
6. Smoke-tests the live engine (`POST /route`, `costing: motor_scooter`
   with a real `exclude_polygons`, asserting `trip.status: 0` —
   proving both the costing and polygon avoidance parse),
   retrying up to ~5 min for tile load; fails the deploy on persistent
   failure. Optionally repeat the probe with `costing: auto` to prove the
   car path before enabling car riders in the app.
7. Prunes stale `valhalla-vietnam:*` images, keeping only the live digest —
   rebuilds never accumulate dead GBs in Artifact Registry.

Standalone run: `npm run valhalla:setup` from `functions/` (or
`bash infra/valhalla/setup.sh` from the root).

Host-side routing monitoring is separate from provisioning:

```bash
cd infra/valhalla
sudo tools/install_monitoring.sh --root "$PWD" --user "$USER"
```

See [routing monitoring](../routing/MONITORING.md).

## Valhalla weekly data refresh (opt-in)

The default engine image bakes the OSM tiles. A weekly data refresh avoids
rebuilding the engine image:

```bash
VALHALLA_DATA_REFRESH=on bash infra/valhalla/setup.sh -cl
```

When `on`:

- The engine uses `infra/valhalla/Dockerfile.engine` (no OSM/tiles).
- `infra/valhalla/refresh.sh setup` creates a GCS bucket
  (`<project>-valhalla-tiles` by default), a Cloud Run Job
  `valhalla-tiles-refresh`, and a Cloud Scheduler job weekly at
  `0 3 * * 0` Asia/Ho_Chi_Minh.
- The job downloads the PBF, builds `tiles.tar` + `admins.sqlite`, and
  uploads `tiles/current/{tiles.tar,admins.sqlite,manifest.json}` plus a
  versioned copy.
- The engine mounts the bucket at `/gcs` and its entrypoint restarts
  `valhalla_service` when `manifest.json` changes. No engine image rebuild
  and no Cloud Run revision update are required.
- The initial tile build runs during setup, before the engine deploy.
- Rollback: copy a previous `tiles/versions/<timestamp>/` pair back to
  `tiles/current/`, or re-run the job.

`setup.sh -cb` and `-ll` are not supported with data refresh yet; use
`-cl`. `remove.sh` deletes the refresh job and scheduler; the bucket is kept
for rollback.

## Watch map tiles (weekly build + Pi sync)

`infra/watch-tiles/` is a dedicated module, separate from the radio lifecycle.
It builds weekly merged-TP.HCM light/dark WebP tiles (z14-17) in a Cloud Run
job, uploads versioned bundles plus `current/manifest.json` to
`gs://<project>-watch-tiles`, and syncs them onto the Pi with its own systemd
timer. `infra/pi-gateway/` owns the Pi Caddy on `127.0.0.1:8080`: it serves
`/watch-tiles/*` with `WATCH_TILES_AUTH_TOKEN` and proxies Valhalla paths with
`ROUTING_AUTH_TOKEN`. The API proxies tile requests with explicit
`WATCH_TILES_URL` + `WATCH_TILES_AUTH_TOKEN` and does not fall back to routing
credentials. The existing single Tailscale Funnel remains; the phone map stays
on MapTiler.

The watch-tiles job runs 8 vCPU / 16 GiB with a 2h task timeout; Chromium
renders under Xvfb using Mesa llvmpipe software GL. The first full HCMC
z14-17 render runs about 20-25 minutes and currently produces 207,236 tiles
(268 MB bundle, about 890 MB extracted per version; two versions retained).

Cloud job and scheduler:

```bash
export GCLOUD_PROJECT=roadassistapp-c2e37
bash infra/watch-tiles/setup.sh setup     # image, bucket, job, scheduler, first build
bash infra/watch-tiles/setup.sh build     # run the job now
bash infra/watch-tiles/setup.sh status
bash infra/watch-tiles/setup.sh remove    # removes job/scheduler; keeps bucket unless WATCH_TILES_PURGE=on
```

Pi sync, gateway, and TUI:

```bash
WATCH_TILES_SYSTEMD_SCOPE=user bash infra/watch-tiles/setup.sh pi-install
bash infra/watch-tiles/setup.sh pi-sync
bash infra/watch-tiles/setup.sh pi-status
bash infra/watch-tiles/setup.sh pi-remove
bash infra/pi-gateway/setup.sh sync
bash infra/pi-gateway/setup.sh deploy
cd infra/watch-tiles/tools/watchtop && ./pi-tui.sh
```

`pi-install` uses `/home/archlinux/roadassist-watch-tiles`, installs
`watch-tiles-sync.service/.timer` (Sunday 05:15, 07:15, 09:15, 11:15, 13:15,
15:15 and Monday 05:15 Asia/Ho_Chi_Minh) and
`watch-tiles-health.service/.timer` (every 15 minutes), keeps two versions,
and verifies SHA-256 before atomically swapping
`runtime/watch-tiles/current`. The health watchdog records heartbeats on
no-op checks, probes authenticated gateway manifest/tile responses and disk
headroom, and alerts via `WATCH_TILES_ALERT_WEBHOOK`. Use `WATCH_TILES_SYSTEMD_SCOPE=user`
for user units when sudo is unavailable and linger is enabled. The Pi gateway
reads `ROUTING_AUTH_TOKEN` and `WATCH_TILES_AUTH_TOKEN` from
`/home/archlinux/roadassist-pi-gateway/.env` (mode 600) and joins the existing
`roadassist-radio_default` Docker network to reach `valhalla:8002`. Stop the
legacy `roadassist-radio-caddy-1` container before starting the gateway.
`watchtop` shows tile sync/serving status and supports `--once` JSON.

Validation:

```bash
curl -i -H "Authorization: Bearer $WATCH_TILES_AUTH_TOKEN" \
  https://routing-pi.tail6d9e76.ts.net/watch-tiles/current/manifest.json
curl -i -H "Authorization: Bearer $WATCH_TILES_AUTH_TOKEN" \
  https://routing-pi.tail6d9e76.ts.net/watch-tiles/current/light/16/52000/35000.webp
curl -i -H "Authorization: Bearer $VALHALLA_AUTH_TOKEN" \
  https://routing-pi.tail6d9e76.ts.net/status
```

Wrong-path tokens must return `401`: the routing token cannot fetch
`/watch-tiles/*`, and the watch-tiles token cannot call Valhalla paths.

See [WATCH_TILES.md](../maps/WATCH_TILES.md) for the manifest schema, env
variables, coverage, cleanup semantics, API behavior, and troubleshooting.

## Radio pipeline

`infra/radio/` is a separate ASR/radio stack with its own Docker image.
`deploy:all` includes a `radio` step, but it is **off by default**:

```bash
RADIO_DEPLOY_MODE=off     # default; step skips
RADIO_DEPLOY_MODE=ll      # run here or prepare the Pi
RADIO_DEPLOY_MODE=lc      # local build, cloud VM
RADIO_DEPLOY_MODE=cc      # Cloud Build, cloud VM
```

`--only radio` uses `RADIO_DEPLOY_MODE`; the deploy script still uses the same
gcloud auth gate as every other step. Production radio audio retention is
`RADIO_AUDIO_RETENTION_GB=4` with
`RADIO_AUDIO_RETENTION_RESERVE_MB=2048` (runtime setting persists in
`runtime/radio-settings.json`; backup includes it). The production Pi image
was deployed by rsyncing `infra/radio` source while preserving `.env`,
`config`, `models`, and `runtime`, tagging the previous image for rollback,
building `roadassist-radio:local`, and recreating only the `radio` container
under the `music-gate` profile. On 2026-12-22 the retention deploy tagged
`roadassist-radio:pre-retention-20261222`; on 2026-12-23 the
resolver-timeout/coverage/ASR deploy backed up `.env` to
`.env.pre-timeout-20261223`, set `RADIO_EXTRACT_TIMEOUT_SECONDS=45`, tagged
`roadassist-radio:pre-timeout-20261223` (`23f897c61aab`), rebuilt
`roadassist-radio:local` (`d2b498c32917`), and recreated only `radio`. The
matching Functions deploy moved `api` to revision `api-00185-meq` with
`RADIO_GEO_RESOLVER_TIMEOUT_MS=15000`. On 2026-12-23 the
Cloudflare-parity/Gemini-retry-circuit/nightly-evaluation deploy moved `api`
to revision `api-00186-bor` (`RADIO_FALLBACK_CONFIDENCE=1` plus the retry and
circuit env values), backed up `.env` to `.env.pre-eval-20261223`, tagged
`roadassist-radio:pre-eval-20261223` (`d2b498c32917`), rebuilt
`roadassist-radio:local` (`b43340e4d8dd`), recreated only `radio`, and
activated `radio-eval.timer` in user scope on the Pi. On 2026-12-23 the
new-queue-failure evaluation fix was deployed by rsyncing source, backing up
`.env` to `.env.pre-queue-eval-20261223`, tagging
`roadassist-radio:pre-queue-eval-20261223` (`b43340e4d8dd`), rebuilding
`roadassist-radio:local` (`02e60b56d5a6`), and recreating only `radio`; backend
stayed on `api-00186-bor`. A reduced post-deploy evaluation (10 archive
records, 7 fuzzy samples, written to `/tmp`) returned 9/9 PASS with new queue
failures 0; the full production report remains the pre-fix `WARN` until the
next scheduled 02:30 run replaces it. The interactive deploy menu asks for the
radio mode when step 6 is selected. `LL` asks for the device (`here` or `pi`).
For `here`, it builds and starts the local node with the 68M Zipformer. For
`pi`, it installs Docker, Compose and `acl`, configures Docker log rotation,
applies the 40 °C fan curve, builds natively on the Pi, copies the 30M
Zipformer model/config/tools, writes a dry-run `.env`, and leaves the stack
stopped. Run `setup.sh -cutover` to stop local, migrate `radio.db`,
`queue.db` and state, start the Pi live, and install agent/monitoring.

```bash
RADIO_DEVICE=pi
RADIO_SSH_TARGET=user@host.tailnet
RADIO_REMOTE_DIR=~/roadassist-radio
RADIO_MODEL=small
RADIO_SSH_KEY=~/.ssh/roadassist_pi
```

The Pi build does not use buildx/QEMU or `docker save`. `RADIO_INSTALL_TORCH=0`
is the default and skips PyTorch for faster-whisper. `ASR_CPU_THREADS` defaults
to 4 and `RADIO_SEGMENT_SECONDS` defaults to 60 on the Pi; override with
`RADIO_PI_SEGMENT_SECONDS`. Root steps use `ssh -t` and the Pi sudo password;
`RADIO_SUDO_NOPASSWD=1` is only for hosts with passwordless sudo. Use
`RADIO_FAN_CURVE=off` to skip the fan change; `setup.sh -fan` and
`setup.sh -fan-off` apply or revert it alone. Pi setup defaults node/engine IDs
to node-level `node-pi`/`radio-pi` (source-suffixed IDs remain aliases), writes
the music-gate timeout/watchdog/stale and publish/cluster/health defaults, and
keeps only `RADIO_MUSIC_HEALTH_URL` for the music gate. Backend radio deploys
read `RADIO_INCOMPLETE_FALLBACK` (default off),
`RADIO_FALLBACK_CONFIDENCE=1` (Cloudflare on par with Gemini) and the
extraction timeout/retry/circuit budgets from `functions/.env`; the Spatialite resolver uses `RADIO_GEO_RESOLVER_URL`,
`RADIO_GEO_RESOLVER_AUTH`, `RADIO_GEO_RESOLVER_AUDIENCE`,
`RADIO_GEO_RESOLVER_SECRET` and `RADIO_GEO_RESOLVER_TIMEOUT_MS` (default and
deployed value `15000`, covering scale-to-zero resolver cold starts observed
at 5–10 s). The production Pi sets `RADIO_EXTRACT_TIMEOUT_SECONDS=45` so the
radio HTTP client outlasts the Gemini and resolver budgets. The resolver
stays scale-to-zero (`minScale=0`, `maxScale=5`, 30 s service timeout); if
cold starts exceed 15 s, redeploy with `RADIO_RESOLVER_MIN_INSTANCES=1` or
raise the client timeout. Gemini retry/circuit knobs are
`RADIO_GEMINI_RETRY_BASE_MS` (500), `RADIO_GEMINI_CIRCUIT_FAILURES` (3),
`RADIO_GEMINI_CIRCUIT_COOLDOWN_MS` (300000) and
`RADIO_GEMINI_QUOTA_COOLDOWN_MS` (900000); `RADIO_GEMINI_MAX_ATTEMPTS` (2)
bounds 429/5xx attempts. The monitoring installer also installs the read-only
`radio-eval.timer` (daily 02:30 Asia/Ho_Chi_Minh) for nightly evaluation; it
snapshots runtime data and never publishes or reprocesses records.

`LC` builds locally and deploys the GCE VM; `CC` builds with Cloud Build and
deploys the same VM. Both install the node agent and monitoring timers by
default. Standalone:
`npm run radio:setup --prefix functions`, or `bash infra/radio/setup.sh`
from the root. The Gemini key lives in the git-crypt protected
`functions/config/gemini.json`; the radio endpoint/secret lives in
`infra/radio/config/radio.json`. Deploy functions first when using Gemini so
`POST /radio/extract` is live, then set `RADIO_EXTRACTOR=gemini` and
`RADIO_EXTRACT_URL` in the radio environment. See
[PIPELINES.md](../backend/PIPELINES.md#radio-hazard-pipeline) for the pipeline and
gazetteer, and [RADIO.md](../radio/RADIO.md) for Pi sizing and local test commands.

## Radio cloud provisioning

`LC` and `CC` deploy the same Docker Compose stack to one GCE VM. `LC` builds
the image locally; `CC` builds it with Cloud Build. Both push to Artifact
Registry and deploy the VM from that image.

### Prerequisites

```text
gcloud authenticated
GCLOUD_PROJECT set or .firebaserc present
Compute Engine API enabled
Artifact Registry API enabled
Cloud Build API enabled for CC
Cloud Run, Cloud Scheduler and Cloud Storage APIs enabled for -gazetteer
service account can read Artifact Registry
```

Optional VM service account:

```bash
RADIO_CLOUD_SERVICE_ACCOUNT=radio-host@PROJECT.iam.gserviceaccount.com
```

It needs `roles/artifactregistry.reader`, `roles/logging.logWriter` and
`roles/monitoring.metricWriter`.

### LC flow

```bash
cd /home/archlinux/ROADASSISTAPP_BE/infra/radio
RADIO_MODEL=small bash setup.sh -lc
```

The setup ensures the Artifact Registry repository, IAP SSH firewall rule,
data disk and VM. It builds `linux/amd64` locally with buildx, pushes the
image, copies compose/config/tools to the VM, starts the stack, waits for
health, installs the node agent and installs the monitoring timers.

### CC flow

```bash
RADIO_MODEL=small bash setup.sh -cc
```

`infra/radio/cloudbuild.yaml` builds and pushes the image. The VM deploy path
is shared with LC.

### VM defaults

| Variable | Default |
|---|---|
| `RADIO_CLOUD_ZONE` | `asia-southeast1-b` |
| `RADIO_CLOUD_MACHINE` | `e2-standard-2` |
| `RADIO_CLOUD_VM` | `roadassist-radio` |
| `RADIO_CLOUD_DISK` | `roadassist-radio-data` |
| `RADIO_CLOUD_DISK_SIZE` | `100GB` |
| `RADIO_CLOUD_DISK_TYPE` | `pd-balanced` |
| `RADIO_CLOUD_BOOT_SIZE` | `50GB` |
| `RADIO_CLOUD_IMAGE_REPO` | `roadassist` |
| `RADIO_CLOUD_IMAGE_NAME` | `radio` |
| `RADIO_CLOUD_DIR` | `/opt/radio` |
| `RADIO_CLOUD_DATA_MOUNT` | `/data` |
| `RADIO_CLOUD_TAGS` | `roadassist-radio` |

Zipformer cloud example:

```bash
RADIO_CLOUD_MACHINE=e2-standard-4 bash setup.sh -lc
```

### State and models

The data disk holds:

```text
/data/runtime
/data/models
```

`/opt/radio/runtime` and `/opt/radio/models` are symlinks to the disk.
Cloud bundles ship the 68M Zipformer model into `/data/models`. Override with
`RADIO_CLOUD_ASR_BACKEND` and `RADIO_CLOUD_ASR_MODEL` when a different model
exists.

### Secrets and access

The bundle copies `.env`, `config/radio.json` and `config/sources.json` with
mode-600 permissions. For production, use Secret Manager or instance metadata.

Port `8090` stays on the VM loopback interface. Use IAP for the TUI and manual
checks:

```bash
gcloud compute ssh roadassist-radio \
  --zone asia-southeast1-b \
  --tunnel-through-iap \
  -- -L 8090:127.0.0.1:8090
```

### Weekly gazetteer refresh

The radio gazetteer is built by a separate Cloud Run Job, not by the radio
host or the Valhalla job:

```bash
cd /home/archlinux/ROADASSISTAPP_BE/infra/radio
GCLOUD_PROJECT=roadassistapp-c2e37 bash setup.sh -gazetteer
bash setup.sh -gazetteer-status
bash setup.sh -gazetteer-build
bash setup.sh -gazetteer-remove
```

The job uses 2 vCPU and 4 GiB, runs Sunday at 00:30 Asia/Ho_Chi_Minh, and
publishes `gazetteer/current/manifest.json` plus versioned
`hcmc_gazetteer.sqlite`, `validation.json` and `manifest.json` under
`gs://<project>-radio-gazetteer/gazetteer/`. The manifest is spatialite-only;
there is no JSON fallback. The bucket is public-read; the job writes with the
default compute service account. Validation rejects out-of-boundary
components, missing spatial indexes, invalid schema/SRID, unassigned admin
components and an entry drop over 5%.

Set `RADIO_GAZETTEER_SYNC=on` when deploying a radio node to install
`radio-gazetteer.timer` and point `RADIO_GAZETTEER_PATH` at
`/data/gazetteer/current/hcmc_gazetteer.sqlite`. The updater runs Sunday at
01:30 and 04:00 Asia/Ho_Chi_Minh, verifies SHA-256/size, validates SQLite,
swaps atomically, restarts the radio service and rolls back if `/health`
fails. It refuses to run outside `23:00–04:45` Asia/Ho_Chi_Minh unless forced.
Because SQLite is required, deploy with staged artifact / per-node cutover:
`GAZETTEER_PUBLISH_CURRENT=0` stages a GCS version; `gazetteer_sync.py
--stage-only` validates it on a node without switching live; then cut over and
promote `current`.

Deploy the Python spatialite resolver separately before deploying Functions;
the resolver image tag hashes `app/resolver.py` and related files, so
deploying the resolver service updates the same `radio-geo-resolver` Cloud Run
service in place (current production revision serves 100% traffic):

```bash
cd infra/radio
GCLOUD_PROJECT=roadassistapp-c2e37 bash cloud/resolver/setup.sh setup
```

Set `RADIO_GEO_RESOLVER_URL`, `RADIO_GEO_RESOLVER_AUTH`,
`RADIO_GEO_RESOLVER_AUDIENCE`, `RADIO_GEO_RESOLVER_SECRET` and
`RADIO_GEO_RESOLVER_TIMEOUT_MS` in `functions/.env`. Production revision
`radio-geo-resolver-00009-64d` serves 100% traffic with 1 vCPU / 1 GiB,
`minScale=0`, `maxScale=5` and a 30 s Cloud Run timeout; backend calls use
the 15 s client timeout. There is no resolver mode or JSON fallback: Functions
always call the Python resolver and fail closed.

See [SQLITE_GAZETTEER.md](../radio/SQLITE_GAZETTEER.md) for schema, clue
fields, resolver behavior, known limitations, staged deployment, rollback and
master teardown (`scripts/teardown.sh`) across cloud, local and Pi.

### Status and removal

```bash
bash setup.sh -status-cloud
bash setup.sh -remove-cloud
RADIO_PURGE=on bash setup.sh -remove-cloud
```

The VM is removed by default. The data disk, firewall rule and Artifact
Registry image are kept unless `RADIO_PURGE=on` is set.

### Validation without provisioning

```bash
RADIO_CLOUD_DRY_RUN=1 GCLOUD_PROJECT=test-project \
  RADIO_CLOUD_BUILD=cloud \
  bash infra/radio/cloud/deploy.sh deploy
```

The dry-run prints the gcloud and SSH actions without creating resources.

## Engine registry and node agent

`infra/valhalla/setup.sh` writes
`functions/.engine-registry/routing-cloud.json`, then tries
`POST /engines/register`. The `engines` deploy step replays any pending
manifests after functions deploy; `--only engines` retries them alone.
`ENGINE_REGISTRY_SECRET` comes from the git-crypt protected
`functions/config/engineRegistrySecret.json`.

The dev/Pi radio host runs `roadassist-node-agent.service` from
`infra/node-agent/`. A new node starts `PENDING` and must be approved once in
Admin → Engines. The agent handles start/stop/restart, pause/resume,
diagnostics, log tails and test transcription through a fixed command
whitelist. Install with `infra/node-agent/install.sh`; full details in
[control plane](../routing/CONTROL_PLANE.md).

## Remove (engine only)

```bash
cd functions
npm run valhalla:remove
```

`infra/valhalla/remove.sh` removes the engine without touching Cloud
Functions, queues or user data — idempotent, each step skipped when already
gone:

1. Removes the local `valhalla-local` container (dev mode) when present.
2. Deletes the refresh scheduler and Cloud Run Job when present.
3. Deletes the Cloud Run service `valhalla`.
4. Deletes every `valhalla-vietnam:*` image in the Artifact Registry repo,
   keeping the (empty) repo so the next `setup.sh` skips the create step.
5. Removes the `VALHALLA_URL=` line from `functions/.env` so nothing points at
   the deleted engine.
6. Removes any pending `functions/.engine-registry/routing-cloud.json`
   manifest and deregisters the engine record through
   `POST /engines/deregister`.
7. Keeps the tiles bucket by default; `VALHALLA_TILES_PURGE=on` deletes it.

The `artifactregistry` / `cloudbuild` / `run` APIs stay enabled (see
Prerequisites); nothing else in the project is affected. There is no
skip flag — removal only runs when invoked explicitly, never as part of
`firebase deploy`.

For a local radio host, `infra/radio/setup.sh -remove` stops the stack,
removes the image and uninstalls the node agent. The agent removes its
systemd unit, environment file and `/opt` directory, and deregisters the node
and its engines. The local cleanup keeps Docker and the data unless the prompt
is accepted or `RADIO_PURGE=on` is set.

For the Pi, `RADIO_SSH_TARGET=user@host.tailnet bash infra/radio/setup.sh
-remove` prompts `Remove ALL RoadAssist resources? [y/N]`. The default No
changes nothing. Yes removes the container/image, app root, runtime, models,
config, node agent and user, monitoring timers, Docker/Compose/`acl` installed
by setup when no other containers exist, Docker log rotation, the Compose
plugin symlink, the Docker group entry and the fan curve override, then
reboots. SSH access is kept. `RADIO_PURGE=on` skips the prompt and removes all;
`RADIO_PURGE=off` keeps data, models, config, Docker and the fan curve.
`RADIO_CLEANUP_DRY_RUN=1` prints the plan without deleting.

## After functions deploy

```bash
firebase deploy --only firestore:indexes   # composite indexes
  # (flags expiry + reporter history, saved routes/places incl. coord
  # dedupe, rating aggregates + dedupe, provider report queue + dedupe)
firebase deploy --only storage             # storage rules (default bucket)
cd functions
npm run db:init                            # seed roles + statuses
GCLOUD_PROJECT=roadassistapp-c2e37 npm run push:setup   # both push queues + IAM
```

Then set the remaining `functions/.env` vars (see `functions/.env.example`):
`ROUTING_CACHE_TTL_SECONDS=7776000`, `FCM_ENABLED` /
`CLOUD_TASKS_ENABLED` / `PUSH_DELIVER_URL` / `DISPATCH_DELIVER_URL` /
`TASK_INVOKER_EMAIL` for push — and redeploy functions once more so the
env takes effect. Verify with `npm run push:check` and one `POST /routes`
round-trip.

Browser origins are not edited by hand: list them in
`functions/config/allowedOrigins.json`, then run `npm run env:sync-origins`
from `functions/` (or any deploy path, which runs it automatically). The
script writes a comma-separated `ALLOWED_ORIGINS` line into `functions/.env`;
`env:check` rejects malformed entries and trailing slashes.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| predeploy fails at smoke with 400 `InvalidValue` | request shape drifted from what the engine accepts — check the smoke body in `setup.sh` against the Valhalla version |
| predeploy fails at smoke with timeouts | tiles still loading into a fresh instance; rerun — the retry loop usually covers it |
| `gcloud builds submit` fails | Cloud Build / Artifact Registry API not enabled, or no quota — see Prerequisites |
| routes 500 `Routing service unreachable` at runtime | `VALHALLA_URL` missing from deployed env (deployed with the skip flag, or `.env` lost) — check function env, redeploy |
