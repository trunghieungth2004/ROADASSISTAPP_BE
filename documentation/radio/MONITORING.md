# Radio monitoring

The radio monitor runs on the host, outside the container, so it can tell the
difference between a stream failure and the host being powered off.

## What runs

| Unit | Schedule | Output |
|---|---|---|
| `radio-health.timer` | every 5 minutes after boot | `runtime/health/health.jsonl`, `runtime/health/latest.json`, `runtime/health/boots.jsonl` |
| `radio-coverage.timer` | daily at 06:10 | `runtime/audit/coverage-daily.json` |
| `radio-audit.timer` | daily at 06:15 | `runtime/audit/latest.json`, served by `GET /audit` |
| `radio-eval.timer` | daily at 02:30 | `runtime/audit/eval-daily.json`, `eval-history.jsonl`, served by `GET /audit/evaluation` |
| `radio-gazetteer.timer` | Sunday at 01:30 and 04:00 Asia/Ho_Chi_Minh | `runtime/gazetteer/state.json`, `runtime/gazetteer/current` |
| `radio-backup.timer` | daily at 03:10 | rotated backups in `runtime/backups/` |
| `radio-two-source.service` | continuous, every 5 minutes | `runtime/two-source-monitor.jsonl` |

The health probe also creates a backup when none exists in the last
`RADIO_BACKUP_INTERVAL_SECONDS` (default 24h), so existing installations keep
getting backups even before the standalone backup timer is installed.

The health probe calls `http://127.0.0.1:8090/health` (cached by the radio
API; `/health/live` and `/health/summary` are the lightweight endpoints for
pollers). The coverage report reads `config/sources.json` and segment jobs
from `runtime/queue.db` (`DONE`, `SKIPPED` and `FAILED`, deduplicated by
segment start), so music-only skipped segments count as captured audio; it
falls back to transcript JSONL files only when `queue.db` is unavailable. The
audit report reads the projection database and the coverage report. The
nightly evaluation reads a temporary hard-linked/SQLite-backup snapshot of the
same runtime data, runs the offline `eval_accuracy` overrides/archive/fuzzy
suites plus queue/fallback/resolver/coverage/integrity checks, and writes only
reports under `runtime/audit/`; it never publishes or reprocesses records.

Compose services behind profiles must be started explicitly:

```bash
docker compose --profile music-gate --profile routing up -d
```

Use `music-gate-cpu` and no `routing` profile on a local CPU-only host.
Sidecars publish only to `127.0.0.1`, use bounded memory/CPU limits, and have
JSON-file log rotation (`10m × 3`).

## Install

`radio/setup.sh` installs monitoring automatically after the stack is healthy
and the node agent is installed. Disable it with `RADIO_MONITORING=off`.
Gazetteer sync is separate; enable it with `RADIO_GAZETTEER_SYNC=on`.

```bash
RADIO_MONITORING=on RADIO_GAZETTEER_SYNC=on bash setup.sh -ll
RADIO_MONITORING=on RADIO_GAZETTEER_SYNC=on bash setup.sh -lc
RADIO_MONITORING=on RADIO_GAZETTEER_SYNC=on bash setup.sh -cc
```

Manual install:

```bash
cd /home/archlinux/ROADASSISTAPP_BE/infra/radio
sudo tools/install_monitoring.sh --root "$PWD" --user "$USER" --port 8090
python3 tools/gazetteer_sync.py --root "$PWD" --seed-only
sudo tools/install_gazetteer_sync.sh --root "$PWD" --user "$USER" \
  --manifest-url "$RADIO_GAZETTEER_MANIFEST_URL"
systemctl list-timers 'radio-*'
```

A healthy install lists six timers and the monitor service:

```text
radio-health.timer          every 5 minutes
radio-coverage.timer        daily 06:10
radio-audit.timer           daily 06:15
radio-eval.timer           daily 02:30
radio-gazetteer.timer       Sunday 01:30 and 04:00 Asia/Ho_Chi_Minh
radio-backup.timer          daily 03:10
radio-two-source.service    continuous, 5-minute samples
```

