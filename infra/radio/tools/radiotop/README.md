# radiotop

Host-side Textual dashboard for the radio container.

```bash
cd infra/radio
./radiotop
```

The wrapper creates `.venv` on first run and installs `requirements.txt`.

Options:

```text
--url URL          API base URL, default http://127.0.0.1:8090
--refresh SECONDS  polling interval, default 5
--tz-offset HOURS  display offset from UTC, default 0 (GMT)
--env-file PATH    file containing RADIO_CONTROL_SECRET
--secret VALUE     explicit control secret
--fan-url URL      fan API base URL (pi-tui.sh tunnels 18092 -> 8095)
--once             print one health snapshot and exit
```

The bottom pane defaults to **Incidents**, with the full decision stream under
the **Events** tab. Event and incident timestamps show the full system date and
time in GMT by default; use `--tz-offset 7` for UTC+7, or `z` / `Z` inside the
dashboard.

Keys:

```text
tab / left / right   select source
space                enable or disable source
p                    pause or resume publishing
R                    restart source capture
P                    provider status and today totals
I                    ingest, worker, pipeline, gazetteer and resolver status
S                    audio retention settings
H                    hotspot report
E                    focus nightly evaluation report
h                    toggle evaluation checks / history
i                    focus confirmed incidents
e / l                focus event log
f                    filter incidents by source
g                    toggle grouped / raw incidents
c                    cycle incident state filter
w                    toggle all / warning events
enter                open incident detail
z / Z                increase / decrease display timezone
r                    refresh now
?                    help
q                    quit
```

The header shows `geo:SPATIALITE` and `res:SPATIALITE` when the SpatiaLite
gazetteer and Python resolver are active. A JSON path is flagged
`LEGACY-CONFIG` and pipeline errors or resolver failures show `ERROR` in red;
a missing database fails closed at startup. An unreachable health endpoint
shows an error in the header.
Press `E` for the Evaluation tab (nightly read-only report): header verdict,
age and check counts, KPI cards with baseline deltas and sparklines, checks
table (`area`, `check`, current, baseline, delta, threshold, status), Enter for
check detail/history and failing examples, and `h` to toggle the run-history
table. The `failures` card and queue check track new failures since the
previous run; the check detail keeps the rolling two-day failure count,
category breakdown and recent historical examples as context. The header shows
`eval:` and the tab badge turns `WARN` when an available evaluation is stale,
warn or fail; the job never publishes or mutates records.
Press `I` for the pipeline dialog with path, schema/SpatiaLite versions, build
and admin metadata, entry/road/component/intersection/POI/anchor/alias counts,
resolver status, latency percentiles, compact retained-audio usage, worker
music error windows (`errorsLastHour`, `consecutiveErrors`, last success/error)
and per-source ingest details (capture state, last segment age, exits/stalls
per hour, last exit time/reason and cadence alerts); `--once` prints the same
health fields as JSON. Source cards always show a capture-exit row (`exits N/h  age  reason`; normal
sources show `exits 0/h  -  no capture exits` so both cards stay the same
height), the header shows recent exit counts, and the tab badge turns `WARN`
for capture exits/stalls or consecutive worker-music failures. Press `S` for the audio retention dialog
showing the current cap in GB, retained archive bytes/count/oldest/newest,
free data disk and directory. Enter a cap and press Enter or Save; `0` disables
retention and clears the archive. Local input errors stay in the dialog, while
API or disk rejections appear as control notifications. Changes apply live
without restarting the worker. The provider strip shows Gemini/Cloudflare/Rules status, p95 latency,
error counts and today's incident/fallback totals. Press `P` for full provider
detail including p50/p95/last latency, timeout/rate-limit/HTTP/network error
counts, error types, fallback history, Gemini circuit state/failures/cooldown
and last attempts/retries, and today's extraction/resolver latency.
Incident detail includes resolver match provenance (`matchMethod`,
`matchScore`, `matchMargin`, `collisionCount`), extraction/resolver latency,
structural IDs/precision and backfill status/method/quarantine reason. The
incidents header audit strip shows override failures, quarantined records,
cross-scope outliers, missing entity metadata, outside-boundary records and
scope conflicts from the current audit report.

The `RADIO SERVICE` card also shows the worker music row (`wmusic`: errors in
the last hour, consecutive errors, last success age) and retained-audio usage
with percent used (amber at 80%, red over cap). The dashboard reads `/health`
(with ETag revalidation), `/events`,
`/incidents`, `/audit`, `/audit/evaluation`, `/analytics/hotspots`, `/sources`
and the optional fan API, and writes through `PATCH /sources/{id}`, `/sources/{id}/restart`,
`/publish/pause`, `/publish/resume` and `PATCH /settings`; the control client
also exposes `GET /settings` and `GET /audit/evaluation`. `/health` includes
`settings`, retained-audio `retention` stats and a compact `evaluation`
summary. Resource cards are split into **PI RESOURCES** (grouped
hardware rows, 12V fan, official Pi fan and throttle), **RADIO SERVICE** (RSS,
threads, queues, retained-audio usage/cap, music gate and worker music health)
and **CORAL TPU** (hardware telemetry only). Cards stack vertically on narrow
terminals.
