# mastertop

Unified host-side Textual dashboard that hosts the RoadAssist Pi dashboards as
one tabbed application:

- **Radio** (`Ctrl+1`) — radiotop
- **Routing** (`Ctrl+2`) — routetop
- **Fan** (`Ctrl+3`) — fantop
- **Watch tiles** (`Ctrl+4`) — watchtop

Each tab keeps the full functionality, dialogs, and page-specific keys of its
standalone TUI. The existing `radiotop`, `routetop`, `fantop`, and `watchtop`
commands remain available.

## Quick start

```bash
cd infra/mastertop
./pi-tui.sh
```

On first run `./run` creates `.venv` and installs `requirements.txt`
(Textual, Rich, httpx, and Pillow for the tile preview). The wrapper opens
**one SSH tunnel** to the Pi forwarding only the three service ports needed by
all tabs:

| Local port | Pi target | Used by |
|---|---|---|
| `18095` | `127.0.0.1:8090` | Radio API and Routing host health |
| `18096` | `127.0.0.1:8002` | Valhalla routing engine |
| `18097` | `127.0.0.1:8095` | 12V fan controller (Fan tab) |

The tunnel is closed automatically when the dashboard exits.

Local files used for controls:

- `infra/radio/.env` — `RADIO_CONTROL_SECRET` for Radio actions
- `functions/config/routingTui.json` — routing TUI cloud secret (if present)
- Your SSH key: `~/.ssh/roadassist_pi` by default

Secrets are passed through existing env/secret-file paths and are never
printed in the UI.

## Keys

Global keys:

| Key | Action |
|---|---|
| `Ctrl+1` … `Ctrl+4` | Switch to Radio / Routing / Fan / Watch tiles |
| `Ctrl+←` / `Ctrl+→` | Cycle to previous / next tab |
| mouse click on tab | Switch tab |
| `?` | Help for the active tab |
| `r` | Refresh the active tab |
| `q` | Quit the master dashboard |
| `Esc` / `q` in a dialog | Close the dialog |

Tab switches and quit are ignored while a dialog is open. Closing a detail or
form dialog restores focus to the widget that opened it, and each tab remembers
its last focused child (table, Events log, Logs, etc.) when you switch away and
back.

The active tab keeps its standalone keys. For example:

- **Radio:** `tab`/arrows select source, `space` toggle source, `p` pause/resume
  publishing, `R` restart capture, `P` providers, `I` pipeline/gazetteer,
  `H` hotspots, `i`/`e` incidents/events, `f` source filter, `g` grouped/raw,
  `c` state filter, `w` event filter, `z`/`Z` timezone, `enter` detail.
- **Routing:** `s` smoke test, `l` logs, `v` log service, `f` log filter,
  `1`/`2` routes/logs, `enter` route detail.
- **Fan:** `m` curve/fixed mode, `e`/`enter` edit, `a` add point, `d` delete
  point, `+`/`-` adjust duty, `h` limits, `x` reset.
- **Watch tiles:** `p` or `enter` opens the full-screen map preview, `s` run
  sync, `v` verify, `l` logs, `r` refresh. In the preview: arrows pan the
  viewport, `+`/`-` zoom preserving the center, `t` toggles light/dark, `r`
  reloads, `0`/`Home` recenters, `Esc` closes. The viewport stitches all
  visible tiles around the center (typically ~5×4 tiles) with a center
  crosshair, progressive cache updates, batched SSH tile reads, and clear
  missing/out-of-coverage handling.

## Behavior

- The first focusable table in each tab receives focus on activation:
  Radio incidents, Routing routes, Fan curve, and the Watch tiles status
  scroller. `Enter` opens incident / route detail, edits the selected Fan curve
  point, and opens the Watch tile preview.
- Tabs are the top chrome and show plain numeric prefixes plus symbol-only
  status badges: `1 Radio ●`, `2 Routing …`, `3 Fan ▲`, `4 Watch tiles ✕`.
  There is no duplicate telemetry header; every tab already shows its own
  resource/status data. Badge colour carries the status, so tabs stay compact.
  Radio reports `WARN` on capture exits/stalls or consecutive worker-music
  errors and `ERR` when a live source stops/errors or gazetteer/resolver
  fails; Routing reports `WARN` on stale tiles or failed health probes; Watch
  tiles reports `WARN`/`ERR` for failed checks/audit or stale heartbeat. Hidden
  tabs keep their last badge. A one-line hint bar shows global shortcuts plus
  the active tab's most useful keys.
- Only the active tab polls; switching away pauses its timers, and switching
  back resumes and refreshes it. One unavailable service shows an error in
  its own tab without breaking the others.