On the production Pi, `radio-eval.timer` is installed in user scope
(`~/.config/systemd/user/radio-eval.timer`, linger enabled) and visible via
`systemctl --user list-timers radio-eval.timer`; its wrapper
`tools/nightly_eval.sh` runs inside the radio container, which bundles
`mod_spatialite`. The root installer ships the equivalent system-scope unit.
The initial pre-fix production run completed in about 14 minutes (420 fuzzy
samples and 2,868 archive records), finishing before the 03:10 backup: 8/9
checks passed with one `WARN` for 15 historical queue failures in the
two-day window; overrides were 81/81, fuzzy top-1 89.5%, coverage
97.9/98.3%, fallback 21.7%, resolver p95 4,813 ms and DB/gazetteer integrity
passed. The `queue.failures` check now gates on **new failures since the
previous run** (`finished_at` plus failed-total delta): 0 passes, 1–4 warns,
>=5 fails; the rolling two-day count and its category breakdown remain
visible as context, and a baseline-less first run is skipped rather than
warning on legacy failures. After deploying that fix (Pi image
`02e60b56d5a6`), a reduced in-container evaluation against a copy of the
history baseline returned **9/9 PASS** with `New queue failures 0` (total
229; recent 2-day 14 split into `asr_shape=4`, `rate_limit=4`,
`validation_4xx=3`, `provider_5xx=2`, `audio_decode=1`). The production
`runtime/audit/eval-daily.json` keeps the earlier pre-fix `WARN` until the next
scheduled 02:30 run writes the full report.

Gazetteer sync is installed only when `RADIO_GAZETTEER_SYNC=on` (or when the
standalone installer is run). Confirm the timer is active, the current version
advances, and `runtime/gazetteer/state.json` reports `current` rather than
`manifest_error`/`failed`. State includes `format: "spatialite"`, the active
SHA-256, counts, and SpatiaLite/schema versions. `GET /health` reports the
resolver pipeline (`pipeline: "spatialite"`, format, path, schema, counts) and
the last resolver engine/status. `radiotop` shows `geo:SPATIALITE` and
`res:SPATIALITE`; `P` shows provider latency/error/fallback detail plus Gemini
circuit state/retries, the Evaluation tab `failures` card and check detail
show new failures since the previous run with the two-day historical category
breakdown as context, `I` shows
full pipeline/gazetteer details including schema/POI/intersection counts,
resolver latency, compact retained-audio usage, worker music window errors and
per-source ingest exits/stalls/reasons, and `S` edits the bounded audio
retention cap live. `E` focuses the Evaluation tab (`PASS/WARN/FAIL`, age,
KPI cards with deltas/sparklines, checks table, Enter detail, `h` history);
the header shows `eval:` and the tab badge turns `WARN` for an available
stale/warn/fail evaluation. The `RADIO SERVICE` card shows retained usage/cap/percent
and worker music errors in the last hour/consecutive failures. Source cards
always render the exit row (`exits N/h  age  reason`, or
`exits 0/h  -  no capture exits`), and the header surfaces recent capture exit
counts and reasons.
`GET /settings` and `PATCH /settings` require `X-Radio-Control`; `/health`
exposes `settings.audioRetentionGb` and archive `retention` counts and ages.
Incident detail shows match provenance, extraction/resolver
latency and backfill state, and the incidents audit strip shows override
failures, quarantined records, cross-scope outliers and missing metadata. A
JSON path or missing DB is flagged (`LEGACY-CONFIG`/`ERROR`). There
is no JSON fallback. Sync only swaps artifacts inside the common downtime
window (23:00–04:45 Asia/Ho_Chi_Minh) unless `--force` is passed.

Archive replay, staged sync and cleanup/teardown are explicit operator commands:

```bash
cd infra/radio
python3 tools/replay_resolver.py --origin archive
python3 tools/cleanup_legacy_geo.py --mode dry-run
python3 tools/cleanup_legacy_geo.py --mode cleanup-legacy --apply
python3 tools/cleanup_legacy_geo.py --mode teardown-sqlite --apply --force
```

Use the master `scripts/teardown.sh --dry-run` / `--apply` entry point across
cloud, local and Pi. See [SQLITE_GAZETTEER.md](SQLITE_GAZETTEER.md) for the
two-system architecture, known limitations and full rollout/teardown plan.

The health service should exit with status 0 and print a JSON row containing
`"ok": true` and both sources. The coverage, audit and evaluation services are
oneshot daily jobs; run their commands manually if you do not want to wait for
the timer.

