# Radio setup

Setup, sizing and host notes for the radio hazard pipeline. Pipeline
architecture, deployment modes, extraction, gazetteer and publishing live
in [PIPELINES.md](./PIPELINES.md#radio-hazard-pipeline).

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
    jobs.py
    retention.py
    publish.py
    main.py
    cli.py
  data/
    hcmc_gazetteer.json
    hcmc_boundary.json
    hcmc_segments.json
    gazetteer_overrides.json
  scripts/
    build_gazetteer.py
    build_gazetteer.sh
    build_segments.py
    compact_segments.py
    build_geo.sh
    convert_model.sh
  deploy/
    radio-health.service
    radio-health.timer
    radio-coverage.service
    radio-coverage.timer
    radio-audit.service
    radio-audit.timer
  tools/
    audit_transcripts.py
    audit_daily.py
    coverage.py
    healthcheck.py
    hotspots.py
    location_overrides.py
    rebuild_projection.py
    reprocess.py
    install_monitoring.sh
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
  radioAnchors.ts
  radioIncidentRules.ts
  radioLocation.ts
  radioText.ts
  segmentIndex.ts
  hcmcBoundary.ts
  mapTilerGeocoder.ts
  data/
    hcmc_boundary.json
    segment_index.json
```

The route, controller, auth middleware and request schema stay in the shared
layers: `functions/routes/radioRoutes.ts`,
`functions/controller/radioController.ts`,
`functions/middleware/radioAuth.ts` and
`functions/validation/schemas/radio.ts`.

`runtime/` holds segments, the recent-audio buffer, `queue.db`, failures,
transcripts, the dry-run outbox, the `radio.db` incident projection and
`location-overrides.json`.
`models/` holds the Hugging Face cache and converted CTranslate2 models. Both
are mounted from the host and are gitignored. The container runs as UID 1000,
so `models/` must be writable by that user; `setup.sh` creates both
directories before Compose starts.

The checked-in gazetteer is generated from OSM; the builder and overrides
live under `scripts/` and `data/`. See
[PIPELINES.md](./PIPELINES.md#gazetteer) for the build command and coverage.

## Local LL quick start

Prerequisites:

- Docker Engine with Compose.
- 4 CPU cores and 8 GB RAM for PhoWhisper-small; 16 GB recommended for
  PhoWhisper-medium and for running Valhalla on the same machine.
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

The Gemini and MapTiler keys are not in this container. Gemini lives in
`functions/config/gemini.json`; MapTiler uses the same public key as FE/MOBILE
and is configured as `MAPTILER_KEY` in the backend environment. The backend
`/radio/extract` endpoint uses both: Gemini returns a schema-constrained
traffic decision, evidence quote and location anchors; the backend verifies
the evidence, resolves the anchors through the candidate road component or
MapTiler and returns publishable incidents. When a long road has no in-city
component, the resolver uses the named anchor nearest that road instead of an
arbitrary anchor, and drops the incident when no anchor is within 3 km.
Cloudflare fallback incidents are capped at `RADIO_FALLBACK_CONFIDENCE`
(default 0.9) and returned with `providerConfidence` and `fallback`; the cap
is a confidence ceiling, not a watch-only rule. Gemini must return a `checks`
array alongside `incidents`; when a checked `CONGESTION`/`HAZARD` candidate is
missing from `incidents`, the backend treats the Gemini result as incomplete
and switches to Cloudflare. When fallback is disabled, the partial Gemini
result is returned with a `Thiếu địa điểm` reason instead of failing the
request. Set `RADIO_EXTRACTOR=gemini` and `RADIO_EXTRACT_URL` in `.env` to use
that path instead of local rules.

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

`setup.sh -ll` asks for the model (`small`/`medium`/`large`) and the device
(`here` or `pi`). The image is always built on the dev machine. For the Pi,
the script checks SSH/Tailscale reachability, transfers the arm64 image with
`docker save | ssh docker load`, copies the compose file, `.env` and
`config/radio.json`, starts Compose and reads `/health` over SSH.

Non-interactive form:

```bash
RADIO_MODEL=small \
RADIO_DEVICE=pi \
RADIO_SSH_TARGET=user@host.tailnet \
RADIO_REMOTE_DIR=~/roadassist-radio \
bash setup.sh -ll
```

Cross-building arm64 requires Docker buildx/QEMU on the dev machine. The
remote side only needs Docker and the Compose plugin; the script does not
install them.

`RADIO_AGENT=on` (default) installs `roadassist-node-agent.service` after
the health check, so the host appears in Admin → Engines as a pending node.
Set `RADIO_AGENT=off` to run the stack without admin control.

The first build is large because it installs PyTorch and downloads the
PhoWhisper model on first use. On a Pi, use the official power supply and an
active cooler for the build and first inference.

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
capture log is written to `runtime/capture.log`.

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
[PIPELINES.md](./PIPELINES.md#capture-and-queue) for the full flow.

Retention defaults:

```text
RADIO_SEGMENTS_MAX_FILES=300
RADIO_SEGMENTS_MAX_BYTES=536870912
RADIO_SEGMENTS_ZERO_GRACE_SECONDS=120
RADIO_FAILED_MAX_FILES=200
RADIO_FAILED_MAX_AGE_DAYS=7
RADIO_RETENTION_SWEEP_SECONDS=60
```

Each sweep removes stale zero-byte segments and, when a cap is exceeded, the
oldest segments that are not the newest/open file and not referenced by a
pending or running queue job. `runtime/failed` is pruned by age first, then
by count. Set a cap to `0` to disable it. `GET /health` reports
`storage.segments` and `storage.failed` counts, bytes and ages.

## Multiple sources

`config/sources.json` defines all streams. One container runs one shared ASR
model and one queue with per-source priorities. VOH3 is primary; VOV Giao
thông TP.HCM 91.0 is the second source:

```text
https://play.vovgiaothong.vn/live/gthcm3/playlist.m3u8
```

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

`alert` is `gap` when the last segment followed more than
`RADIO_GAP_WARN_SECONDS` of missing audio, and `empty` when the source has
`RADIO_EMPTY_STREAK_WARN` consecutive empty or too-short transcripts.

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

### Publish retry queue

When publishing is live, confirmed incidents are sent immediately. A network,
429 or 5xx failure is written to the SQLite `publish_queue` in
`runtime/queue.db` instead of being dropped. The worker retries due items with
exponential backoff, respecting `RADIO_MAX_PUBLISH_PER_HOUR`. A 4xx response is
treated as permanent and is not retried. Queue flushing stops while
`RADIO_DRY_RUN`, `RADIO_PUBLISH_ENABLED=false`, or `runtime/pause_publish` is
active, so pending items wait. `GET /health` exposes
`publishQueue.pending`, `running`, `done`, `failed` and `oldestPending`; the
TUI header shows pending and failed counts. `runtime/outbox` remains the audit
trail, including `queue_api` and `queue_api_error` decisions.

The node agent exposes `RADIO_SOURCES_STATUS` and `RADIO_SOURCE_SET` to the
admin. Heartbeats include a compact source summary.

## radiotop

`radiotop` is the host-side terminal dashboard. It replaces the
`watch -n 2 'docker compose ps; curl /health'` loop with one htop-style
screen, one column per source, a confirmed-incident table, a live event log,
and controls.

```bash
cd infra/radio
./radiotop
```

It creates `tools/radiotop/.venv` on first run. Options:

```bash
./radiotop --refresh 1
./radiotop --once
./radiotop --tz-offset 7
./radiotop --url http://127.0.0.1:8090 --env-file .env
```

The bottom pane defaults to all active states; the header shows confirmed,
watch, supporting, cleared, rejected, out-of-scope, duplicate and stale
counters. Press `c` to filter confirmed/watch/etc. The full decision stream is
under the Events tab. The incident table `Aired` column is the segment start
time, not the processing time. `Gap` shows a warning when the segment followed
more than 45 seconds of missing audio. The incident table appends `+N` to a
location when the same event carries additional labels, and the detail view
lists them under `also`. Grouped view shows one representative per event; raw
view shows every label. Rejected incidents show a short reason in the table
`Reason` column and the full manual reject reason under `override` and
`reason` in the detail view. The detail view adds the
segment end, processing time, duration, provider, raw provider confidence and
gap before the segment.

Timestamps show the full system date and time in GMT by default. Use
`--tz-offset HOURS` or `z` / `Z` inside the dashboard. The header shows the
host uptime, today's fallback count, publish queue pending/failed counts, and
an alert when any source has an active gap or empty-transcript streak.

Keys:

```text
tab / left / right   select source
space                enable or disable source
p                    pause or resume publishing
R                    restart source capture
i                    focus incidents
e                    focus event log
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
source control is `PATCH /sources/{id}`; publishing is paused or resumed
through `/publish/pause` and `/publish/resume`.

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
publishable, its coordinates are inside HCMC, and it is not in an excluded
corridor.

Below confirmation, rows carry a lifecycle state:

```text
WATCH         standalone, 0.80–0.89, specific HCMC location
SUPPORTING    matches a confirmed incident within 45 minutes
CLEARED       incident explicitly ended
OUT_OF_SCOPE  excluded province or corridor
REJECTED      below 0.80 or a generic location label
DUPLICATE     repeats an earlier incident or watch mention
STALE         watch older than 24 hours
```

`WATCH` rows are clustered by type and label within 45 minutes. The first
row keeps the watch state and a `watchMentionCount`; repeats become
`DUPLICATE`. A watch is marked `watchPriority=high` when it contains strong
wording (`kẹt xe`, `ùn tắc`, `ngập`, `va chạm`, ...) or has at least two
mentions. Stale watch rows stay in `view=raw` but are hidden from the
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
does not look like missing audio. The default threshold is 45 seconds and can
be changed with `--gap-threshold`.

## Transcripts and gate

Every captured segment is written to
`runtime/transcripts/<source>/YYYY-MM-DD.jsonl`, including empty transcripts.
One record is normally produced per 30-second segment, but the cadence is not
a guaranteed heartbeat:

- ffmpeg segment boundaries are usually 29–31 seconds;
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
`gapBeforeSeconds` value above `RADIO_GAP_WARN_SECONDS`; the worker also emits
a `gap` event and an `empty_streak` event after three empty or too-short
segments.

Audio is still deleted unless `RADIO_KEEP_AUDIO=true`, but the worker keeps a
rolling buffer under `runtime/recent/<source>/`:

```text
RADIO_RECENT_AUDIO_MINUTES=30
RADIO_RECENT_AUDIO_MAX_BYTES=268435456
```

The buffer is pruned by age and size. It is not a replacement for
`RADIO_KEEP_AUDIO`; it is a short replay window for empty, suspicious or gapped
segments.

`RADIO_GATE_MODE` controls the pre-Gemini gate:

- `log_only` calls Gemini for every non-empty transcript but records what the
  gate would have done.
- `enforce` skips non-traffic transcripts and uses `RADIO_GATE_SHADOW_RATE`
  to sample skipped segments for evaluation.
- `off` bypasses the gate.

Gate keywords live in `config/gate.json`, `config/gate-voh3.json` and
`config/gate-vov91.json`; changes reload on the next segment. A traffic hit
enters hot mode for `RADIO_GATE_HOT_MINUTES`.

Congestion phrases allow up to two filler words between their tokens, so
`di chuyển rất chậm` matches `di chuyen cham`, and `xe đông chậm` matches
`dong cham`. Hazard, strong, and negative keywords still require exact
word spacing; this keeps `va xe đông chậm` from being mistaken for
`va cham`. The audit regression cases are
`segment-20261201-105217.mp3` and `segment-20261201-100253.mp3`.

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

`tools/regeocode_incidents.py` reviews records that have no
`locationPrecision` and are more than 1 km from their gazetteer component.
It writes a report under `runtime/audit/` and does not change anything by
default. `--apply` writes a timestamped backup of `incidents.jsonl` and
updates only the clear single/nearest-component snaps. Review the report
before applying.

Records with a manual decision in `runtime/location-overrides.json` are
skipped. Use `tools/location_overrides.py` for decisions that cannot be
snapped automatically instead of editing the ledger.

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
different labels. Records sharing the same `segmentId` are clustered.
Accidents, obstructions and floods are clustered when their evidence quotes
overlap by at least 60% within 3 km, or within 5 minutes at any distance.
An accident and an obstruction at the same point within 45 minutes are also
clustered, keeping the accident as the root. Congestion uses a 45-minute
window and clusters within 1 km at 60% quote overlap or along the same label
within 2 km. Obstructions and floods cluster along the same label up to 5 km
when the quotes overlap by at least 30% beyond 1.5 km. This keeps one
accident reported as `Võ Nguyên Giáp`, `An Khánh` and `Cầu Sài Gòn` from
becoming three confirmed incidents. When a later report in a cluster is
publishable and the earlier root is not, the publishable report becomes the
event representative and the earlier root becomes a duplicate.

The incident store persists the backend `kind`. A `ward` label is treated as
generic, so a ward such as `An Khánh` cannot confirm as a road incident.
Historical labels are backfilled from the gazetteer on load, so an untyped
ward such as `Bến Thành` is also rejected. A `xa lộ` highway label is exempt
from the ward `xa` rule, and generic labels such as `vòng xoay` or
`đường dân sinh` are rejected.

### Incident projection and location overrides

`incidents.jsonl` is the append-only report ledger. The API, TUI and CLI read
the materialized projection in `runtime/radio.db`, which is rebuilt from the
ledger after every recorded batch and on startup. `radio.db` is disposable:
rebuild it at any time from the ledger and overrides.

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
`runtime/health/boots.jsonl`. A state change can be POSTed to
`RADIO_ALERT_WEBHOOK`; without a webhook the probe is local-only.

`tools/coverage.py` reports scheduled-window coverage per source, segment
counts, peak hours and gaps. It reads host boot intervals from
`journalctl --list-boots` and labels each gap `host_down` or `capture_gap`, so
an overnight power loss is not confused with a stream failure. The daily
report is written to `runtime/audit/coverage-daily.json`.

`tools/audit_daily.py` writes `runtime/audit/latest.json`, which `GET /audit`
serves. It reports multi-location events, same-response collapses, fallback
incidents, confirmed/watch rows without precision, and the largest coverage
gaps.

The `deploy/` directory contains systemd units for a five-minute health probe
and daily coverage and audit reports:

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
| PhoWhisper-small | 244M | 4–8 GB | 2 vCPU | ~0.5–1 GB | Recommended starter |
| PhoWhisper-medium | 769M | 8–16 GB | 4 vCPU | ~1–2 GB | Better street names |
| PhoWhisper-large | 1.55B | 16–32 GB | 8 vCPU or GPU | ~2–4 GB | Not needed for one station |

The `transformers` backend loads PhoWhisper directly and works on ARM64
with PyTorch CPU wheels. For live capture use `faster-whisper` with a
CTranslate2 int8 model:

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

Measured on the current 24-thread CPU host for the 38-second test clip:

| Runtime | Model | Time |
|---|---|---:|
| Transformers | PhoWhisper-medium | ~3–5 min |
| faster-whisper int8 | PhoWhisper-medium | ~25 s |
| faster-whisper int8 | PhoWhisper-small | ~9–18 s |

Use small for live capture and medium for offline re-transcription. The
image pins `av<19` because faster-whisper 1.2.1 does not support PyAV 19.

The first model download goes into `models/huggingface`; converted models
go under `models/phowhisper-*-ct2`. Mount the directory so rebuilds and
restarts do not download or convert again.

## Disk sizing

| Item | Approx |
|---|---:|
| OS and runtime | 10–15 GB |
| Docker images and build cache | 5–15 GB |
| PhoWhisper-medium int8 | 1–2 GB |
| Audio buffer, 7 days | ~5 GB |
| Logs, temp, transcode | 3–8 GB |
| Free headroom | 15–20 GB |

Forty to sixty GB is enough for the starter. Use 50–80 GB for comfortable
updates and a second model. Push audio to GCS and rotate logs if disk is
tight.

## Raspberry Pi 5

The Pi 5 can run the radio pipeline and Valhalla, but memory and thermals are
the constraints.

| Pi 5 | Radio pipeline | Valhalla | Verdict |
|---|---|---|---|
| 4 GB | PhoWhisper-tiny/base | Not recommended | Too tight |
| 8 GB | PhoWhisper-small | Tight | Radio only, or Valhalla only |
| 16 GB | PhoWhisper-small/medium | HCMC extract | Recommended combined host |

### Memory budget

| Component | Approx RAM |
|---|---:|
| Raspberry Pi OS + Docker | 1–2 GB |
| Valhalla, HCMC tiles | 1–3 GB |
| PhoWhisper-small | 2–3 GB |
| PhoWhisper-medium | 4–6 GB |
| Python worker + ffmpeg | 1 GB |
| Headroom | 2 GB |

16 GB is the comfortable configuration. On 8 GB, use PhoWhisper-small and
avoid running Valhalla alongside it.

### Valhalla on the Pi

The `ghcr.io/valhalla/valhalla:latest` image is multi-architecture and has an
`arm64` manifest, so the Pi can run the same engine image. The cost is tile
build time and memory.

- Do not build the full Vietnam extract on the Pi unless you have time and
  patience. Use an HCMC-only `.osm.pbf`.
- Put the HCMC extract at `infra/valhalla/region.osm.pbf` before building.
- Building tiles on a Pi can take hours and several GB of RAM; monitor
  temperature and free memory.
- The existing `infra/valhalla/setup.sh` fetches the Vietnam extract by
  default. For the Pi, build the image directly with Docker Compose or set
  `VALHALLA_OSM_URL` to the HCMC extract and run the local mode.
- The Valhalla container uses two threads by default. On a 4-core Pi, leave
  two cores for ASR or pin the containers with `cpuset`.

The radio Compose file includes an optional `valhalla` profile:

```bash
docker compose --profile routing up -d
```

### Storage and cooling

- Use NVMe over USB or a PCIe HAT; SD cards are not suitable for 24/7
  writes.
- Use the official 27 W USB-C power supply.
- Use an active cooler; sustained ASR and Valhalla will heat the SoC.
- Use Ethernet rather than Wi-Fi for stream stability.
- Add a UPS if the Pi is the routing engine; power loss otherwise takes
  routing down.
- Watch `vcgencmd measure_temp`, `free -h` and `docker stats` during the
  first week; throttling shows up as a sudden real-time-factor drop.

### Networking

- The radio pipeline only needs outbound HTTPS to the stream, Hugging Face
  and the backend publish endpoint. No inbound port is required.
- If the Pi becomes the production Valhalla engine, expose it through a
  Cloudflare Tunnel or Tailscale Funnel, not a raw port forward.
- Put authentication in front of the tunnel if possible.
- Keep the Cloud Run Valhalla service as a fallback and switch
  `VALHALLA_URL` when needed.

### Recommended Pi sequence

1. Run the radio pipeline in `LL` with PhoWhisper-small on peak windows.
2. Measure temperature, real-time factor and memory for a week.
3. Move to PhoWhisper-medium only if street names are weak and the Pi has
   headroom.
4. Add Valhalla using an HCMC extract, with CPU pinning and a tunnel.
5. Keep the cloud engine as fallback until the Pi has proven reliable.

## LC and CC

`LC` builds locally, pushes to Artifact Registry and runs the stack on a GCE
VM. `CC` builds with Cloud Build and deploys the same VM. Full provisioning
details, prerequisites, VM defaults, secrets and access live in
[DEPLOY.md](./DEPLOY.md#radio-cloud-provisioning).

```bash
RADIO_MODEL=small bash setup.sh -lc
RADIO_MODEL=small bash setup.sh -cc
```

The cloud VM uses a persistent disk:

```text
/data/runtime
/data/models
```

Cloud bundles default to the transformers backend and download the model into
the persistent cache on first boot. The node agent and monitoring timers are
installed by default (`RADIO_AGENT=on`, `RADIO_MONITORING=on`).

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
stack and removes the radio image. Runtime, models, `.env` and
`config/radio.json` are kept unless `RADIO_PURGE=on` is set. For the Pi, also
set `RADIO_DEVICE=pi` and `RADIO_SSH_TARGET=user@host.tailnet`.

Cloud:

```bash
bash setup.sh -remove-cloud
RADIO_PURGE=on bash setup.sh -remove-cloud
```

The VM is removed; the data disk is removed only with `RADIO_PURGE=on`.
