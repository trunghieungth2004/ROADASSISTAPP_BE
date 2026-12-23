# Radio setup

Setup, sizing and host notes for the radio hazard pipeline. Pipeline
architecture, deployment modes, extraction, gazetteer and publishing live
in [PIPELINES.md](../backend/PIPELINES.md#radio-hazard-pipeline).

## Container layout

```text
infra/radio/
  Dockerfile
  docker-compose.yml
  requirements.txt
  .env.example
  app/
    config.py
    sources.py
    asr.py
    capture.py
    worker.py
    gate.py
    transcripts.py
    extract.py
    geocode.py
    geodb.py
    resolver.py
    jobs.py
    retention.py
    publish.py
    main.py
    cli.py
  data/
    hcmc_admin_areas.json
    hcmc_boundary.json
    hcmc_gazetteer.sqlite
    gazetteer_overrides.json
  scripts/
    build_boundary.py
    build_admin_areas.py
    build_spatialite.py
    validate_spatialite.py
    build_geo.sh
    convert_model.sh
  cloud/
    gazetteer/
      Dockerfile
      refresh.py
      requirements.txt
      setup.sh
    resolver/
      Dockerfile
      app.py
      requirements.txt
      setup.sh
  deploy/
    radio-health.service
    radio-health.timer
    radio-coverage.service
    radio-coverage.timer
    radio-audit.service
    radio-audit.timer
    radio-eval.service
    radio-eval.timer
    radio-backup.service
    radio-backup.timer
    radio-gazetteer.service
    radio-gazetteer.timer
  tools/
    audit_transcripts.py
    audit_daily.py
    backup_radio.py
    compare_nodes.py
    coverage.py
    healthcheck.py
    hotspots.py
    location_overrides.py
    rebuild_projection.py
    reprocess.py
    gazetteer_sync.py
    cleanup_legacy_geo.py
    replay_resolver.py
    eval_accuracy.py
    nightly_eval.py
    nightly_eval.sh
    build_hotwords.py
    export_bpe_vocab.py
    install_monitoring.sh
    install_gazetteer_sync.sh
    radiotop/
  config/
    radio.json
    gate.json
    gate-voh3.json
    gate-vov91.json
  runtime/
```

The backend radio service lives under `functions/service/radio/`:

```text
functions/service/radio/
  radioService.ts
  radioExtractService.ts
  cloudflareExtract.ts
  radioGeoResolver.ts
  radioIncidentRules.ts
  radioText.ts
  hcmcBoundary.ts
  mapTilerGeocoder.ts
  data/
    hcmc_boundary.json
```

The route, controller, auth middleware and request schema stay in the shared
layers: `functions/routes/radioRoutes.ts`,
`functions/controller/radioController.ts`,
`functions/middleware/radioAuth.ts` and
`functions/validation/schemas/radio.ts`.

`runtime/` holds segments, the recent-audio buffer, the optional retained
audio archive, `queue.db`, failures, transcripts, the dry-run outbox, the
`radio.db` incident projection, `location-overrides.json` and
`radio-settings.json`.
`models/` holds the Hugging Face cache, converted CTranslate2 models and the
sherpa-onnx Zipformer model. Both are mounted from the host and are gitignored.
The container runs as UID 1000, so `models/` must be writable by that user;
`setup.sh` creates both directories before Compose starts.

The canonical gazetteer is the SQLite + SpatiaLite database built from OSM,
clipped to the merged-HCMC polygon in `data/hcmc_boundary.json`, with admin
areas from `data/hcmc_admin_areas.json` (OCHA HDX COD-AB 2026 plus historical
province polygons). The builder, schema, clue parsing, resolver, rollout and
cleanup/teardown plan are documented in
[SQLITE_GAZETTEER.md](SQLITE_GAZETTEER.md); there is no JSON or legacy
resolver fallback. The Pi gateway (`infra/pi-gateway/`) owns Caddy and serves
routing and watch tiles on one Tailscale Funnel with separate tokens; radio
Compose no longer includes Caddy. The same pipeline publishes a weekly
artifact to GCS and updates each node during common downtime:

The resolver uses Vietnamese query normalization (`infra/radio/app/searchtext.py`)
for abbreviations, number words/digits and light phonetic confusions, plus
lazy fuzzy candidate retrieval for short corrupted clues. Exact normalized
lookup remains primary; fuzzy proposals pass through the same scope, locality,
anchor, component, traffic and ambiguity gates. Resolver output and persisted
incident/outbox/transcript records carry `matchMethod`, `matchScore`,
`matchMargin` and `collisionCount` (when available), and `GET /health` exposes
provider/resolver latency and timeout/rate-limit/error counters for reliability
analysis. The active gazetteer schema is v3 (geometric intersections, component
bridge/tunnel/layer/oneway attributes, expanded POI classes and variant
aliases), while the resolver keeps read compatibility with v1 and v2 artifacts
during staged rollouts. Backfill treats `runtime/location-overrides.json` as
authoritative: reject overrides are not auto-resolved, relocate overrides keep
exact human coordinates and structural IDs, and keep overrides preserve the
reviewed point/label.

```bash
cd infra/radio
RADIO_GAZETTEER_SYNC=on bash setup.sh -ll
GCLOUD_PROJECT=roadassistapp-c2e37 bash setup.sh -gazetteer
GCLOUD_PROJECT=roadassistapp-c2e37 bash cloud/resolver/setup.sh setup
```

The resolver runs scale-to-zero on Cloud Run (`minScale=0`, `maxScale=5`,
1 vCPU / 1 GiB, 30 s service timeout). Backend calls wait up to
`RADIO_GEO_RESOLVER_TIMEOUT_MS` (default 15000) so observed 5–10 s cold
starts complete instead of dropping incidents; lower-level timeouts previously
produced `resolver_error` drops. If a cold start exceeds 15 s, redeploy with
`RADIO_RESOLVER_MIN_INSTANCES=1` or raise the client timeout.

`RADIO_GAZETTEER_SYNC=on` sets
`RADIO_GAZETTEER_PATH=/data/gazetteer/current/hcmc_gazetteer.sqlite` and
installs `radio-gazetteer.timer`. The updater verifies the manifest and
SHA-256, validates SQLite, swaps atomically, restarts the radio service, and
rolls back on a failed health check. The radio image
and host runtime need `libsqlite3-mod-spatialite`; the Pi setup packages it in
the image. Same-name roads on the mainland and in Côn Đảo can span ~235 km;
extract candidates keep `componentSpanMeters` under a 500 km cap, and extract
API 4xx validation/rate-limit responses are not attributed to the resolver.
See
[PIPELINES.md](../backend/PIPELINES.md#weekly-gazetteer-artifact),
[SQLITE_GAZETTEER.md](SQLITE_GAZETTEER.md) and
[MONITORING.md](MONITORING.md).

## Local LL quick start

Prerequisites:

- Docker Engine with Compose. On the Pi, `setup.sh -ll` installs Docker,
  Compose and `acl` automatically.
- 4 CPU cores and 4 GB RAM for either Zipformer tier; 16 GB recommended for
  the PhoWhisper-medium fallback and for running Valhalla on the same machine.
- 50–80 GB free disk.
- A VOH3 FM 95.6 stream URL.
- The repo's git-crypt key unlocked, so `config/radio.json` is readable.

```bash
cd infra/radio
cp .env.example .env
mkdir -p models runtime
```

`config/radio.json` is git-crypt protected and holds the backend endpoint:

```json
{
  "apiUrl": "https://api-pgjgmzblba-as.a.run.app/radio/publish",
  "apiSecret": "same-as-RADIO_INGEST_SECRET"
}
```

Generate one secret and put it in both places:

```bash
openssl rand -hex 32
```

- `functions/config/radioIngestSecret.json`:
  `{"secret": "<generated>"}`
- `infra/radio/config/radio.json`:
  `{"apiUrl": "<full endpoint>", "apiSecret": "<generated>"}`

`npm run setup:secrets --prefix functions` copies the backend side into
`RADIO_INGEST_SECRET`. Leave both empty for dry-run-only LL testing.

The Gemini key is not in this container. Gemini lives in
`functions/config/gemini.json`. The backend `/radio/extract` endpoint calls
Gemini for the schema-constrained traffic decision, evidence quote and clue
fields, then sends the clue payload to the Python `radio-geo-resolver` Cloud
Run service backed by the same SpatiaLite database. There is no legacy
TypeScript or MapTiler incident-resolution fallback: if the resolver rejects
or is unavailable, extraction fails closed. `MAPTILER_KEY` remains only for
the separate `/radio/geocode` utility. Cloudflare fallback incidents are on
par with Gemini: `RADIO_FALLBACK_CONFIDENCE` defaults to `1` (the raw provider
confidence is kept in `providerConfidence`, `fallback: true` stays for
provenance, and the same quote/scope/resolver/confirmation gates apply).
Gemini returns a `checks` array
alongside `incidents`; missing checked locations produce a partial result with
`Thiếu địa điểm` by default (`RADIO_INCOMPLETE_FALLBACK=off`). Set
`RADIO_INCOMPLETE_FALLBACK=cloudflare` for automatic Cloudflare fallback on
incomplete results; provider 429/5xx/timeout errors fall back when
`RADIO_EXTRACT_FALLBACK=cloudflare`. Gemini 429 responses are retried within
`RADIO_GEMINI_MAX_ATTEMPTS` (2) using `RADIO_GEMINI_RETRY_BASE_MS` (default
500, capped at 5000 ms or `Retry-After`), and repeated 429s open a quota
circuit (`RADIO_GEMINI_CIRCUIT_FAILURES` default 3,
`RADIO_GEMINI_CIRCUIT_COOLDOWN_MS` 300000, quota-body cooldown
`RADIO_GEMINI_QUOTA_COOLDOWN_MS` 900000) that bypasses Gemini to Cloudflare
until a half-open probe succeeds. `GET /health` exposes
`extractor.geminiCircuit`, `lastGeminiAttempts` and `lastGeminiRetries`.
The total backend provider deadline is
`RADIO_EXTRACT_DEADLINE_MS` (default 25000), with
`RADIO_GEMINI_TIMEOUT_MS` (15000), `RADIO_GEMINI_MAX_ATTEMPTS` (2),
`RADIO_CLOUDFLARE_TIMEOUT_MS` (9000) and `RADIO_GEO_RESOLVER_TIMEOUT_MS`
(default 15000). The production Pi sets `RADIO_EXTRACT_TIMEOUT_SECONDS=45`
so the radio HTTP client outlasts the Gemini and resolver budgets; Cloud Run
Functions has a 120 s timeout. When both Gemini and Cloudflare fail,
the backend returns the original provider status with both error messages so
the radio worker can log and retry the real cause. Set
`RADIO_EXTRACTOR=gemini` and `RADIO_EXTRACT_URL` in `.env` to use that path
instead of local rules.

The worker client clamps candidate arrays to the backend contract
(`120` entity/component IDs, `120` component-scope entries, `10` codes per
scope, `60` components with `100` sampled points each) before posting.
Transient HTTP 429/5xx/network errors are retryable; permanent 4xx errors
fail a job immediately instead of being retried three times. The old
per-source 600-second `rate_limit_cooldown` skip is removed: a provider
outage raises a retryable extraction error rather than writing a final
no-incident decision and suppressing later traffic candidates. Existing
`RADIO_EXTRACT_COOLDOWN_SECONDS` remains parsed for compatibility but is no
longer used to skip calls.

Build and start:

```bash
cp config/sources.example.json config/sources.json
# edit config/sources.json and set the stream URL, then enable the source
docker compose build
docker compose up -d
```

Or use the local wrapper:

```bash
bash setup.sh -ll
```

`setup.sh -ll` asks for the device (`here` or `pi`). For `here`, it builds and
starts the local node with the 68M Apache Zipformer. For `pi`, it prepares the
Pi with the 30M small Zipformer and does not start radio:

- installs Docker Engine, Compose, `acl`, `curl` and `rsync`
- configures Docker log rotation
- applies the 40 °C official-header fan curve and reboots
- builds the arm64 image natively on the Pi with `INSTALL_TORCH=0`
- copies the Zipformer-vi-30M model, config, tools and deploy units
- writes `.env` from the local `.env` with `ASR_BACKEND=sherpa`,
  `ASR_CPU_THREADS=4`, `RADIO_SEGMENT_SECONDS=60`, dry-run settings and the Pi
  model path
- leaves the radio container stopped

Then run `setup.sh -cutover` to stop the local radio, migrate `radio.db`,
`queue.db`, location overrides, source state and `radio-settings.json`, start
the Pi live, and install the node agent and monitoring timers.

Non-interactive form:

```bash
RADIO_DEVICE=pi \
RADIO_SSH_TARGET=user@host.tailnet \
RADIO_REMOTE_DIR=~/roadassist-radio \
bash setup.sh -ll
```

`RADIO_MODEL` is only used by the PhoWhisper fallback; both live nodes use the
fixed Zipformer tiers.

The Pi setup uses native arm64 builds; it does not need buildx/QEMU or
`docker save`. The default SSH key is `~/.ssh/roadassist_pi`; set
`RADIO_SSH_KEY` to use another key. Root steps use `ssh -t` and the Pi sudo
password. Set `RADIO_SUDO_NOPASSWD=1` only when passwordless sudo is already
configured.

The fan curve is applied by default. Set `RADIO_FAN_CURVE=off` to skip it, or
use `setup.sh -fan` / `setup.sh -fan-off` to apply or revert it separately.
`RADIO_INSTALL_TORCH=0` is the default Pi build; the sherpa-onnx and
faster-whisper backends do not need PyTorch.

On the production deployment, `RADIO_SEGMENT_SECONDS=60` on the Pi. The Pi
runs VOV91 and VOH3 as the sole live broadcaster. The local x86 is an offline
replay/benchmark lab, not a required 24/7 mirror; start it on demand for
same-audio A/B tests. VOV91's configured music/quiet window is 02:00–06:00
local and VOH3 is off-air 23:00–05:00 local. Override the Pi default with
`RADIO_PI_SEGMENT_SECONDS`.

`RADIO_AGENT=on` (default) installs `roadassist-node-agent.service` during
cutover, so the host appears in Admin → Engines as a pending node. Set
`RADIO_AGENT=off` to run without admin control. `RADIO_MONITORING=on` installs
the radio health, coverage, audit and evaluation timers.

Check health:

```bash
curl -s http://localhost:8090/health
```

Transcribe a file:

```bash
curl -s -F "file=@sample.mp3" http://localhost:8090/transcribe
```

Run the full extraction and dry-run publish:

```bash
curl -s -F "file=@sample.mp3" http://localhost:8090/process
```

The result is written under `runtime/outbox/`.

The CLI works without the HTTP server:

```bash
docker compose run --rm radio \
  python -m app.cli transcribe /data/sample.mp3

docker compose run --rm radio \
  python -m app.cli process /data/sample.mp3
```

Place sample files under `runtime/`, which is mounted at `/data`.

If the container cannot read the key or write `runtime/` and `models/`,
align the host UID/GID with the container `radio` user or adjust the mount
permissions.

Start stream capture:

```bash
RADIO_STREAM_URL=<VOH3 FM 95.6 HLS URL>
RADIO_WORKER_ENABLED=true
RADIO_ACTIVE_WINDOWS=06:00-09:00,16:00-19:00
```

Set those in `.env`, then restart:

```bash
docker compose up -d
```

Leave `RADIO_ACTIVE_WINDOWS` empty to process every segment. On a Pi, start
with peak windows to keep CPU and thermals under control.

VOH3 FM 95.6 is the HCMC-only traffic channel. Its official stream URL is
embedded in the VOH radio page and contains a JWT valid until 2030-12-31:

```bash
curl -s https://voh.com.vn/radio-01240711000000003.html \
  | grep -oE 'https://1011337676[^"]+VOH-FM95\.6[^"]+\.m3u8' | head -1
```

If VOH rotates the token, rerun the command and update `RADIO_STREAM_URL`.
HLS capture omits `-reconnect_at_eof`; with that flag ffmpeg reconnects at the
end of each playlist window instead of refreshing the live playlist. The
capture log is written to `runtime/capture.log`. Capture exits parse the new
log tail for an upstream HTTP status or playlist/connection failure and keep
that reason in `last_capture_exit_reason` across restarts. Retry backoff is
capped at 15 seconds with jitter; sources can configure independent
`fallback_urls` and rotate across them on failure. Whitebox upstream 502
outages still lose audio while all endpoints fail; monitor the capture-gap
check rather than relying only on process exit counts.

Capture defaults:

```text
RADIO_SEGMENT_SECONDS=30
RADIO_SEGMENT_OVERLAP_SECONDS=5
RADIO_SEGMENT_FINALIZE_SECONDS=15
RADIO_QUEUE_DB=/data/queue.db
```

The worker processes only closed segments, keeps one segment for a 5-second
overlap with the next window, and retries failed jobs through the SQLite
queue. The last file is finalized after 15 seconds without a newer segment.
`GET /health` reports queue depth and the oldest pending job. See
[PIPELINES.md](../backend/PIPELINES.md#capture-and-queue) for the full flow.

Retention defaults:

```text
RADIO_SEGMENTS_MAX_FILES=300
RADIO_SEGMENTS_MAX_BYTES=536870912
RADIO_SEGMENTS_ZERO_GRACE_SECONDS=120
RADIO_FAILED_MAX_FILES=200
RADIO_FAILED_MAX_AGE_DAYS=7
RADIO_RETENTION_SWEEP_SECONDS=60
RADIO_AUDIO_RETENTION_GB=0
RADIO_AUDIO_RETENTION_RESERVE_MB=2048
RADIO_RETAINED_AUDIO_DIR=/data/retained-audio
```

Each sweep removes stale zero-byte segments and, when a cap is exceeded, the
oldest segments that are not the newest/open file and not referenced by a
pending or running queue job. `runtime/failed` is pruned by age first, then
by count. Set a cap to `0` to disable it. `GET /health` reports
`storage.segments` and `storage.failed` counts, bytes and ages. Current
production uses about 0.7 GB for radio runtime outside the shared routing
Valhalla directory; failed audio and transcripts are the largest bounded
radio stores at roughly 100 MB and 90 MB respectively.

`audioRetentionGb` is a bounded MP3 retention cap in GiB (1024³ bytes),
default off (`0`). The environment value seeds the default; a runtime change
persists atomically in `runtime/radio-settings.json` and overrides the
environment on restart. `GET /settings` and `PATCH /settings` use
`X-Radio-Control` like other control endpoints. `PATCH` accepts only a finite
non-negative `audioRetentionGb` up to 1024, rejects increases that would
consume more than retained bytes plus free data disk minus
`RADIO_AUDIO_RETENTION_RESERVE_MB`, and applies changes live without a worker
restart.

When enabled, the worker copies (hard-links when possible) each processed or
failed segment MP3 into `runtime/retained-audio/<source>/` before normal
cleanup or the failed move, then prunes oldest-first after each archive and
on every retention sweep. Setting `0` disables retention and clears the
archive. Active segments, queue segments, the recent buffer and the legacy
`RADIO_KEEP_AUDIO` switch keep their existing behavior. `GET /health` reports
`settings.audioRetentionGb` and `retention` (`bytes`, `count`,
`oldestAgeSeconds`, `newestAgeSeconds`, `limitBytes`, `enabled`, `path`);
`/health/summary` carries the same fields. The backup tool includes
`radio-settings.json`; the archived audio itself is not backed up.

Recommended production sizing is `audioRetentionGb=4` with a 2 GiB reserve.
At the active 64 kbps MP3 rate the two sources generate roughly 1 GB/day, so
4 GB retains about four days (roughly 1.7k files per source), using a small
fraction of the 33 GB free space on the current 59 GB card. Warn at 80% of
the cap and 80% disk use; if a longer labeled corpus is needed, use at most
8 GB on the SD card or point `RADIO_RETAINED_AUDIO_DIR` at external/NVMe
storage. The deployment default remains `0` so retention is opt-in. The
production Pi is configured with `RADIO_AUDIO_RETENTION_GB=4`,
`RADIO_AUDIO_RETENTION_RESERVE_MB=2048`, and persisted
`runtime/radio-settings.json` `{"audioRetentionGb": 4.0}`; `/health`,
`/settings`, live `PATCH /settings`, and archive creation/pruning were
verified after deployment.

## Multiple sources

`config/sources.json` defines all streams. One container runs one shared ASR
model and one queue with per-source priorities. The current deployment runs
both sources:

- Pi production: VOV91 + VOH3 at 60 seconds, live publishing.
- Local lab: optional on-demand VOV91 + VOH3 at 60 seconds, dry-run, no
  publishing. It is not part of the production path.

The VOV91 stream is:

```text
https://play.vovgiaothong.vn/live/gthcm3/playlist.m3u8
```

### Node roles

The Pi is the live production node and the sole broadcaster. The local x86 is
an offline replay/benchmark lab: it can run the 68M Zipformer on demand, keep
an independent projection and audio features, and never publishes. Local
capture coverage is not a production requirement.

Older single-source deployments can still use `setup.sh -multi` or
`-cutover` to give each node one source. The current production layout does
not use that split.

`setup.sh` keeps the full stream list in `config/sources.full.json` and writes
only the selected source into each node's `config/sources.json`. New Pi
installs default to node-level `RADIO_NODE_ID=node-pi` and
`RADIO_ENGINE_ID=radio-pi`; existing source-suffixed IDs such as
`node-pi-vov91` remain valid aliases until re-registered with the admin.

`-multi` prepares the Pi and starts it live **without** stopping local or
migrating the local database. `-cutover` remains the single-node migration path.
Each node keeps its own `runtime/radio.db`; the API is the shared incident view
and performs cross-station duplicate suppression.

The Pi can also run both sources itself at 60-second segments:

```text
RADIO_SOURCE=voh3,vov91
```

Use equal source priority when both run on one node so one stream does not
starve the other.

### Two-source monitor

`radio-two-source.service` polls `/health` every five minutes and appends
queue, publish queue, CPU, temperature, throttling and per-source cadence to
`runtime/two-source-monitor.jsonl`. The monitoring installer creates and
starts it when `RADIO_MONITORING=on`; `Restart=always` keeps it alive across
poll failures and reboots.

The first version of this monitor was a manually started shell loop with
`end=now+86400`. It wrote its last sample after exactly 24 hours, on
2026-12-13 08:51 Asia/Ho_Chi_Minh, because setup never installed it and nothing restarted
it. The service replaces that loop and has no fixed lifetime. A failed poll
now appends an error row instead of silently skipping the sample.

```bash
systemctl status radio-two-source.service
journalctl -u radio-two-source.service -n 50 --no-pager
tail -f runtime/two-source-monitor.jsonl
```

### Local offline lab

The local x86 host can be started on demand for same-audio replay, 68M ASR
benchmarks and geocoding comparisons. It is not a 24/7 verification node:

```text
RADIO_SOURCE=voh3,vov91
RADIO_SEGMENT_SECONDS=60
RADIO_DRY_RUN=true
RADIO_PUBLISH_ENABLED=false
ASR_MODEL=/models/zipformer-vi-70k-int8
ASR_CPU_THREADS=8
RADIO_MUSIC_MODE=shadow
RADIO_EXTRACTOR=gemini
```

The local `shadow` music mode transcribes music segments too, so the Pi’s
skipped segments can be checked against a local transcript. Start the local
lab only for a replay window; it never publishes to the API and keeps its own
projection, outbox and audio features.

The lab can be retired without deleting data:

```bash
cd infra/radio
docker compose down
sudo systemctl disable --now radio-health.timer radio-coverage.timer radio-audit.timer radio-eval.timer radio-two-source.service
systemctl --user disable --now radio-gazetteer.timer
sudo systemctl disable --now roadassist-node-agent.service
docker image prune -a -f
docker builder prune -f
```

`docker compose down` keeps the bind-mounted `runtime/` and `models/`
directories. Start the lab again with `docker compose up -d` and re-enable
only the timers needed for that replay window. The Pi is never stopped by this
procedure.

Match the two nodes by source and nearest segment start when the local lab is
running:

```bash
python tools/verify_audio.py \
  --pi /path/to/pi/music-gate/state.db \
  --local runtime/music-gate/state.db \
  --out runtime/audio-verification.json
```

The report compares siren, horn, skid, crash, traffic-noise, jingle, theme,
background-music and singing scores between the Coral and CPU gates.

Incident extraction can be compared separately:

```bash
python tools/verify_incidents.py \
  --pi /path/to/pi/radio.db \
  --local runtime/radio.db \
  --out runtime/incident-verification.json
```

It matches reports by source and nearest segment start, then reports type,
state and location-label agreement. The local lab is a cross-check, not
ground truth.

The API radio rate limits are global (`RADIO_MAX_PER_HOUR`,
`RADIO_MAX_CONGESTION_PER_HOUR`). The Pi is the only node publishing, so size
them for one broadcaster; a temporary local replay must stay in dry-run mode.

If the local host cannot reach VOH3 because the stream is geo/IP-bound, it will
return 403 even though VOV91 works. That is expected for an offline lab; use a
Vietnamese relay/proxy only when a VOH3 replay is needed.

Sources can be enabled or disabled without restarting the container:

```text
GET   /sources
PATCH /sources/vov91   {"enabled": true}
```

Both require `X-Radio-Control` and `RADIO_CONTROL_SECRET`. Runtime state is
stored in `runtime/source-state.json`. Disabling a source stops its capture,
finishes the running job and purges that source's pending segments.

Each source keeps its own recent-audio buffer under
`runtime/recent/<source>/` and reports segment cadence in `/health` and
`/sources`. A source entry now includes:

```json
"cadence": {
  "segmentStart": "2026-11-29T04:49:21+00:00",
  "segmentEnd": "2026-11-29T04:49:51+00:00",
  "processedAt": "2026-11-29T04:49:43+00:00",
  "durationSeconds": 30.0,
  "gapBeforeSeconds": 30.0,
  "lastGapSeconds": 30.0,
  "gapsLastHour": 0,
  "emptyStreak": 0,
  "gapWarnSeconds": 45,
  "emptyStreakWarn": 3,
  "windowState": "live",
  "offAirState": "live",
  "alert": null
}
```

`alert` is `gap` when the last segment followed more than the effective gap
threshold, and `empty` when the source has `RADIO_EMPTY_STREAK_WARN`
consecutive empty or too-short transcripts. The effective threshold is
`max(RADIO_GAP_WARN_SECONDS, 1.5 × RADIO_SEGMENT_SECONDS)`, so 60-second
segments use 90 seconds instead of the 45-second default.

### Broadcast windows and CPU

`config/sources.json` can carry per-source schedule fields:

```json
{
  "id": "voh3",
  "windows": "05:00-23:00",
  "off_air": "23:00-05:00"
},
{
  "id": "vov91",
  "windows": "06:00-23:00",
  "quiet": "02:00-06:00"
}
```

- `windows` is when the source is captured. Outside it the segmenter is
  stopped and pending segments are purged, so ffmpeg, ASR and LLM work stop.
  `RADIO_ACTIVE_WINDOWS` remains the global fallback.
- `off_air` marks hours when the station is not broadcasting. Empty
  transcripts there are labelled `off-air` and do not raise `empty` alerts.
- `quiet` marks music or no-speech blocks on a 24/7 station. Empty
  transcripts there are labelled `quiet` and do not raise alerts.

`/health` exposes `windowState` (`live` / `off-hours`) and `offAirState`
(`live` / `off-air` / `quiet`) per source. The TUI shows `OFF-HOURS`,
`OFF-AIR`, `QUIET` and `DEGRADED` states.

The current schedule is VOH3 05:00–23:00 and VOV Giao thông 06:00–23:00,
with VOV music between 02:00 and 06:00. On the desktop host this dropped the
container from about 177% CPU to about 2.5% outside the windows.

`runtime/outbox` keeps publish decisions for audit. The retention sweep removes
files older than 7 days and trims to 500 files.

Incidents older than `RADIO_PUBLISH_MAX_AGE_SECONDS` (default 1200) are not sent
as live flags. They stay in `runtime/radio.db` and `runtime/outbox` with a
`stale` or `stale_queue` decision, and stale queue items end as status
`EXPIRED`. Set it to `0` to publish without an age check. The Pi publishes
only records its incident store marked publishable plus valid cleared records;
watch, rejected, generic/ward, directional/access labels, non-location labels,
out-of-scope, override-rejected and low-confidence rows are filtered before the
API/outbox. The backend also rejects generic/ward and directional/access labels,
evidence quotes with explicit outside-region cues, and accepts optional
`locationPrecision`.

### Publish retry queue

When publishing is live, confirmed incidents are sent immediately. A network,
429 or 5xx failure is written to the SQLite `publish_queue` in
`runtime/queue.db` instead of being dropped. Queue rows store the source
`heardAt` in UTC (never reinterpreted from the UTC segment filename as local
time), so a queued item is checked against `RADIO_PUBLISH_MAX_AGE_SECONDS`
using its real wall time. Due items are claimed in batches; incidents from the
same source, segment and transcript are sent in one `/radio/publish` request.
The worker retries due items with exponential backoff, and a 4xx response is
permanent. Stale rows are marked `EXPIRED` (not `DONE`) and recorded in the
`stale_queue` outbox audit. The client hourly cap defaults to pass-through
(`RADIO_MAX_PUBLISH_PER_HOUR=0`); the backend remains the hourly rate
authority. Queue flushing stops while `RADIO_DRY_RUN`,
`RADIO_PUBLISH_ENABLED=false`, or `runtime/pause_publish` is active, so
pending items wait. `GET /health` exposes `publishQueue` counts (`pending`,
`running`, `done`, `failed`, `expired`, `oldestPending`) and `publish`
counters (`apiCalls`, `apiErrors`, `published`, `duplicates`, `skipped`,
`cleared`, `queued`, `queueSent`, `queueFailed`, `staleDropped`, `expired`,
`lastAttemptAt`, `lastSuccessAt`, `lastError`, `lastResult`). The TUI header
shows pending and failed counts. `runtime/outbox` remains the audit trail,
including `queue_api` and `queue_api_error` decisions.

The node agent exposes `RADIO_SOURCES_STATUS` and `RADIO_SOURCE_SET` to the
admin. Heartbeats read `/health/summary` (falling back to control `/sources`)
and include a compact source summary. The agent polls commands every
`POLL_SECONDS=10` by default, logs structured rate-limited errors/backoff and
deduplicates recently completed command results; setup now defaults Pi node
and engine IDs to node-level `node-pi`/`radio-pi`. Existing installations
whose `/etc/roadassist-agent.env` or `.env` still use source-suffixed IDs such
as `node-pi-vov91` remain valid aliases until re-registered with the admin.

The radio API serves cached `/health` responses (5 s TTL, ETag/304),
lightweight `/health/live` and `/health/summary`, cached `/sources` (2 s),
mtime-cached `/audit`, and SQLite-indexed `/incidents` cursor queries instead
of loading the full ledger per request. `radiotop` defaults to 5-second
incremental polling and polls `/audit` only every 60 seconds or when the
projection changes.

## radiotop

`radiotop` is the host-side terminal dashboard. It replaces the
`watch -n 2 'docker compose ps; curl /health'` loop with one htop-style
screen, one column per source, a confirmed-incident table, a live event log,
and controls. It shares its theme, status strip, resource cards, scrollable
dialogs and help layout with `routetop`.

```bash
cd infra/radio
./radiotop
```

It creates `tools/radiotop/.venv` on first run. Options:

```bash
./radiotop --refresh 5
./radiotop --once
./radiotop --tz-offset 7
./radiotop --url http://127.0.0.1:8090 --env-file .env
./radiotop --fan-url http://127.0.0.1:8095
```

### Remote TUI from another computer

The Pi control API stays bound to `127.0.0.1:8090`. Forward it over SSH
instead of exposing it:

```bash
cd infra/radio
tools/radiotop/pi-tui.sh --tz-offset 7
```

The helper opens `127.0.0.1:18090` on this computer to the Pi's
`127.0.0.1:8090` and `127.0.0.1:18092` to the fan API on Pi
`127.0.0.1:8095`, reads `RADIO_CONTROL_SECRET` from the local `.env` (the Pi
`.env` was copied from it), starts `radiotop`, and closes the tunnels when the
TUI exits. It defaults to `archlinux@192.168.50.237` and
`~/.ssh/roadassist_pi`; override with `RADIO_PI_TARGET` and `RADIO_SSH_KEY`.
Use `RADIO_TUI_PORT` / `RADIO_FAN_TUI_PORT` / `RADIO_FAN_URL` if ports or the
fan endpoint differ.

For a one-shot snapshot:

```bash
tools/radiotop/pi-tui.sh --once --tz-offset 7
```

Manual equivalent:

```bash
ssh -N -L 18090:127.0.0.1:8090 \
  -i ~/.ssh/roadassist_pi archlinux@192.168.50.237
```

In a second terminal:

```bash
cd infra/radio
./radiotop --url http://127.0.0.1:18090 --env-file .env --tz-offset 7
```

Use `18090`, not `8090`, so the tunnel does not collide with a local radio
rollback stack. The tunnel is encrypted and the Pi API is not exposed beyond
the Pi's loopback interface. Pressing `p` pauses publishing on the live Pi;
use it deliberately. Pressing `S` opens the audio retention dialog with the
current cap, retained archive bytes/count/oldest/newest, free data disk and
directory; saving a new GB cap (or `0` to disable and clear) applies live
through `PATCH /settings`. Local input errors stay in the dialog; API or disk
rejections appear as control notifications.

The bottom pane defaults to all active states; the header shows confirmed,
watch, supporting, cleared, rejected, out-of-scope, duplicate and stale
counters. Press `c` to filter confirmed/watch/etc. The full decision stream is
under the Events tab. The incident table `Aired` column is the segment start
time, not the processing time. `Gap` shows a warning when the segment followed
more than the effective gap threshold: 45 seconds by default, 90 seconds for
60-second segments. The incident table appends `+N` to a
location when the same event carries additional labels, and the detail view
lists them under `also`. Grouped view shows one representative per event; raw
view shows every label. Rejected incidents show a short reason in the table
`Reason` column and the full manual reject reason under `override` and
`reason` in the detail view. The detail view adds the
segment end, processing time, duration, provider, raw provider confidence and
gap before the segment.

Timestamps show the full system date and time in GMT by default. Use
`--tz-offset HOURS` or `z` / `Z` inside the dashboard. The header shows the
host uptime, today's fallback count and rate, publish outcome counts, queue
state, freshness and an alert when any source has an active gap or
empty-transcript streak. The provider strip shows today's fallback rate and reasons plus provider p95 latency/error counts. The resource row
has separate cards:

- **PI RESOURCES**: CPU, load, RAM, disk, temperature, custom 12V fan line
  (`12v fan 40%  5.8k rpm  curve`), official Pi fan line
  (`pi fan pwm 224 (88%)  8.0k rpm`), throttle and model in grouped rows;
  `radiotop` omits `uptime` because the header shows it, while `routetop`
  includes it.
- **RADIO SERVICE**: radio process RSS/threads, worker queue, publish queue,
  retained-audio usage/cap and music-gate mode/scoring/skips/misses/stale
  state.
- **CORAL TPU**: Coral device status, model, latency/runs/retries/errors only.

The custom 12V fan line comes from the standalone fan API
(`--fan-url`, tunneled to `18092` by `pi-tui.sh`); if unavailable it shows
`12v fan unavailable` without affecting the rest of the TUI. The official Pi
fan line comes read-only from the host health `pwmfan` hwmon reading and shows
`pi fan n/a` when missing. Resource cards stack vertically on narrow
terminals. See [12V PWM Fan Control](../operations/FAN.md).

`radiotop` polls health, incidents and events concurrently on a 5-second
interval, keeps the last good snapshot with a stale/error badge, uses
`If-None-Match` for `/health`, loads audit data every 60 seconds and fetches
hotspot reports in a worker thread. Provider, hotspot, settings, help and
incident modals share a scrollable dialog shell; provider detail adds
p50/p95/last latency, timeout/rate-limit/HTTP/network error counters, error
types, fallback history and Gemini circuit state/retries; pipeline detail adds contents/POI/derived-
intersection/alias counts, resolver latency percentiles and compact retained
audio usage; incident detail shows
`publishable`, match provenance (`matchMethod`/`matchScore`/`matchMargin`/
`collisionCount`), latency and backfill state; and the incidents audit strip
reflects override failures, quarantined records, cross-scope outliers and
missing entity metadata.

The Evaluation tab reads `GET /audit/evaluation` and presents the nightly
read-only report: verdict/age/check counts in the header, KPI cards with
baseline deltas and sparklines, a checks table (`area`, `check`, current,
baseline, delta, threshold, status), Enter detail with history and failing
examples, and `h` to switch to run history. `E` focuses the tab; the header
shows the evaluation verdict and the tab badge turns `WARN` when an available
evaluation is stale, warn or fail. The evaluation job never publishes or
mutates production records.

Keys:

```text
tab / left / right   select source
space                enable or disable source
p                    pause or resume publishing
R                    restart source capture
P                    provider status and today totals
I                    pipeline, gazetteer and resolver status
S                    audio retention settings
H                    hotspot report
E                    focus nightly evaluation report
h                    toggle evaluation checks / history
i                    focus incidents
e / l                focus event log
f                    filter incidents by source
g                    toggle grouped / raw incidents
c                    cycle all / confirmed / watch / support / clear / reject / out / dup / stale
w                    toggle all / warning events
enter                open incident detail
z / Z                increase / decrease display timezone
r                    refresh now
?                    help
q                    quit
```

`radiotop` reads `RADIO_CONTROL_SECRET` from the environment or `.env`.
The event stream is `GET /events`; incidents come from `GET /incidents`;
source control is `PATCH /sources/{id}`; audio retention settings are read
from `GET /health` or `GET /settings` and changed with `PATCH /settings`
(`{"audioRetentionGb": 2}`); publishing is paused or resumed through
`/publish/pause` and `/publish/resume`.

`GET /incidents` defaults to `view=grouped`: duplicate rows and stale watch
rows are hidden, while active low-confidence extractions remain visible as
`WATCH`, `SUPPORT`, `CLEARED`, `OUT`, or `REJECT`. The response carries a
summary:

```json
{
  "summary": {
    "raw": 193,
    "confirmed": 74,
    "candidates": 50,
    "duplicates": 43,
    "watch": 34,
    "watchHigh": 7,
    "stale": 26,
    "supporting": 7,
    "cleared": 3,
    "outOfScope": 3,
    "rejected": 3
  }
}
```

`view=raw` returns the full audit trail. The grouped view is computed from
the same JSONL records, so no evidence is deleted. A row is `CONFIRMED` only
when its confidence is at least `RADIO_MIN_CONFIDENCE`, its type is
publishable, and its coordinates are inside the merged-HCMC polygon.

Below confirmation, rows carry a lifecycle state:

```text
WATCH         standalone, 0.80–0.89, specific HCMC location
SUPPORTING    matches a confirmed incident within 45 minutes
CLEARED       incident explicitly ended
OUT_OF_SCOPE  coordinates outside the merged-HCMC boundary
REJECTED      below 0.80 or a generic location label
DUPLICATE     repeats an earlier incident or watch mention
STALE         watch older than 24 hours
```

`WATCH` rows are clustered by type and label within 45 minutes. The first
row keeps the watch state and a `watchMentionCount`; repeats become
`DUPLICATE`. A watch is marked `watchPriority=high` when it contains strong
wording (`kẹt xe`, `ùn tắc`, `ngập`, `va chạm`, ...) or has at least two
mentions. `radiotop` renders that high-priority `watch` state as `WATCH!` in
bold red; it remains a `watch` candidate and is not auto-confirmed or
published. Stale watch rows stay in `view=raw` but are hidden from the
grouped view.

Candidates are never published automatically. They remain in the local
audit trail, expire from the active watchlist after 24 hours, and are
promoted only by a future corroboration rule or manual review.

Candidate lifecycle states are local-only. The admin `FlagsPanel` shows
backend flags that survived the publish path; it does not show `WATCH`,
`SUPPORTING`, `CLEARED`, `OUT_OF_SCOPE`, or `REJECTED` rows. With
`RADIO_DRY_RUN=true` and publishing disabled, admins see no new radio flags
at all. The admin `EnginesPanel` shows radio source status and controls, not
the candidate list.

The incidents header shows the active source/state/view plus the latest
audit line (`missed`, `unlabeled`, `errors`, `generated`). `GET /audit`
serves `runtime/audit/latest.json` to the dashboard. Source panels show
`C/K/D` counts for confirmed, candidate, and duplicate rows; the main
header turns red when an enabled source is down.

For transcript audits:

```bash
python3 tools/audit_transcripts.py
python3 tools/audit_transcripts.py --source vov91 --false-negatives
python3 tools/audit_transcripts.py --unlabeled --limit 20
python3 tools/audit_transcripts.py --unlabeled --gemini --sample 300
```

Audit records now include `gemini.called` and `gate.mode`; enforced skips are
not counted as Gemini negatives. The `--gemini` pass writes labels to
`runtime/audit/audit-YYYY-MM-DD.jsonl` without modifying the original
transcripts.

Every audit run also writes `runtime/audit/latest.json` with the record
counts, gate actions and reasons, plus per-source cadence:

```json
{
  "records": 3274,
  "calls": 493,
  "true": 23,
  "labeledSkips": 53,
  "missed": 0,
  "unlabeledSkips": 2777,
  "incidents": {
    "raw": 193,
    "confirmed": 74,
    "candidates": 50,
    "duplicates": 43,
    "watch": 34,
    "watchHigh": 7,
    "stale": 26,
    "supporting": 7,
    "cleared": 3,
    "outOfScope": 3,
    "rejected": 3
  },
  "gaps": {
    "vov91": {
      "segments": 2051,
      "gaps": 15,
      "over60": 5,
      "maxGapSeconds": 24270
    }
  }
}
```

The gap count compares consecutive `segmentStart` values, so processing delay
does not look like missing audio. The default threshold is 45 seconds, scaled
to at least 1.5× the segment length (90 seconds for 60-second segments), and
can be changed with `--gap-threshold`.

## Transcripts and gate

Every captured segment is written to
`runtime/transcripts/<source>/YYYY-MM-DD.jsonl`, including empty transcripts.
One record is normally produced per captured segment, but the cadence is not
a guaranteed heartbeat:

- ffmpeg segment boundaries are usually 59–61 seconds for 60-second segments;
- a stream reconnect can skip or truncate a segment;
- a stopped container or disabled source produces no segments;
- a source returning 403 or 404 produces no segments;
- ASR and the queue can delay processing.

Each transcript record now carries:

```json
"segmentStart": "2026-11-29T04:49:21+00:00",
"segmentEnd": "2026-11-29T04:49:51+00:00",
"processedAt": "2026-11-29T04:49:43+00:00",
"durationSeconds": 30.0,
"gapBeforeSeconds": 30.0
```

`segmentStart` comes from the segment filename, `segmentEnd` from the file
mtime, and `processedAt` is set after ASR. A missing segment shows up as a
`gapBeforeSeconds` value above the effective gap threshold; the worker also
emits a `gap` event and an `empty_streak` event after three empty or too-short
segments.

Audio is deleted after processing unless retained by
`RADIO_AUDIO_RETENTION_GB` or the legacy `RADIO_KEEP_AUDIO=true`. The worker
also keeps a rolling buffer under `runtime/recent/<source>/`:

```text
RADIO_RECENT_AUDIO_MINUTES=30
RADIO_RECENT_AUDIO_MAX_BYTES=268435456
```

The buffer is pruned by age and size. It is not a replacement for retained
audio; it is a short replay window for empty, suspicious or gapped segments.
Bounded test audio is retained under `runtime/retained-audio/<source>/` when
`audioRetentionGb` is non-zero.

`RADIO_GATE_MODE` controls the pre-Gemini gate:

- `log_only` calls Gemini for every non-empty transcript but records what the
  gate would have done.
- `enforce` skips non-traffic transcripts and uses `RADIO_GATE_SHADOW_RATE`
  to sample skipped segments for evaluation.
- `off` bypasses the gate.

Gate keywords live in `config/gate.json`, `config/gate-voh3.json` and
`config/gate-vov91.json`; changes reload on the next segment. A traffic hit
enters hot mode for `RADIO_GATE_HOT_MINUTES`.

Congestion phrases allow up to two filler words between their tokens and
cover ASR variants such as `chầm chậm`, `di chuyển chậm`, `lưu thông chậm`,
`phương tiện đông`, `nối đuôi` and `xếp hàng`. The whole-transcript negative
veto now applies only when there is no candidate plus traffic condition or
strong hazard, so a real traffic report later in a bulletin is no longer
dropped because another section contains an ad/health keyword. Hazard, strong
and negative keywords still require exact word spacing; this keeps `va xe
đông chậm` from being mistaken for `va cham`. `gate.json`, `gate-voh3.json`
and `gate-vov91.json` are kept identical as one reviewed source; shadow
sampling logs skipped decisions for recall review, and `tests/test_gate.py`
covers the previously missed broadcasts and ASR variants.

### Reprocessing recent audio

`tools/reprocess.py` replays the recent-audio buffer through ASR and the
configured extractor without publishing and without adding incidents. It
writes a separate audit record per segment:

```bash
docker compose exec -T radio python -m tools.reprocess \
  --source vov91 --from 11:44 --to 11:50
```

`--from` and `--to` accept `HH:MM`, `HH:MM:SS` or a full ISO timestamp.
Times without an offset use `--timezone`, which defaults to
`RADIO_TIMEZONE`. Without bounds it reprocesses the last `--minutes 30`.
The output defaults to `runtime/audit/reprocess-YYYY-MM-DD.jsonl`.

Add `--failed` to replay `runtime/failed` and
`runtime/sources/<source>/failed` instead of the recent buffer:

```bash
docker compose exec -T radio python -m tools.reprocess \
  --source voh3 --failed --limit 0
```

### Re-geocoding legacy incidents

The legacy JSON/TypeScript re-geocoder is retired with the old pipeline. The
active SpatiaLite resolver does not fall back to MapTiler or JSON artifacts;
new records are resolved through the Python resolver. To inspect or replay
historical records without mutating them, use `tools/replay_resolver.py`.
To reprocess recent or failed segments through the active resolver, use
`tools/reprocess.py`. Records with a manual decision in
`runtime/location-overrides.json` are skipped; maintain those decisions with
`tools/location_overrides.py` instead of editing the ledger.

## Within-source duplicates

Each source keeps a short transcript history. A repeated or near-repeated
segment is not sent to Gemini. Clears, new locations and new hazard language
bypass the fingerprint.

```text
RADIO_TRANSCRIPT_DEDUPE_SECONDS=180
RADIO_TRANSCRIPT_DEDUPE_SIMILARITY=0.9
RADIO_REMINDER_SECONDS=1800
RADIO_TRANSCRIPT_DEDUPE_HISTORY=20
```

A reminder that is still the same incident is sent with `repeat: true`.
The backend only touches an existing active flag, extends TTL and
`mentionCount`, and never creates a new flag or sends a second push.

Incident-level dedupe also merges the same event when the model returns
different labels. Records sharing the same `segmentId` are clustered, and
cross-type hazard quotes can cluster nearby. Every merge now validates the
candidate against the root and all existing cluster members and enforces a
cluster diameter cap, `RADIO_CLUSTER_DIAMETER_METERS` (default 1500 m), so
transitive corridor chaining cannot merge distant reports. Same-type labels
and far-apart points stay separate. When a later report in a cluster is
publishable and the earlier root is not, the publishable report becomes the
event representative and the earlier root becomes a duplicate. Event
aggregates in the projection use a canonical medoid coordinate rather than an
arbitrary root coordinate, and same-batch event grouping applies the same
diameter cap.

The incident store persists the backend `kind`. A `ward` label is treated as
generic, so a ward such as `An Khánh` cannot confirm as a road incident.
Historical labels are backfilled from the gazetteer on load, so an untyped
ward such as `Bến Thành` is also rejected. A `xa lộ` highway label is exempt
from the ward `xa` rule, and generic labels such as `vòng xoay` or
`đường dân sinh` are rejected.

### Incident projection and location overrides

`incidents.jsonl` is the append-only report ledger. The API, TUI and CLI read
the materialized projection in `runtime/radio.db`, which is created from the
ledger on startup and then updated incrementally in a WAL SQLite transaction
after each recorded batch (only changed reports, events and `event_seq` rows
are written; events are indexed by `seq` for cursor queries). `radio.db` is
disposable: `tools/rebuild_projection.py` rewrites it atomically from the
ledger and overrides whenever needed, and an older schema is migrated by an
automatic rebuild at startup.

```bash
python tools/rebuild_projection.py
python tools/hotspots.py --days 7
python tools/hotspots.py --days 7 --raw
```

`tools/hotspots.py` rebuilds the projection when the ledger is newer than the
database, so it stays accurate even when the worker is not running. `--raw`
reads `incidents.jsonl` directly and is intended only for debugging.

Hotspots count confirmed incidents only. Watch, duplicate, stale, rejected,
and out-of-scope rows are excluded. Confirmed rows from one extraction are
grouped into events when they share a batch and are within 300 m with the same
type, so a multi-location report counts once for the event while every label
remains visible. The report includes `reports` separately from event
`incidents`, and each road carries `also` for the additional labels in its
event. The report also tracks how many confirmed incidents came from the
Cloudflare fallback, so a fallback-heavy day is visible without mixing it into
the confirmed totals.

Manual location decisions are never written into `incidents.jsonl`. They live
in `runtime/location-overrides.json` and are applied during materialization:

```bash
python tools/location_overrides.py list
python tools/location_overrides.py set 79 --lat 10.75517 --lng 106.71669 \
  --reason "quote: Cầu Tân Thuận 2 to Xóm Chiếu"
python tools/location_overrides.py set 199 --reject --reason "wrong label"
python tools/location_overrides.py set 126 --keep --precision component \
  --reason "point lies on the named road"
python tools/location_overrides.py set 243 --lat 10.8618474 \
  --lng 106.6498275 --label "Cầu vượt Tân Thới Hiệp" --kind bridge \
  --reason "quote names the flyover"
python tools/rebuild_projection.py
```

`relocate` changes the point and marks it `regeocoded`. `reject` removes the
record from confirmed and hotspot counts with `manual location review`.
`keep` records the decision without changing the point; with `--precision` it
also fills precision for records created before precision metadata existed.
`--label` and `--kind` are applied by `relocate`. The re-geocode report skips
every record that has an override.

### Coverage, health and audit

`tools/healthcheck.py` probes `GET /health` and appends to
`runtime/health/health.jsonl`, writes the latest probe to
`runtime/health/latest.json`, and records each host boot in
`runtime/health/boots.jsonl`. It fails on stale/unhealthy music gate, missing
Coral device, worker fail-open errors, publish queue age/new drops, worker
backlog/processing lag, fallback rate above threshold, resource/SD-write/RSS
limits, capture exits/stalls, and live sources with no new segment for
`RADIO_CAPTURE_GAP_ALERT_SECONDS` (default 180), with thresholds configurable
by env. Music worker errors are tracked cumulatively, in a rolling hour, and
as consecutive failures; the health check fails only while consecutive errors
are non-zero, so a transient error clears on the next successful score. The
probe also creates the daily runtime backup when `radio-backup.timer` has not
run recently. A state change can be POSTed to `RADIO_ALERT_WEBHOOK`; without
a webhook the probe is local-only.

`tools/coverage.py` reports scheduled-window coverage per source, segment
counts, peak hours and gaps. It reads segment jobs from `runtime/queue.db`
(`DONE`, `SKIPPED` and `FAILED` paths deduplicated by segment start), so
music-only segments skipped by the gate count as captured audio; transcript
JSONL files are read only when `queue.db` is unavailable. It reads host boot
intervals from `journalctl --list-boots` and labels each gap `host_down` or
`capture_gap`, so an overnight power loss is not confused with a stream
failure. The daily report is written to `runtime/audit/coverage-daily.json`.
After the 2026-12-23 deploy, a two-day production run reported 99% coverage
for both VOH3 and VOV91 from queue jobs instead of the transcript-only
undercount.

`tools/audit_daily.py` writes `runtime/audit/latest.json`, which `GET /audit`
serves. It reports multi-location events, same-response collapses, fallback
incidents, confirmed/watch rows without precision, coverage gaps and a `geo`
section covering scope conflicts, confirmed points outside the merged-HCMC
polygon, confirmed geocode rows, confirmed generic labels, missing precision
metadata, confirmed/watch quotes with explicit outside-region cues despite
same-name HCMC locations, directional/generic non-location labels, and
same-label coordinate spread.

`tools/nightly_eval.py` is the read-only nightly evaluation, invoked through
`tools/nightly_eval.sh` (inside the radio container when running, otherwise
host Python). It snapshots
`incidents.jsonl`, overrides, transcripts, SQLite DBs and the gazetteer into
a temporary directory under `runtime/audit/`, runs `eval_accuracy.py`
(`overrides`, `archive`, `fuzzy`), checks new queue failures, fallback rate,
resolver p95, coverage and DB integrity, compares against
`runtime/audit/eval-history.jsonl`, and writes
`runtime/audit/eval-daily.json`. It never calls publish APIs, Gemini/Cloudflare
or reprocess/backfill tools and only writes evaluation reports/history.
The `queue.failures` check gates on failures since the previous evaluation:
queue rows that transition to `FAILED` store `finished_at`, while the rolling
two-day failed count is context only. `0` new failures passes, `1–4` warns and
`>=5` fails; a first run with no baseline skips the verdict and records a
baseline. Context details break failures into `asr_shape`, `audio_decode`,
`rate_limit`, `validation_4xx`, `provider_timeout`, `provider_5xx` and `other`.
`radio-eval.timer` runs it daily at `02:30 Asia/Ho_Chi_Minh` during radio
downtime. `GET /audit/evaluation` returns the latest report plus history and
`GET /health` exposes the compact `evaluation` summary. `E` in `radiotop`
focuses the Evaluation tab; `h` toggles checks/history; Enter opens detail.

The `deploy/` directory contains systemd units for a five-minute health probe,
daily coverage/audit reports, the nightly evaluation and backups:

`setup.sh` installs them automatically after the stack is healthy and the
node agent is installed. Disable with `RADIO_MONITORING=off`.

```bash
sudo tools/install_monitoring.sh --root "$PWD" --user "$USER"
systemctl list-timers 'radio-*'
```

The installer templates the root, service user and port. See
[MONITORING.md](./MONITORING.md) for installation, checks, logs and removal,
and [WEBHOOKS.md](./WEBHOOKS.md) for alert payloads, delivery and receiver
examples.

## User-reported flags

Radio incidents match all active flags near the reported point, not only
flags previously created by radio. If a rider already reported the hazard,
radio evidence is merged into that flag:

- `SUGGESTED` hazards become `CONFIRMED` when radio corroborates them.
- `SUGGESTED` congestion stays suggested unless radio severity is `HIGH`.
- `CONFIRMED` and `LOCKED` flags keep their status.
- Expired or rejected flags are not reused; a new radio flag is created.
- Radio clears request admin review for user-created flags instead of
  expiring them immediately.

The original reporter, votes, photos, note, and creation time are preserved.
Radio adds `sourceDetail.mentions`, station names, `radioMentionCount`, and
`radioLastSeenAt`. The admin flag detail shows a `RADIO` badge when a user
flag has radio corroboration.

Clearing never hard-deletes a flag. Radio-created flags move to `EXPIRED`
and receive a `REMOVED` push. User-created flags are marked
`clearRequestedAt`/`clearRequestedBy`; public APIs hide them after the
five-minute TTL, and the expiry sweep marks them `EXPIRED` and sends the
`REMOVED` push. The admin detail shows a `CLEAR` badge while a request is
pending.

Expired or rejected flags older than `FLAG_ARCHIVE_DAYS` (default 90) are
moved to `flags_archive` and deleted from the live `flags` collection by the
30-minute data sweep. Reporter retraction still hard-deletes immediately.

## Model selection

| Model | Params | RAM | CPU | Disk | Notes |
|---|---:|---:|---:|---:|---|
| PhoWhisper-tiny | 39M | 2–4 GB | 1–2 vCPU | <0.5 GB | Experiments only |
| PhoWhisper-base | 74M | 2–4 GB | 2 vCPU | <0.5 GB | Quick tests |
| PhoWhisper-small | 244M | 4–8 GB | 2 vCPU | ~0.5–1 GB | Fallback baseline |
| PhoWhisper-medium | 769M | 8–16 GB | 4 vCPU | ~1–2 GB | Offline cross-check |
| PhoWhisper-large | 1.55B | 16–32 GB | 8 vCPU or GPU | ~2–4 GB | Not needed for one station |
| **Zipformer-30M int8** | **30M** | **~1 GB** | **4 vCPU** | **~35 MB** | **Pi small tier; NC-ND** |
| **Zipformer-68M 70k int8** | **68M** | **~1 GB** | **4–8 vCPU** | **~74 MB** | **Local/backlog medium tier; Apache-2.0** |

The Pi uses the sherpa-onnx Zipformer-30M int8 model. It measured 9.64×
realtime on the Pi 5 with four threads, compared with about 0.5× for
PhoWhisper-small, and matched PhoWhisper-small location recall on the benchmark
set. The selected local/backlog tier is the Apache-2.0 68M model, which runs at
about 65× locally and is a near-tie with the 30M model. See
[ASR_BENCHMARKS.md](./ASR_BENCHMARKS.md) for the full comparison.

Pi:

```text
ASR_BACKEND=sherpa
ASR_MODEL=/models/zipformer-vi-30m-int8
ASR_CPU_THREADS=4
```

Local/backlog:

```text
ASR_BACKEND=sherpa
ASR_MODEL=/models/zipformer-vi-70k-int8
ASR_CPU_THREADS=8
```

The optional sherpa file overrides are `ASR_SHERPA_ENCODER`,
`ASR_SHERPA_DECODER`, `ASR_SHERPA_JOINER`, `ASR_SHERPA_TOKENS` and
`ASR_SHERPA_DECODING`. Sherpa now decodes closed segments in
silence-aligned chunks capped by `ASR_SHERPA_MAX_CHUNK_SECONDS` (default 20;
`0` disables chunking and decodes the whole segment), with
`ASR_SHERPA_MIN_CHUNK_SECONDS` (default 6) and
`ASR_SHERPA_CHUNK_PAD_SECONDS` (default 0). A trailing chunk shorter than
0.5 seconds is merged into the previous chunk, and clips shorter than 0.5
seconds are not sent to the decoder, preventing tiny-tail ONNX
`Invalid input shape` failures; the deployed Pi image includes this guard.
Chunked decoding keeps the ONNX Runtime CPU arena bounded while preserving
segment text chunks and timestamps.

The `transformers` backend loads PhoWhisper directly and works on ARM64
with PyTorch CPU wheels. For local capture or offline work, use
`faster-whisper` with a CTranslate2 int8 model:

```bash
bash scripts/convert_model.sh small
bash scripts/convert_model.sh medium
```

Then set:

```text
ASR_BACKEND=faster-whisper
ASR_MODEL=/models/phowhisper-small-ct2
ASR_COMPUTE_TYPE=int8
ASR_BEAM_SIZE=5
ASR_CPU_THREADS=8
ASR_VAD_FILTER=true
ASR_CONDITION_ON_PREVIOUS_TEXT=false
```

faster-whisper decodes silence-aligned windows of at most 24 seconds instead
of the whole segment. This keeps every decode inside the model's 30-second
window and avoids dropped tails at long-form boundaries.

Measured on the 24-thread x86 host and the Pi 5:

| Runtime | Model | Device | RTF |
|---|---|---|---:|
| Transformers | PhoWhisper-medium | x86 | much slower than realtime |
| faster-whisper int8 | PhoWhisper-medium | x86 | 3.56× |
| faster-whisper int8 | PhoWhisper-small | x86 | 5.68× |
| faster-whisper int8 | PhoWhisper-small | Pi 5 | ~0.5× |
| faster-whisper int8 | PhoWhisper-base | x86 | 30.03× |
| sherpa-onnx int8 | Zipformer-30M | x86 | 70.86× |
| sherpa-onnx int8 | Zipformer-30M | Pi 5 | 9.64× |
| sherpa-onnx int8 | Zipformer-68M 70k | x86 | 65.01× |
| sherpa-onnx fp32 | Zipformer-68M 70k | x86 | 57.27× |

Use the 30M Zipformer for live Pi capture and the 68M int8 Zipformer for
local/backlog work. PhoWhisper-medium is only useful as an offline cross-check;
on the real-radio benchmark it tied PhoWhisper-small and did not approach
Zipformer accuracy. The image pins `av<19` because faster-whisper 1.2.1 does not
support PyAV 19.

The first model download goes into `models/huggingface`; converted models
go under `models/phowhisper-*-ct2`. The Zipformer files live in
`models/zipformer-vi-30m-int8`. Mount the directory so rebuilds and restarts
do not download or convert again.

## Disk sizing

| Item | Approx |
|---|---:|
| OS and runtime | 10–15 GB |
| Docker images and build cache | 5–15 GB |
| Zipformer-vi-30M int8 | ~35 MB |
| Zipformer-68M 70k int8 | ~74 MB |
| PhoWhisper-medium int8 | 1–2 GB |
| Audio buffer, 7 days | ~5 GB |
| Logs, temp, transcode | 3–8 GB |
| Free headroom | 15–20 GB |

Forty to sixty GB is enough for the starter. Use 50–80 GB for comfortable
updates and a second model. Push audio to GCS and rotate logs if disk is
tight.

## Raspberry Pi 5

This deployment uses the Pi 5 for both radio and Valhalla routing. Tiles are
still built on Cloud Run and pulled weekly.

| Pi 5 | Radio pipeline | Verdict |
|---|---|---|
| 4 GB | Zipformer-vi-30M | Too tight with Valhalla |
| 8 GB | Zipformer-vi-30M + Valhalla | Current production, about 4.6 GB available |
| 16 GB | Zipformer-vi-30M + Valhalla | Headroom |

### Memory budget

| Component | Approx RAM |
|---|---:|
| Raspberry Pi OS + Docker | 1–2 GB |
| Zipformer-vi-30M int8 | ~0.5–1 GB |
| Python worker + ffmpeg | 1 GB |
| Valhalla + Pi gateway Caddy | ~1–1.5 GB |
| Headroom | ~1.5–2 GB |

### Coral USB KWS sidecar

The Coral USB Accelerator is wired as a priority-triage path, not as a second
ASR engine. The current model is **not accurate enough for production**; the
sidecar is disabled by default and must run in shadow mode
(`RADIO_KWS_PRIORITY=0`) until a held-out real-radio test passes. It never
filters or deletes audio.

Hardware and runtime:

- The Coral enumerates as `18d1:9302 Google Inc.` on USB 3.0 at 5000M.
- The compiled keyword models map all operators to the Edge TPU. The runtime
  image uses `libedgetpu1-std` 16.0 and `tflite_runtime` 2.17.1 on Python 3.12
  arm64.
- Measured Coral latency is about 19–21 ms per 2-second window, 22–25 ms p95.
  A 30-second segment is about 1.1 seconds of Coral time; a 60-second segment is
  about 2.3 seconds at a 0.5-second hop.

Measured accuracy on the 2026-12-11 held-out set:

- 69 real radio segments, 3 with keyword ground truth: `un_tac` + `tai_nan`,
  `cao_toc`, and `chay`.
- The 9-class DS-CNN trained on TTS, VIVOS and real radio still collapsed to
  `negative`; every keyword score was at or below 0.125.
- The best binary model at 0.85 threshold detected 2 of 3 keyword segments, with
  8.7% precision and 31.8% false-positive rate. At 0.5 it detected 3 of 3 but
  flagged 57 of 66 negative segments.
- A radio-only binary model had no separation: max keyword 0.254 versus max
  negative 0.281. A 1-second radio-only model also had identical positive and
  negative means.
- In live shadow mode, 12 of 22 scored segments would have been promoted at
  0.85, and Pi load rose from ~5.2 to ~7.1. The sidecar was stopped to protect
  ASR throughput.
- The earlier “`un_tac` hit” was a 0.2266 low-confidence argmax, not a
  detection. The 0.9765 mean top score was dominated by negative windows.

The sidecar mounts the radio runtime read-write because it can update
`jobs.priority` in `runtime/queue.db`. It starts only with the `coral` Compose
profile. `RADIO_KWS_ENABLED=off` is the default; `setup.sh -ll` only prepares it
when the model exists and the flag is explicitly `on`.

Build and inspect:

```bash
cd infra/radio
RADIO_KWS_ENABLED=on RADIO_KWS_PRIORITY=0 bash setup.sh -ll
ssh -i ~/.ssh/roadassist_pi archlinux@192.168.50.237 \
  'curl -fsS http://127.0.0.1:8092/health | python3 -m json.tool'
```

From this computer, forward the sidecar port:

```bash
ssh -N -L 18095:127.0.0.1:8092 \
  -i ~/.ssh/roadassist_pi archlinux@192.168.50.237
curl -fsS http://127.0.0.1:18095/health | python3 -m json.tool
```

Keep `RADIO_KWS_PRIORITY=0` for shadow data collection. Do not set it to 100
until a new held-out test shows high recall with acceptable precision. Filter
mode stays disabled regardless.

The Pi is the live ASR host. With the Zipformer-30M int8 backend it measured
9.64× realtime on four threads for one VOV91 60-second source. The local x86
host measured 70.86× on the same model and 65.01× on the Apache-2.0 68M model,
which is the local/backlog tier. The previous PhoWhisper-small Pi baseline
measured about 0.5× and could not keep up with one live source.

A compact QuartzNet-style character CTC was also built and compiled for the
Edge TPU (2.61 MiB, all operators mapped). On the held-out radio set it scored
50.6% CER, 87.0% WER, and 6.5% exact keyword recall. It is not deployed; the
audio and transcripts are not sufficient for a 2.4M-parameter CTC model.

### Coral monitor and TUI resources

The Pi runs a lightweight `coral-monitor` service that exercises the Edge TPU
and reports latency, model shape, USB bus/speed and online status. It does not
touch the ASR queue and uses negligible CPU.

```bash
docker compose --profile coral-monitor up -d coral-monitor
curl -fsS http://127.0.0.1:8092/health | python3 -m json.tool
```

`RADIO_CORAL_HEALTH_URL` is only for the separate `coral-monitor`/`coral-kws`
profiles. The music gate health is read through `RADIO_MUSIC_HEALTH_URL`
(`http://music-gate:8093/health`); the radio `/health` endpoint fetches a
shared URL once and exposes the same payload under `music`. For backward
compatibility with older `radiotop`/consumers, the legacy `coral` field is
also populated from `music` when the gate uses the Coral backend (or reports
a present Coral device), while a separately configured coral URL still takes
precedence. `setup.sh -multi` enables the monitor when
`models/kws/model_edgetpu.tflite` exists and starts it with the radio.

The TUI resource area sits directly above the Incidents/Events table:

- **PI RESOURCES** — host hardware only, including grouped custom 12V and
  official Pi fan rows plus throttle, uptime and model; no radio fields.
- **RADIO SERVICE** — radio process RSS/threads, worker/publish queues and
  music-gate state.
- **CORAL TPU** — Coral hardware status, USB speed, model, latency and runs
  only; hidden when no coral payload exists.

The custom 12V fan curve and `fantop` UI are documented in
[12V PWM Fan Control](../operations/FAN.md).

### Coral boot/hotplug recovery

`music-gate` loads the Edge TPU delegate at startup. The Coral briefly
re-enumerates after power-on (`1a6e:089a` -> `18d1:9302`), so a container that
starts too early can miss `/dev/bus/usb/...` and report:

```text
Failed to load delegate from libedgetpu.so.1
```

The Compose service bind-mounts `/dev/bus/usb` and retries the delegate every
`RADIO_MUSIC_RETRY_SECONDS` (default 5). `/health` exposes `attempts`,
`lastAttemptAt`, `device`, `healthy`, `scoring`, `lastScoredAt`,
`lastProgressAt`, `staleSeconds`, `stale`, `pendingAgeSeconds`,
`scoredLastHour` and `lastError`. The Docker healthcheck fails unless the gate
is `online`, `healthy` and the device is present. A scoring progress watchdog
exits the process for container restart if no progress occurs for
`RADIO_MUSIC_WATCHDOG_SECONDS` (default 120); ffmpeg decode is bounded by
`RADIO_MUSIC_FFMPEG_TIMEOUT_SECONDS` (default 60), and HTTP client disconnects
(`BrokenPipeError`) are suppressed quietly.

If the TUI still shows `CORAL TPU status error`:

1. Confirm the host sees the finished device:
   ```bash
   lsusb | grep 18d1
   ```
2. Wait until it shows `18d1:9302`, not `1a6e:089a`.
3. Recreate only the gate:
   ```bash
   cd /home/archlinux/roadassist-radio
   docker compose --profile music-gate up -d --force-recreate music-gate
   ```
4. Verify:
   ```bash
   curl -fsS http://127.0.0.1:8093/health | python3 -m json.tool
   ```
   Expect `status: online`, `device.present: true`, and `speed: "5000"`.

`runs` is the lifetime scored count from `state.db`, not a live inference
counter. During off-hours (`VOH3` is off-air 23:00-05:00; `VOV91` is outside
06:00-23:00) the gate is idle. No YAMNet windows are inferred because capture
is stopped. The `coral-kws` and `coral-monitor` profiles are off unless
explicitly enabled; exited containers from those profiles are not the active
Coral path.

If the Coral will be disconnected for a long period, either run the CPU gate
(`docker compose --profile music-gate-cpu up -d music-gate-cpu` and point
`RADIO_MUSIC_HEALTH_URL` at `music-gate-cpu:8093/health`) or disable the gate
by setting `RADIO_MUSIC_GATE=off` and clearing `RADIO_MUSIC_HEALTH_URL` and
`RADIO_CORAL_HEALTH_URL` before recreating radio. That hides the Coral box
instead of showing a persistent error while the hardware is intentionally
absent.

### YAMNet music gate

The music gate is a separate sidecar so the Edge TPU consumer and the ASR
worker stay isolated.

- Pi: `music-gate` profile, Coral YAMNet.
- Local/cloud: `music-gate-cpu` profile, CPU YAMNet.
- Modes: `shadow` records scores without changing the queue; `skip` marks
  pure-music pending jobs as `SKIPPED` so they never reach ASR or the extractor.
- Conservative rule: music fraction ≥ 0.95 and max Speech < 0.20.
- Scores are stored in `runtime/music-gate/state.db`.
- Shadow features are stored in the `features` table: `source_id`, maximum
  siren/horn/skid/crash/traffic-noise/jingle/theme/background-music/singing
  scores, and the top YAMNet classes per segment. These do not change the
  queue, priority or publish path.
- The worker calls `POST /score` on the gate after claiming a job and before
  ASR (`{"path": "/data/...", "source_id": ...}`; paths are constrained to
  `/data`). The endpoint returns a cached row from `state.db` or runs ffmpeg
  and the locked model, stores the score/features, updates skipped metadata,
  and returns `musicOnly` plus `mode`. In `skip` mode the worker marks the
  queue row `SKIPPED`, removes the segment and emits a `music_skip` event
  without transcribing or calling the extractor. If the gate is unavailable
  or times out (`RADIO_MUSIC_TIMEOUT_SECONDS`, default 8), the worker
  fails open to ASR and increments `workerMusic.errors` so monitoring sees
  it. The old PENDING-poll race is retired; legacy `skipped` rows are
  reconciled at startup.
- `/health` reports `skipped`, `missed`, `errors`, `attempts`, `lastScoredAt`,
  `staleSeconds`, `stale`, `pendingAgeSeconds`, `scoredLastHour` and
  `lastError`. Freshness is flagged `stale` when scoring has not advanced
  beyond `RADIO_MUSIC_STALE_SECONDS`, and monitoring fails on stale/pending
  age, missing device, non-online status or worker fail-open errors.

The audit runner `coral_kws/music_audit.py` captures a stream, cuts 60-second
segments, scores them with the same YAMNet model, retains the audio and writes
`scores.jsonl`. The Coral can only be opened by one process, so stop the
production gate before a Coral audit and restart it afterwards:

```bash
docker stop roadassist-radio-music-gate-1
docker run --rm --privileged \
  -v "$PWD/runtime:/data" \
  -v "$PWD/models:/models:ro" \
  -v "$PWD/coral_kws/music_audit.py:/app/music_audit.py:ro" \
  roadassist-coral-kws:local python /app/music_audit.py \
  --url https://ice1.somafm.com/dronezone-128-mp3 \
  --label music-positive --minutes 10
docker start roadassist-radio-music-gate-1
```

Use the CPU image with `RADIO_MUSIC_BACKEND=cpu` and
`RADIO_MUSIC_MODEL=/models/kws/yamnet.tflite` for a model-only audit without
the Coral.

The live Pi filter was audited on 2026-12-13 over 3,378 scored segments:

- 679 segments were music-only; 653 were actually skipped (96.17%).
- 26 music-only segments reached ASR because the old 3-second claim grace let
  the worker win the race. The 8-second grace and 1-second poll close that gap.
- Across skipped segments, 71,636 YAMNet windows were Music and 61 were
  Speech (0.085%); no skipped segment crossed the 0.20 Speech keep threshold.
- No skipped segment had traffic-noise evidence. Sparse siren/horn/crash
  scores were sound effects inside music.

Initial 2026-12-12 checks also found no speech skipped: an instrumental stream
lost 8 of 11 segments, a VOV91 control lost only 3 pure-music segments, and
all speech or mixed segments were kept. See
[YAMNET_AUDIT.md](YAMNET_AUDIT.md) for the full report and reproduction.

The gate is conservative: it misses some music rather than risk skipping
speech. Lower `RADIO_MUSIC_THRESHOLD` only if the extra ASR load matters more
than that safety margin.

```bash
# Pi Coral filter
docker compose --profile music-gate up -d music-gate

# local CPU lab filter
docker compose --profile music-gate-cpu up -d music-gate-cpu

curl -fsS http://127.0.0.1:8093/health | python3 -m json.tool
```

The radio service card shows `music <mode> scored <n> music <n> skip <n>`
and missed/stale state.
The audit report is read-only:

```bash
python3 tools/yamnet_filter_audit.py \
  --state runtime/music-gate/state.db \
  --queue runtime/queue.db \
  --transcripts runtime/transcripts \
  --output runtime/audit/yamnet-filter.json
```
`RADIO_MUSIC_HEALTH_URL` connects the radio `/health` payload to the gate.

### Fan curve

`setup.sh -ll` applies a steep firmware fan curve for the official Pi 5 JST
fan header and reboots. The separate custom 12V NMB fan on GPIO18/GPIO23 uses
the standalone `infra/fan` Compose project (`~/roadassist-fan` on the Pi) and
its `config/fan-control.json`; see
[12V PWM Fan Control](../operations/FAN.md). The firmware curve does not
control the external 12V fan.

The official-header firmware curve is:

- 50% minimum, never off
- 75% at 35 °C
- 88% at 38 °C
- 100% at 40 °C
- 3 °C hysteresis prevents rapid toggling

The Pi runs in the mid-40s to mid-50s °C depending on ASR load, so the fan
reaches 100% and is noticeably louder. It steps down only after the SoC cools
below the hysteresis bands. Watch `vcgencmd measure_temp` and keep
`vcgencmd get_throttled` at `0x0`.

Use `setup.sh -fan` to apply and reboot, or `setup.sh -fan-off` to restore the
default curve. The config is written under `[pi5]` in
`/boot/firmware/config.txt`; cleanup restores the default.

### Storage and cooling

- This deployment starts on the 64 GB SD card. Compose applies JSON-file log
  rotation (`max-size=10m`, `max-file=3`) plus memory/CPU limits to the radio,
  music-gate and valhalla services plus the separate Pi gateway Caddy
  container. Keep retention caps and run the
  daily backup (`tools/backup_radio.py`, `radio-backup.timer`, and the
  healthcheck auto-backup fallback): SQLite online snapshots plus overrides,
  source state, `radio-settings.json`, gate config, redacted source metadata
  and gazetteer state in `runtime/backups/` (retained audio is not backed up),
  with optional sanitized copies to
  `RADIO_BACKUP_EXTERNAL_DIR`. Secrets (`.env`, `config/radio.json`, stream
  URLs) are never placed in external unencrypted copies; keep them separately.
- Move Docker's data-root and the app root to an NVMe or USB SSD when one is
  available. The app root is `/home/archlinux/roadassist-radio`; do not hardcode
  SD-only paths. Raspberry Pi firmware prepends `cgroup_disable=memory`
  ahead of `/boot/firmware/cmdline.txt`; append `cgroup_enable=memory` as the
  last token on that single line (back up the file first) and reboot so the
  cgroup v2 memory controller enforces Compose `mem_limit` values. Verify with
  `cat /sys/fs/cgroup/cgroup.controllers` showing `memory` and
  `docker inspect --format '{{.HostConfig.Memory}}'` showing the configured
  limit. Host and `/health` resource metrics remain the fallback safety net.
- 2026-12-15 memory profile after the radio refactor:
  - Before ASR, the process is ~0.33 GB (compact gazetteer loader, projection
    and HTTP server).
  - A whole 60-second sherpa decode grows the ONNX Runtime CPU arena to
    ~1.8–2.5 GB (1–2 vs 3 threads) and plateaus.
  - Decoding in silence-aligned chunks capped at 20 seconds
    (`ASR_SHERPA_MAX_CHUNK_SECONDS=20`) keeps the live Pi process around
    **~0.65 GB RSS** with `ASR_CPU_THREADS=3`, while ASR latency stays
    ~2.5–4.5 s per 60-second segment.
  - The health monitor's RSS ceiling defaults to 1.5 GB; setting the chunk
    cap to `0` restores whole-segment decoding and requires raising that
    ceiling again.
- Use the official 27 W USB-C power supply, an active cooler and Ethernet.
- Monitor `df -h`, `docker system df` and `dmesg` for SD I/O errors.

### Networking and routing

- The radio pipeline needs outbound HTTPS to the streams, Hugging Face and the
  backend publish endpoint. No inbound port is required.
- Valhalla runs on the Pi behind Tailscale Funnel and the Pi gateway Caddy.
  Tile builds stay on the Cloud Run job and the Pi pulls the public current
  artifacts weekly.
- The Funnel hostname is `https://routing-pi.tail6d9e76.ts.net`; the gateway
  enforces the routing bearer token before forwarding to Valhalla on
  `127.0.0.1:8002`, and a separate watch-tiles token for `/watch-tiles/*`.

### Recommended Pi sequence

1. Apply the fan curve with `setup.sh -fan`, or let `-ll` apply it.
2. Run `setup.sh -ll` to install prerequisites, build natively and prepare the
   Pi. During a fresh cutover the local radio stays live until cutover.
3. Confirm the Pi Zipformer benchmark on a 60-second dense sample. The measured
   Pi 5 result is 9.64× realtime on four threads, enough for one live VOV91
   source at 60-second segments. The local x86 host measured 70.86× on the 30M
   model and 65.01× on the 68M local/backlog model.
4. Run `setup.sh -cutover` to stop local, migrate the databases and queue,
   start the Pi live, and install agent/monitoring.
5. Confirm `/health` reports `dry_run=false`, `publish_enabled=true`, worker and
   capture running, and `publishQueue` draining.
6. Monitor temperature, fan speed, memory and the queue for 24–48 hours. If the
   queue age keeps rising, re-activate the local x86 as a temporary primary
   and keep the Pi for capture plus Coral priority triage. The local stack
   stays stopped as a rollback target until that decision is made.

## LC and CC

`LC` builds locally, pushes to Artifact Registry and runs the stack on a GCE
VM. `CC` builds with Cloud Build and deploys the same VM. Full provisioning
details, prerequisites, VM defaults, secrets and access live in
[DEPLOY.md](../operations/DEPLOY.md#radio-cloud-provisioning).

```bash
bash setup.sh -lc
bash setup.sh -cc
```

The cloud VM uses a persistent disk:

```text
/data/runtime
/data/models
```

Cloud bundles ship the 68M Zipformer and set `ASR_BACKEND=sherpa` and
`ASR_MODEL=/models/zipformer-vi-70k-int8`. The node agent and monitoring timers
are installed by default (`RADIO_AGENT=on`, `RADIO_MONITORING=on`).

Status and removal:

```bash
bash setup.sh -status-cloud
bash setup.sh -remove-cloud
RADIO_PURGE=on bash setup.sh -remove-cloud
```

The VM is removed by default; the data disk is removed only with
`RADIO_PURGE=on`.

## Remove

Local:

```bash
bash setup.sh -remove
```

`-remove` uninstalls the node agent and monitoring timers, stops the Compose
stack and removes the radio image. It keeps Docker, runtime, models, `.env` and
`config/radio.json` unless the prompt is accepted or `RADIO_PURGE=on` is set.

Pi:

```bash
RADIO_SSH_TARGET=user@host.tailnet bash setup.sh -remove
```

The Pi cleanup prints the full scope and asks `Remove ALL RoadAssist resources?
[y/N]`. The default is No, which exits without changing anything. Yes removes:

- radio container, Compose project and image
- runtime data, models, `.env`, config and the whole app root
- node agent, its systemd unit, environment file, user and backend registration
- radio monitoring timers
- Docker, Compose and `acl` when setup installed them and no other Docker
  containers exist
- Docker log-rotation config, the Compose plugin symlink and the Docker group
  membership added by setup
- the fan curve override, followed by a reboot

SSH access is kept. `RADIO_PURGE=on` skips the prompt and removes all;
`RADIO_PURGE=off` performs a partial cleanup that keeps data, models, config,
Docker and the fan curve. `RADIO_CLEANUP_DRY_RUN=1` prints the plan without
deleting anything.

Cloud:

```bash
bash setup.sh -remove-cloud
RADIO_PURGE=on bash setup.sh -remove-cloud
```

The VM is removed; the data disk is removed only with `RADIO_PURGE=on`.