The optional custom 12V fan controller (`infra/fan`, `~/roadassist-fan` on
the Pi) writes its own `runtime/fan/status.json` and has its own Compose
healthcheck; see [12V PWM Fan Control](../operations/FAN.md).

The installer templates the units for:

```text
repository        --root
service user      --user
radio port        --port
gazetteer manifest --manifest-url
```

For the cloud VM the setup passes:

```text
--root /opt/radio --user root --port 8090
```

The timer files themselves live in `deploy/` and need no manual editing.

## Two-source monitor

`radio-two-source.service` is a long-running service, not a timer. It polls
`http://127.0.0.1:8090/health` every five minutes and appends one JSON row per
sample. It is installed and started by `tools/install_monitoring.sh` on both
the Pi and local nodes, and `Restart=always` keeps it alive.

The earlier monitor was a manually started shell loop that exited after 24
hours; it stopped on 2026-12-13 08:51 Asia/Ho_Chi_Minh and setup did not recreate it. Check
the replacement with:

```bash
systemctl status radio-two-source.service
journalctl -u radio-two-source.service -n 50 --no-pager
tail -n 5 runtime/two-source-monitor.jsonl
```

A failed health poll writes a row with an `error` field rather than skipping
the sample. The service writes only on the host and never changes radio state.

## Watch tiles status

`infra/watch-tiles/tools/watchtop` shows the watch-tiles sync badge, active
version, state age, tile counts and size, disk free, manifest match, timer
state, gateway probe, and recent sync logs. Run `./run`, `./run --once` for a
JSON snapshot, or `./pi-tui.sh` to collect the snapshot from the Pi over SSH.
A missing tile directory or failed sync shows `ERROR`; an old state shows
`STALE`.

## Run once without waiting

```bash
cd /home/archlinux/ROADASSISTAPP_BE/infra/radio
python3 tools/healthcheck.py --root "$PWD"
python3 tools/coverage.py --root "$PWD" --days 2 --gap-minutes 5
python3 tools/audit_daily.py --root "$PWD" --days 2
tools/nightly_eval.sh --days 2
```

`nightly_eval.py` is read-only against production records: it snapshots into a
temporary directory, never calls publish or provider APIs, and writes
`runtime/audit/eval-daily.json` plus `runtime/audit/eval-history.jsonl` for the
TUI and `GET /audit/evaluation`. The `tools/nightly_eval.sh` wrapper runs the
tool inside the running radio container (which bundles `mod_spatialite`), or
falls back to host Python; `radio-eval.timer` invokes this wrapper at 02:30.

The audit report also includes `ledger.overrideAlignment` (human decisions
in `location-overrides.json` checked against the projected records: reject,
relocate target within 100 m and keep preserved), `ledger.backfillMethods`
(`coordinate_snap`, `clues`, `override`), `ledger.coordinateSnapCount` and
`ledger.overrideMethodCount`. A failed override alignment entry lists the seq,
action and reason so a backfill/override regression is visible before
publication.

The offline evaluation harness reads existing runtime artifacts without API
calls:

```bash
cd /home/archlinux/ROADASSISTAPP_BE/infra/radio
python3 tools/eval_accuracy.py --modes overrides --output /tmp/overrides.json
python3 tools/eval_accuracy.py --modes fuzzy --fuzzy-samples 60 --output /tmp/fuzzy.json
python3 tools/eval_accuracy.py --modes archive --output /tmp/archive.json
```

Use the override suite as the operational gold regression gate after any
backfill/override change, the fuzzy suite as the candidate-retrieval retrieval
gate, and archive replay as a drift/acceptance diagnostic. Public dataset files
can be scored through the optional `--address-dataset` and `--asr-results`
adapter options; datasets are not stored in the runtime.

Provider and resolver telemetry is persisted without changing the response
model:

- transcript JSONL `gemini` rows carry `latencyMs`, `resolverLatencyMs` and
  the resolver `telemetry` object (call count, rejection breakdown and total
  resolver latency);
- Pi `incidents.jsonl` rows carry `extractionLatencyMs`,
  `resolverLatencyMs` and resolver provenance fields (`matchMethod`,
  `matchScore`, `matchMargin`, `collisionCount`);
