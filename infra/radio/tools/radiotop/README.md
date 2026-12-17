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
H                    hotspot report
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

The provider strip shows Gemini/Cloudflare/Rules status and today's incident
counts by type. Press `P` for the full provider detail, including calls,
successes, failures, last success and last error.

The dashboard reads `/health` (with ETag revalidation), `/events`,
`/incidents`, `/audit`, `/analytics/hotspots`, `/sources` and the optional fan
API, and writes through `PATCH /sources/{id}`, `/sources/{id}/restart`,
`/publish/pause` and `/publish/resume`. Resource cards are split into **PI
RESOURCES** (grouped hardware rows, 12V fan, official Pi fan and throttle),
**RADIO SERVICE** (RSS, threads, queues and music gate) and **CORAL TPU**
(hardware telemetry only). Cards stack vertically on narrow terminals.
