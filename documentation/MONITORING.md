# Radio monitoring

The radio monitor runs on the host, outside the container, so it can tell the
difference between a stream failure and the host being powered off.

## What runs

| Unit | Schedule | Output |
|---|---|---|
| `radio-health.timer` | every 5 minutes after boot | `runtime/health/health.jsonl`, `runtime/health/latest.json`, `runtime/health/boots.jsonl` |
| `radio-coverage.timer` | daily at 06:10 | `runtime/audit/coverage-daily.json` |
| `radio-audit.timer` | daily at 06:15 | `runtime/audit/latest.json`, served by `GET /audit` |

The health probe calls `http://127.0.0.1:8090/health`. The coverage report
reads `config/sources.json` and the transcript JSONL files. The audit report
reads the projection database and the coverage report.

## Install

`radio/setup.sh` installs monitoring automatically after the stack is healthy
and the node agent is installed. Disable it with `RADIO_MONITORING=off`.

```bash
RADIO_MONITORING=on bash setup.sh -ll
RADIO_MONITORING=on bash setup.sh -lc
RADIO_MONITORING=on bash setup.sh -cc
```

Manual install:

```bash
cd /home/archlinux/ROADASSISTAPP_BE/infra/radio
sudo tools/install_monitoring.sh --root "$PWD" --user "$USER" --port 8090
systemctl list-timers 'radio-*'
```

A healthy install lists three timers:

```text
radio-health.timer     every 5 minutes
radio-coverage.timer   daily 06:10
radio-audit.timer      daily 06:15
```

The health service should exit with status 0 and print a JSON row containing
`"ok": true` and both sources. The coverage and audit services are oneshot
daily jobs; run their commands manually if you do not want to wait for the
timer.

The installer templates the units for:

```text
repository  --root
service user --user
radio port   --port
```

For the cloud VM the setup passes:

```text
--root /opt/radio --user root --port 8090
```

The timer files themselves live in `deploy/` and need no manual editing.

## Run once without waiting

```bash
cd /home/archlinux/ROADASSISTAPP_BE/infra/radio
python3 tools/healthcheck.py --root "$PWD"
python3 tools/coverage.py --root "$PWD" --days 2 --gap-minutes 5
python3 tools/audit_daily.py --root "$PWD" --days 2
```

`healthcheck.py` prints one JSON row. `ok` means both the API answered and
every enabled source in a live window is capturing. `serviceOk` separately
tracks only the HTTP response, and `sourceErrors` lists a failed source.
`coverage.py` and `audit_daily.py` print a text summary unless `--json` is
used.

## Check status and logs

```bash
systemctl status radio-health.timer radio-coverage.timer radio-audit.timer
journalctl -u radio-health.service -n 50 --no-pager
journalctl -u radio-coverage.service -n 50 --no-pager
journalctl -u radio-audit.service -n 50 --no-pager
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

Coverage percentages are minute buckets with at least one transcript divided
by scheduled minutes. They are descriptive, not a service-level objective.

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
`bootId`, `seq` and the per-source capture state. Alerts fire on the transition
between healthy and unhealthy, not on every five-minute probe.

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
sudo systemctl disable --now radio-health.timer radio-coverage.timer radio-audit.timer
```

Remove the units:

```bash
sudo tools/install_monitoring.sh --uninstall
```

Remove the installed units:

```bash
sudo systemctl disable --now radio-health.timer radio-coverage.timer radio-audit.timer
sudo rm /etc/systemd/system/radio-health.service
sudo rm /etc/systemd/system/radio-health.timer
sudo rm /etc/systemd/system/radio-coverage.service
sudo rm /etc/systemd/system/radio-coverage.timer
sudo rm /etc/systemd/system/radio-audit.service
sudo rm /etc/systemd/system/radio-audit.timer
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
| audit shows fallback incidents | check `/health` provider counters and backend Gemini/Cloudflare logs |
| source alert never arrives | webhook is transition-only; check `latest.json` and configure the webhook before the next failure |
| audit shows `precisionNone` | inspect `runtime/audit/latest.json` and apply a `--keep --precision` override |
| no reports after install | `systemctl list-timers 'radio-*'`, then run each service once manually |
