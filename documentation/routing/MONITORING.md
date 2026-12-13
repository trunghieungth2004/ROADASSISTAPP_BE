# Routing TUI and monitoring

Routing monitoring is host-side and read-only by default. It probes the
public Valhalla engine and keeps history under `infra/valhalla/runtime/`.

### routetop

```bash
cd /home/archlinux/ROADASSISTAPP_BE/infra/valhalla
./tools/routetop/run
./tools/routetop/run --cloud
./tools/routetop/run --once
```

The TUI shows:

```text
Valhalla status, version and tiles age
Cloud Run revision, image and instance bounds when --cloud is used
last smoke status, latency, distance and duration
recent Cloud Run logs
```

Keys:

```text
r   refresh status
s   run route smoke
l   load recent Cloud Run logs
q   quit
```

### Health probes

`tools/routing_health.py` runs every five minutes:

```text
GET  VALHALLA_URL/status
POST VALHALLA_URL/route    fixed HCMC smoke OD
```

It writes:

```text
runtime/routing-health/health.jsonl
runtime/routing-health/latest.json
```

A status-only failure is `routing health failed`. A reachable engine with a
failed smoke route is `routing health degraded`. Recovery is sent after a
failed state. Set `ROUTING_ALERT_WEBHOOK` for transition alerts.

### Audit and coverage

```bash
python3 tools/routing_audit.py --root "$PWD" --days 2 --cloud
python3 tools/routing_coverage.py --root "$PWD" --days 2
```

`routing-audit/latest.json` reports probe availability, degraded/failed
counts, smoke success, p50/p95/p99 latency, versions, status codes and probe
gaps. `routing-coverage/latest.json` reports probes by hour and smoke success.

### Timers

```bash
sudo tools/install_monitoring.sh --root "$PWD" --user "$USER"
systemctl list-timers 'routing-*'
```

Installed units:

```text
routing-health.timer    every 5 minutes
routing-audit.timer     daily 06:20
routing-coverage.timer  daily 06:25
```

Remove them with:

```bash
sudo tools/install_monitoring.sh --uninstall
```

Cloud Run is scale-to-zero, so zero idle instances is normal. Use Cloud
Monitoring uptime checks and alert policies for host-independent alerts,
5xx rate, cold starts and p95 latency.

### Admin UI

Engines section:

- Pending node approvals
- Node cards with heartbeat, host, metrics and revoke
- Engine cards for `routing-cloud` and `radio-dev`
- Radio start/stop/restart, pause/resume publish, diagnostics, logs
- Routing smoke test, restart, diagnostics, logs
- Log dialog with raw text and download
- 15-second overview refresh

Cloud Run routing actions use the GCP adapter: restart the same image as a
new revision, trigger tile refresh, read Cloud Logging, run a smoke test and
clear the routing cache. Agent commands are only used for local hosts.

### Security

- `ENGINE_REGISTRY_SECRET` is git-crypt protected in
  `functions/config/engineRegistrySecret.json` and synced by
  `npm run setup:secrets`.
- Node secrets are per-host, hashed in Firestore, and never returned by the
  admin API.
- New nodes need one admin approval.
- Node commands are a fixed whitelist with a two-minute TTL.
- The agent runs as a dedicated user with Docker group access; the compose
  path is fixed.
- Log downloads are audited and retained for 30 days.

### Remaining work

- Previous-revision rollback and Cloud Run traffic controls.
- Settings surface for radio auto-publish/confidence/windows and routing
  timeout/cache.
- Diagnostic bundle packaging.
- Optional agent fallback for tile builds when the Cloud Run Job fails.
