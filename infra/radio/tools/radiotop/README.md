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
--refresh SECONDS  polling interval, default 2
--tz-offset HOURS  display offset from UTC, default 0 (GMT)
--env-file PATH    file containing RADIO_CONTROL_SECRET
--secret VALUE     explicit control secret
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
e                    focus event log
f                    filter incidents by source
enter                open incident detail
z / Z                increase / decrease display timezone
r                    refresh now
?                    help
q                    quit
```

The provider strip shows Gemini/Cloudflare/Rules status and today's incident
counts by type. Press `P` for the full provider detail, including calls,
successes, failures, last success and last error.

The dashboard reads `/health`, `/events`, `/incidents` and `/sources`, and
writes through `PATCH /sources/{id}`, `/sources/{id}/restart`,
`/publish/pause` and `/publish/resume`.