- outbox payloads carry an `extractionTelemetry` block;
- `GET /health` exposes provider `timeouts`, `rateLimited`, `httpErrors`,
  `networkErrors`, `errorsByType`, `lastLatencyMs`, `latencyMsP50` and
  `latencyMsP95`, resolver latency percentiles and today's extraction/resolver
  latency percentiles; `extractor.geminiCircuit` carries circuit state,
  failures/threshold, cooldown and last status, with `lastGeminiAttempts` and
  `lastGeminiRetries`;
- `GET /health` and `/health/summary` include `settings.audioRetentionGb`,
  `retention` archive stats (`bytes`, `count`, `oldestAgeSeconds`,
  `newestAgeSeconds`, `limitBytes`, `enabled`, `path`) and the compact
  `evaluation` summary (`verdict`, `generatedAt`, `ageSeconds`, `stale`,
  check counts); `PATCH /settings`
  emits a `control`/`settings` event.
- `GET /audit/evaluation` returns the latest nightly evaluation report and
  history; `GET /audit` continues to serve the daily audit.

The daily audit's `geo` section flags records marked out of scope inside the
merged-HCMC polygon, confirmed points outside the polygon, confirmed MapTiler
geocode/generic rows, confirmed or watch rows without `locationPrecision`,
confirmed/watch rows whose evidence quote contains outside-region cues,
confirmed/watch rows with directional or generic non-location labels, and
same-label coordinate spread. The legacy JSON re-geocoder is retired with the
old pipeline and the SpatiaLite resolver does not fall back; reprocess records
through the active resolver (`tools/reprocess.py`), and keep manual corrections
in `runtime/location-overrides.json` (backed up by `location_overrides.py`).
Restart or let the worker reload pick changes up. Review replay reports from
`tools/replay_resolver.py` before changing resolver inputs.

`healthcheck.py` prints one JSON row. `ok` means the API answered and all
enabled live checks passed: source capture, repeated/current capture exits,
Coral/music-gate status and device, music-gate freshness/pending age and
worker fail-open errors, publish queue age and new queue drops
(`staleDropped`, `expired`, `queueFailed`), worker backlog/processing lag,
today’s fallback rate, and host resources (memory, temperature, throttling,
disk usage, SD write rate, process RSS). `serviceOk` separately tracks only
the HTTP response; `problems` lists every failed category and `sourceErrors`
lists failed sources. `music`, `publishDrops`, `fallback`, `resources` and
`backup` store the compact inputs for delta checks. Thresholds are env vars:
`RADIO_FALLBACK_RATE_MAX`, `RADIO_DISK_WRITE_BYTES_PER_SECOND_MAX`,
`RADIO_PROCESS_RSS_MAX_BYTES`, `RADIO_MUSIC_STALE_SECONDS`,
`RADIO_PUBLISH_PENDING_MAX_AGE_SECONDS`, `RADIO_WORKER_LAG_SECONDS`,
`RADIO_CAPTURE_EXITS_ALERT_PER_HOUR`, `RADIO_CAPTURE_GAP_ALERT_SECONDS`.
Music worker status exposes cumulative `errors`, `errorsLastHour`,
`consecutiveErrors`, `lastError`, `lastErrorAt` and `lastSuccessAt`; only
non-zero consecutive errors degrade health. Extraction retries raise on
429/5xx/network failures instead of skipping candidates; only permanent 4xx
errors end the job immediately. Capture exits now retain an upstream HTTP or
playlist failure reason for diagnosis. On the production Pi the deployed
health probe reports `ok: true` with consecutive music errors at `0` and
`errorsLastHour` at `0` while historical cumulative errors remain visible.
`coverage.py` and `audit_daily.py`
print a text summary unless `--json` is used.

## Pi/local incident audit

`tools/compare_nodes.py` compares the Pi and local report/event ledgers
without changing either database. It clusters reports by source, time, and
transcript quote, then reports coverage, label agreement, publishable impact,
coordinate spread, provider mix, and event divergence.

```bash
cd /home/archlinux/ROADASSISTAPP_BE/infra/radio

python3 tools/compare_nodes.py \
  --pi-host archlinux@192.168.50.237 \
  --since 12h

python3 tools/compare_nodes.py \
  --pi-db /tmp/pi-radio.db \
  --since today --json \
  --out runtime/audit/nodes.json
```

The output separates:

