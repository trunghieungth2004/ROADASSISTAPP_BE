# Coral KWS sidecar

Runs the compiled Vietnamese keyword spotter on the Coral USB Accelerator and
can raise the priority of pending ASR jobs. The current model is **not accurate
enough for promotion**; run it with `RADIO_KWS_PRIORITY=0` (shadow) until a new
held-out test passes. It never deletes audio or changes job status.

## Current status

The 2026-12-11 held-out test had 69 real radio segments and 3 keyword
segments. The 9-class model collapsed to `negative`. The best binary model at
0.85 detected 2 of 3 keywords with 8.7% precision and a 31.8% false-positive
rate. Live shadow mode promoted 12 of 22 scored segments at the same threshold.
The service is disabled by default (`RADIO_KWS_ENABLED=off`).

The sidecar reads `/data/queue.db`, scores each pending segment with 2-second
windows every 0.5 seconds, and sets `jobs.priority` to
`RADIO_KWS_PRIORITY` when a class in `RADIO_KWS_PRIORITY_CLASSES` crosses its
threshold. With `RADIO_KWS_PRIORITY=0` it only records scores.

## Build

The image must be built on the Pi because the Edge TPU runtime is arm64:

```bash
docker build --network=host -t roadassist-coral-kws:local coral_kws
```

## Model files

Mount the compiled model and calibration at `/models/kws`:

```text
models/kws/model_edgetpu.tflite
models/kws/labels.json
models/kws/thresholds.json
```

`thresholds.json` can be either a flat map of class to threshold or an object
with a `thresholds` key.

## Music gate

`music_gate.py` scores queue audio with YAMNet and supports two modes:

- `shadow` — records music/speech fractions only.
- `skip` — marks pure-music pending jobs as `SKIPPED`.

`skip` is the default. Pi uses the Coral build and `yamnet_edgetpu.tflite`;
local uses the CPU build and `yamnet.tflite`. The rule is conservative: music
fraction at least 0.95 and max Speech below 0.20.

The live Pi audit on 2026-12-13 found 653 of 679 music-only segments skipped.
The 26 misses came from the former PENDING-poll claim race. The poller is now
retired: the worker calls `POST /score` (`{"path": "/data/...", "source_id":
...}`) after claiming a job and before ASR; the gate returns a cached
`state.db` score or runs ffmpeg plus the locked model, stores features, and
returns `musicOnly` plus `mode`. Paths are restricted to `/data`. In `skip`
mode the worker marks the job `SKIPPED`, removes the segment and emits a
`music_skip` event; if the gate is unavailable or exceeds
`RADIO_MUSIC_TIMEOUT_SECONDS` (default 8) the worker fails open to ASR and
increments `workerMusic.errors`. `unavailable` scoring is bounded by
`RADIO_MUSIC_FFMPEG_TIMEOUT_SECONDS` (default 60), and a watchdog exits the
process if scoring makes no progress for `RADIO_MUSIC_WATCHDOG_SECONDS`
(default 120). `/health` exposes `healthy`, `scoring`, `lastScoredAt`,
`lastAttemptAt`, `lastProgressAt`, `staleSeconds`, `stale`,
`pendingAgeSeconds`, `scoredLastHour`, `attempts`, `errors` and `lastError`;
the Compose healthcheck requires online+healthy+device. Client disconnects are
suppressed and queue stats are cached. See
[YAMNET_AUDIT.md](../../../documentation/radio/YAMNET_AUDIT.md).

```bash
docker compose --profile music-gate up -d music-gate
docker compose --profile music-gate-cpu up -d music-gate-cpu
curl -fsS http://127.0.0.1:8093/health | python3 -m json.tool
```

The read-only filter audit joins the score ledger, queue and transcripts:

```bash
python3 tools/yamnet_filter_audit.py \
  --state runtime/music-gate/state.db \
  --queue runtime/queue.db \
  --transcripts runtime/transcripts
```

## Coral monitor

The monitor profile exercises the Edge TPU and exposes `/health` without
touching the ASR queue:

```bash
docker compose --profile coral-monitor up -d coral-monitor
curl -fsS http://127.0.0.1:8092/health | python3 -m json.tool
```

It reports model, input/output shape, USB bus/speed, runs, mean and p95
latency. `RADIO_CORAL_HEALTH_URL` lets the radio `/health` payload include this
for the TUI.

## Run

```bash
docker compose --profile coral up -d coral-kws
curl -fsS http://127.0.0.1:8092/health | python3 -m json.tool
```

Set `RADIO_KWS_PRIORITY=0` in `.env` for shadow mode. The current model must not
promote jobs.

From another computer:

```bash
ssh -N -L 18095:127.0.0.1:8092 \
  -i ~/.ssh/roadassist_pi archlinux@192.168.50.237
curl -fsS http://127.0.0.1:18095/health | python3 -m json.tool
```

## Environment

| Variable | Default | Meaning |
|---|---|---|
| `RADIO_KWS_QUEUE_DB` | `/data/queue.db` | ASR queue database |
| `RADIO_KWS_MODEL` | `/models/kws/model_edgetpu.tflite` | Compiled Edge TPU model |
| `RADIO_KWS_LABELS` | `/models/kws/labels.json` | Output class order |
| `RADIO_KWS_THRESHOLDS` | `/models/kws/thresholds.json` | Per-class thresholds |
| `RADIO_KWS_STATE_DB` | `/data/coral-kws/state.db` | Scored-path ledger |
| `RADIO_KWS_HOP` | `0.5` | Window hop in seconds |
| `RADIO_KWS_PRIORITY` | `100` | Priority written on a hit |
| `RADIO_KWS_PRIORITY_CLASSES` | `un_tac,tai_nan,ngap,chay,no,ket_xe` | Classes that promote |
| `RADIO_KWS_MIN_WINDOWS` | `1` | Windows above threshold required |
| `RADIO_KWS_INTERVAL` | `2.0` | Queue poll interval |
| `RADIO_KWS_PORT` | `8092` | Health port |

`cao_toc` and `ham` are not priority classes; they describe road type or
location, not an incident.

## Health

`/health` reports the model, thresholds, scored count, hit count, queue totals,
last segment scores, and Coral latency. `/scores?limit=50` lists recent
segments.

The sidecar is priority-only. It does not filter or discard audio. Filter mode
requires a held-out real-radio recall result that is high enough to trust.


## Coral boot/hotplug recovery

The Coral re-enumerates as `18d1:9302` a few seconds after power-on. A
`music-gate` container that starts before that can miss the USB node and
report `Failed to load delegate from libedgetpu.so.1`.

`music-gate` now retries delegate initialization every
`RADIO_MUSIC_RETRY_SECONDS` (default 5), and Compose bind-mounts
`/dev/bus/usb` so hotplugged nodes are visible. If the TUI still shows an
error, wait for `lsusb | grep 18d1` to show `18d1:9302`, then:

```bash
cd /home/archlinux/roadassist-radio
docker compose --profile music-gate up -d --force-recreate music-gate
curl -fsS http://127.0.0.1:8093/health | python3 -m json.tool
```

Expect `status: online`, `device.present: true`, and `speed: "5000"`.
`runs` is a lifetime scored count, not a live inference counter.
