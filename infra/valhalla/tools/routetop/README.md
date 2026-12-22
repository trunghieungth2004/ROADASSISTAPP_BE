# routetop

Host-side Textual dashboard for the Pi routing engine. It uses the shared
RoadAssist TUI theme and layout together with `radiotop`.

Local Pi view, with hardware, routing telemetry and logs over SSH:

```bash
cd infra/valhalla/tools/routetop
./pi-tui.sh
```

The wrapper tunnels Valhalla on `18002` and the radio health endpoint on
`18091`, then runs the local TUI. The radio `/health` endpoint supplies the Pi
hardware panel; the SSH connection supplies Valhalla/Pi gateway Caddy container stats,
tile sync state, health-probe history and logs.

Direct mode, when running on the Pi:

```bash
cd /home/archlinux/valhalla/tools/routetop
./run --url http://127.0.0.1:8002 --host-url http://127.0.0.1:8090/health
```

Options:

```text
--url URL          Valhalla base URL
--host-url URL     radio health URL for Pi resources
--ssh-host HOST    remote host for telemetry and logs
--ssh-key PATH     SSH key for telemetry and logs
--api-url URL      routing API for the recent live routes
--api-secret-file PATH  routing TUI secret file
--fan-url URL      fan API base URL (pi-tui.sh tunnels 18093 -> 8095)
--refresh SECONDS  polling interval, default 30
--tz-offset HOURS  display timezone offset, default 0
--cloud            legacy Cloud Run status block
--once             print one JSON snapshot and exit
```

Direct mode reads `VALHALLA_URL` and `VALHALLA_AUTH_TOKEN` from the environment
or `functions/.env`. The bearer token is only sent to Valhalla requests, never
to the radio health endpoint or the routing API.

Keys:

```text
r                    refresh status, hardware, routes and telemetry
s                    run a route smoke test
l / 2                open Logs and load recent Pi logs
v                    cycle log service (valhalla / caddy)
f                    cycle log filter (all / warn+error)
1                    open Routes
enter                open route detail
question mark        help
q                    quit
```

Tabs:

```text
Routes   recent live POST /routes requests, newest first; enter opens detail
Logs     Valhalla or Pi gateway Caddy logs from the Pi, auto-refreshed while active
```

The Routes tab reads `/internal/routing/routes` with
`X-Routing-TUI-Secret`; the secret comes from the git-crypt protected
`functions/config/routingTui.json`. The feed keeps the 30 most recent routes;
a repeated cached request bumps the matching entry instead of adding a new
row.

The Pi Resources card shows hardware only plus both fans: custom 12V fan
duty/RPM/mode and the official Pi fan PWM/RPM read-only; radio process RSS is
not included. The second card shows Valhalla and
Pi gateway Caddy container status, memory/CPU/restart counts, tile version and sync age,
manifest presence, 24-hour health-probe availability and smoke latency, plus
the latest probe result/error and an explicit `tiles STALE` marker when
`routing_health.py` reports stale tiles. The overview colors a stale tile age
and shows the latest probe error; the tab badge becomes `WARN` on stale tiles
or a failed/missing health probe.
Custom fan data comes from `--fan-url` (tunneled through `18093` by
`pi-tui.sh`) and falls back independently if unavailable; official Pi fan data
comes from the radio host health payload. Resource cards stack vertically on
narrow terminals.