- clusters seen on both nodes, Pi-only, and local-only;
- exact, partial, and disjoint label sets, plus micro label F1;
- publishable labels and clusters that exist on only one node;
- shared-label coordinate p50/p90/p95/max and counts over 100 m, 500 m, 1 km;
- quote similarity and capture-time offset;
- Gemini/fallback counts by node and source;
- matched events, state differences, and unmatched confirmed events.

The comparison is a parity diagnostic, not a ground-truth accuracy score.
Pi and local capture independently, so a 27–50 second offset and different
segment boundaries are expected. Quote clustering is approximate. Use a
12-hour or longer window for a stable reading. Timestamps are UTC; `today`
means 00:00 UTC.

## Check status and logs

```bash
systemctl status radio-health.timer radio-coverage.timer radio-audit.timer radio-eval.timer
journalctl -u radio-health.service -n 50 --no-pager
journalctl -u radio-coverage.service -n 50 --no-pager
journalctl -u radio-audit.service -n 50 --no-pager
journalctl -u radio-eval.service -n 50 --no-pager
```

Inspect the latest health row:

```bash
cd /home/archlinux/ROADASSISTAPP_BE/infra/radio
python3 -m json.tool runtime/health/latest.json
```

Inspect today's coverage:

```bash
python3 tools/coverage.py --root "$PWD" --days 1 --gap-minutes 3
```

The deployed tool counts captured segments from `runtime/queue.db` first
(including music-skipped and ASR-failed segments), and uses transcript JSONL
files only as a fallback when the queue database is unavailable.

Inspect the audit served by the API:

```bash
SECRET=$(grep -E '^RADIO_CONTROL_SECRET=' .env | cut -d= -f2-)
curl -s -H "X-Radio-Control: $SECRET" http://127.0.0.1:8090/audit |
  python3 -m json.tool
```

## Read the gaps

`coverage.py` labels every gap longer than `--gap-minutes`:

- `host_down`: no transcript arrived while the host itself was not running,
  according to `journalctl --list-boots`.
- `capture_gap`: the host was up but the source did not deliver a segment.

A `host_down` gap that ends at the current boot time is a reboot or power
loss. A `capture_gap` during a scheduled window points at the stream, the
capture worker or the segment finalization path.

Coverage percentages are minute buckets with at least one captured segment
(queue `DONE`/`SKIPPED`/`FAILED` paths, or the transcript fallback) divided
by scheduled minutes. They are descriptive, not a service-level objective.
The production Pi coverage report after the 2026-12-23 deploy reads
`queue.db` and reported 99% for both sources over two days.

## Backups and restore

`tools/backup_radio.py` snapshots SQLite `radio.db`/`queue.db` with SQLite's
online backup API plus location overrides, source state, runtime settings
(`radio-settings.json`), gate config, redacted source metadata and gazetteer
state into a timestamped archive under
`runtime/backups/` (mode 0700, archive mode 0600, retained 14 by default).
`.env`, `config/radio.json` and stream URLs are never included, and retained
audio under `runtime/retained-audio/` is excluded. Set
`RADIO_BACKUP_EXTERNAL_DIR` to copy a sanitized archive to an external target
(USB/NFS/mounted disk); never point this at an unencrypted path expecting
secrets to be included.

```bash
python3 tools/backup_radio.py --root "$PWD"
python3 tools/backup_radio.py --root "$PWD" --verify runtime/backups/radio-backup-*.tar.gz
python3 tools/backup_radio.py --restore runtime/backups/radio-backup-YYYYMMDDTHHMMSSZ.tar.gz   --restore-target /tmp/radio-restore-check
```

For a real restore, stop radio and music-gate, restore `radio.db`,
`queue.db`, overrides and other runtime files into `runtime/` while keeping
`.env`/secret config intact, then start music-gate and radio in that order and
verify `/health`. Test restore regularly into a temporary directory.

## Webhook alerts

The health probe is local-only by default. To send a state-change alert, edit
the service environment:

```bash
sudo systemctl edit radio-health.service
```

Add:

```ini
[Service]
Environment=RADIO_ALERT_WEBHOOK=https://example.invalid/radio-alert
```

Then reload and restart the timer:

```bash
sudo systemctl daemon-reload
sudo systemctl restart radio-health.timer
```