- Watch tiles shows a **PI RESOURCES** card (CPU/load, RAM, disk, temperature,
  12V and Pi fans, throttle, uptime/model) collected on the Pi with the status
  snapshot, followed by the structured sync/manifest/tiles/service/action view.
- The Watch tiles tab refreshes automatically while active and runs status,
  sync, verify, and log collection in background workers with visible busy
  state. Its structured view reports the last pull, latest GCS manifest,
  bundle size/SHA-256, expected versus on-disk counts, coverage/bounds,
  versions, disk free, gateway HTTP/latency, sync heartbeat/check state,
  health-audit result/checks/problems and 24-hour failures, both sync and
  health timer schedules, and last sync/verify actions. `v` performs real
  checks instead of only refreshing.
- Routing's cloud/logs actions and Watch tiles share `--ssh-host`/`--ssh-key`
  and one `--tz-offset`; `--fan-url` feeds the Fan tab plus the Radio,
  Routing, and Watch Pi resources cards. Watch tiles collects its state and
  host metrics over SSH from the Pi and probes the Pi gateway locally there.

## Direct run and options

`./run --help` groups options into **Global**, **Pi connection**, **Radio**,
**Routing**, **Fan**, and **Watch tiles** sections. Shared options replace the
old per-tab duplicates:

| Option | Applies to |
|---|---|
| `--tz-offset HOURS` | Radio, Routing, and Watch timestamps (default `7`) |
| `--ssh-host HOST`, `--ssh-key PATH` | Routing remote probes and Watch status/tiles |
| `--fan-url URL` | Fan tab, Radio/Routing Pi cards, and Watch Pi resources |
| `--watch-root PATH` | Watch data root on the Pi (or local host without SSH) |
| `--watch-refresh SECONDS` | Watch auto-refresh while its tab is active (default `25`) |
| `--once` | Aggregate JSON snapshot |

Refresh intervals stay per-tab (`--fan-refresh`, `--radio-refresh`,
`--routing-refresh`, `--watch-refresh`) because the Fan safety loop, Radio
polling, and Watch SSH refresh have different cadences. Credentials remain
separate per service because the tokens are distinct.

`./pi-tui.sh` fills in the tunnel and Pi defaults automatically. Common
environment overrides for `pi-tui.sh`:

| Variable | Default |
|---|---|
| `MASTER_PI_TARGET` | `archlinux@192.168.50.237` |
| `MASTER_SSH_KEY` | `~/.ssh/roadassist_pi` |
| `MASTER_TZ_OFFSET` | `7` (falls back to `ROUTING_TZ_OFFSET`) |
| `MASTER_WATCH_ROOT` | `/home/archlinux/roadassist-watch-tiles` |
| `MASTER_WATCH_REFRESH` | `25` seconds while Watch tab is active |
| `MASTER_RADIO_TUI_PORT` | `18095` |
| `MASTER_ROUTING_TUI_PORT` | `18096` |
| `MASTER_FAN_TUI_PORT` | `18097` |
| `ROUTING_API_URL` | `https://api-pgjgmzblba-as.a.run.app` |
| `ROUTING_TUI_SECRET_FILE` | `functions/config/routingTui.json` |
| `RADIO_ENV_FILE` | `infra/radio/.env` |
| `FAN_CONTROL_TOKEN` | empty |

If you already have your own tunnels, run directly:

```bash
./run \
  --tz-offset 7 \
  --ssh-host archlinux@192.168.50.237 \
  --ssh-key ~/.ssh/roadassist_pi \
  --radio-url http://127.0.0.1:18095 \
  --routing-url http://127.0.0.1:18096 \
  --routing-host-url http://127.0.0.1:18095/health \
  --fan-url http://127.0.0.1:18097 \
  --watch-root /home/archlinux/roadassist-watch-tiles \
  --watch-gateway-url http://127.0.0.1:8080/watch-tiles/current \
  --watch-token-file /home/archlinux/roadassist-pi-gateway/.env
```

One-shot aggregate snapshot (no TUI, useful for monitoring/scripts):

```bash
./run --once
```

It prints JSON with `generatedAt`, `radio`, `routing`, `fan`, and `watch`
sections; each service captures its own error instead of failing the whole
snapshot. Use `./pi-tui.sh --once` to include the tunnel-backed defaults.

## Tests

```bash
cd infra/mastertop
./run --help >/dev/null
.venv/bin/python -m unittest discover -s tests -v
```

Tests cover grouped/shared CLI options (one `--tz-offset`, shared SSH and fan
URL, watch root/refresh), focus defaults, Enter details/forms/preview, dialog
focus restore, tab focus preservation, modal guards, tab cycling, plain
numeric tab prefixes, badge symbols, responsive widths, Watch Pi resources,
async Watch refresh/sync/verify/logs, and the full map viewport preview.
Standalone TUI suites continue to exercise each pane through its original
wrapper.