The webhook receives JSON with `text`, `ok`, `status`, `latencyMs`, `error`,
`problems`, `bootId`, `seq`, and compact `sources`, `music`, `publishDrops`,
`fallback`, `resources`, `coral` and `backup` fields. Alerts fire on the
transition between healthy and unhealthy, not on every five-minute probe.
Configure `RADIO_ALERT_WEBHOOK` in the health service environment (or
`--webhook`/`RADIO_ALERT_WEBHOOK` when running `tools/install_monitoring.sh`).

The probe has no signature and no retries. Use an HTTPS secret URL, or put the
receiver behind an authenticating gateway. Full payload, receiver examples,
delivery limits and troubleshooting are in
[WEBHOOKS.md](./WEBHOOKS.md).

Test the state change without touching the real health state:

```bash
cd /home/archlinux/ROADASSISTAPP_BE/infra/radio
python3 tools/healthcheck.py --root /tmp/radio-monitor-test \
  --url http://127.0.0.1:9/health \
  --webhook http://127.0.0.1:9099/alert
python3 tools/healthcheck.py --root /tmp/radio-monitor-test \
  --url http://127.0.0.1:8090/health \
  --webhook http://127.0.0.1:9099/alert
```

The expected results are a failed alert followed by a recovered alert. If the
real stack has a source down, the second probe reports `degraded` instead of
`recovered`.

## After a repository move

If the repository moves from `/home/archlinux/ROADASSISTAPP_BE`, reinstall
with the new root:

```bash
sudo tools/install_monitoring.sh --uninstall
sudo tools/install_monitoring.sh --root /new/path/infra/radio --user "$USER"
```

## Disable or remove

Disable the timers without deleting the report files:

```bash
sudo systemctl disable --now radio-health.timer radio-coverage.timer radio-audit.timer radio-eval.timer radio-gazetteer.timer radio-backup.timer
```

Remove the units:

```bash
sudo tools/install_monitoring.sh --uninstall
sudo tools/install_gazetteer_sync.sh --uninstall
```

Remove the installed units:

```bash
sudo systemctl disable --now radio-health.timer radio-coverage.timer radio-audit.timer radio-eval.timer radio-gazetteer.timer radio-backup.timer
sudo rm /etc/systemd/system/radio-health.service
sudo rm /etc/systemd/system/radio-health.timer
sudo rm /etc/systemd/system/radio-coverage.service
sudo rm /etc/systemd/system/radio-coverage.timer
sudo rm /etc/systemd/system/radio-audit.service
sudo rm /etc/systemd/system/radio-audit.timer
sudo rm /etc/systemd/system/radio-eval.service
sudo rm /etc/systemd/system/radio-eval.timer
sudo rm /etc/systemd/system/radio-gazetteer.service
sudo rm /etc/systemd/system/radio-gazetteer.timer
sudo systemctl daemon-reload
```

## Failure playbook

| Symptom | Check |
|---|---|
| `latest.json` has `ok: false` but `serviceOk: true` | read `sourceErrors`; one enabled live source is not capturing |
| `latest.json` has `serviceOk: false` | `docker compose ps`, `curl http://127.0.0.1:8090/health`, `journalctl -u docker` |
| one source is down | `curl /sources`, `journalctl -u radio-health`, container capture log at `runtime/capture.log` |
| coverage gap says `host_down` | inspect `journalctl --list-boots`; confirm BIOS restore-on-power-loss or RTC wake if the host must run 24/7 |
| coverage gap says `capture_gap` | check the source stream, the capture worker and the segment finalizer for that source |
| audit shows fallback incidents | check `/health` provider counters, Gemini circuit state and backend Gemini/Cloudflare logs |
| Evaluation tab says `no evaluation yet` or `STALE` | run `tools/nightly_eval.sh --days 2`, check `journalctl -u radio-eval.service` (or `--user` on the Pi) and `runtime/audit/eval-daily.json` |
| source alert never arrives | webhook is transition-only; check `latest.json` and configure the webhook before the next failure |
| audit shows `precisionNone` | inspect `runtime/audit/latest.json` and apply a `--keep --precision` override |
| no reports after install | `systemctl list-timers 'radio-*'`, then run each service once manually |
| gazetteer update did not apply | `journalctl -u radio-gazetteer.service`, `runtime/gazetteer/state.json`, then verify the manifest URL and `/health` |
