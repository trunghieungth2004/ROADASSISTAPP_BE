# Radio alert webhooks

The radio health probe can POST a JSON alert to an external receiver when the
probe changes state. It is deliberately small: the host keeps the radio stack
running, and the webhook is only a notification path.

On the cloud VM the same health service runs under `/opt/radio`. A VM that is
powered off cannot send its own webhook, so host-down detection comes from the
node-agent heartbeat or a Cloud Monitoring uptime check. The local webhook
covers API and capture failures while the VM is running.

## When a webhook fires

`tools/healthcheck.py` records every probe in
`runtime/health/health.jsonl`. It sends a webhook only when:

- the first probe fails and there is no previous state;
- a previously healthy probe becomes degraded or failed;
- a degraded or failed probe recovers.

A repeated failure does not send another message on every five-minute run.
That keeps a long outage to one alert instead of one alert every five minutes.
A source that goes down while the API is still reachable produces a degraded
alert, so the webhook covers both the API and capture health. The probe also
degrades on music-gate staleness/device errors, publish queue age/new drops,
worker lag, fallback rate above threshold, resource/SD-write limits, and
capture restarts.

The alert is attempted after the health row is written. A webhook failure does
not fail the systemd service; the probe still exits successfully.

## Payload

```json
{
  "text": "radio health degraded",
  "ts": "2026-12-10T05:37:55.944779+00:00",
  "ok": false,
  "serviceOk": true,
  "status": 200,
  "latencyMs": 24,
  "error": "source down: voh3",
  "sourceErrors": [
    {
      "id": "voh3",
      "reason": "capture exited; retrying in 60s"
    }
  ],
  "bootId": "0c2d9753-313e-4cc2-ab63-62daac43aaa6",
  "seq": 823,
  "sources": [
    {
      "id": "voh3",
      "captureRunning": false,
      "windowState": "live",
      "offAirState": "live",
      "captureFailures": 14,
      "lastError": "capture exited; retrying in 60s",
      "lastSegmentAt": null
    },
    {
      "id": "vov91",
      "captureRunning": true,
      "windowState": "live",
      "offAirState": "live",
      "captureFailures": 0,
      "lastError": null,
      "lastSegmentAt": "2026-12-10T05:37:35.303621+00:00"
    }
  ]
}
```

Field meanings:

| Field | Meaning |
|---|---|
| `text` | `radio health failed`, `radio health degraded` or `radio health recovered` |
| `ts` | Probe timestamp in UTC |
| `ok` | Overall result: API reachable and every enabled live source capturing |
| `serviceOk` | Only the `GET /health` HTTP result |
| `status` | HTTP status from `GET /health`, `0` when the request failed |
| `latencyMs` | Probe latency in milliseconds |
| `error` | Semicolon-joined summary of all failed checks |
| `problems` | Structured list of failed checks with `kind` and `error` |
| `sourceErrors` | Enabled live sources that are not capturing, with a reason |
| `music`, `publishDrops`, `fallback`, `resources`, `coral`, `backup` | Compact check inputs and baseline counters |
| `bootId` | Host boot id, useful to distinguish a reboot from a stream failure |
| `seq` | Latest radio incident sequence reported by `/health` |
| `sources` | Per-source capture state, failure count, last error and last segment |

`radio health degraded` means the API is reachable but at least one enabled
source in its live window is not capturing. `radio health failed` means the
API itself did not answer. An off-hours, off-air or quiet source is not a
failure.

The payload does not include a signature or shared secret. Treat the webhook
URL as a secret and use HTTPS. If the receiver needs authentication, put it
behind a gateway that checks a header or token, or use a secret path segment.

## Configure the receiver

Edit the installed health service:

```bash
sudo systemctl edit radio-health.service
```

Add:

```ini
[Service]
Environment=RADIO_ALERT_WEBHOOK=https://your-receiver.example/radio
```

Reload and restart the timer:

```bash
sudo systemctl daemon-reload
sudo systemctl restart radio-health.timer
```

Verify the environment reached the service:

```bash
systemctl show radio-health.service -p Environment
```

Run the probe once instead of waiting:

```bash
sudo systemctl start radio-health.service
journalctl -u radio-health.service -n 20 --no-pager
```

The service output includes `stateChanged` and `alert`:

```json
{
  "ok": true,
  "stateChanged": false,
  "alert": null
}
```

`alert` is `http:<status>` when the receiver accepted the POST, `error:<text>`
when it did not, and `null` when no webhook was attempted.

## Receiver examples

A minimal Python receiver using only the standard library:

```python
from http.server import BaseHTTPRequestHandler, HTTPServer

class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        with open("/tmp/radio-alerts.jsonl", "ab") as handle:
            handle.write(body + b"\n")
        self.send_response(204)
        self.end_headers()

    def log_message(self, *args):
        pass

HTTPServer(("127.0.0.1", 9099), Handler).serve_forever()
```

A Slack incoming webhook accepts the `text` field directly. Discord expects a
`content` field, so use a small relay that maps `text` to `content`. Telegram
and most incident tools also need a relay that extracts `text` and formats the
remaining fields.

## Test locally

Start a receiver:

```bash
python3 /tmp/webhook_receiver.py
```

Send a failing probe to a temporary root so the real monitoring state is not
changed:

```bash
cd /home/archlinux/ROADASSISTAPP_BE/infra/radio
python3 tools/healthcheck.py \
  --root /tmp/radio-monitor-test \
  --url http://127.0.0.1:9/health \
  --webhook http://127.0.0.1:9099/alert
```

Then send a successful probe to produce the recovery alert:

```bash
python3 tools/healthcheck.py \
  --root /tmp/radio-monitor-test \
  --url http://127.0.0.1:8090/health \
  --webhook http://127.0.0.1:9099/alert
```

Expected result with a healthy radio stack:

```text
first  False  http:204
second True   http:204
webhook posts 2
radio health failed False 0 <urlopen error ...>
radio health recovered True 200 None
```

If the real stack has a source down, the second probe reports degraded instead
of recovered:

```text
second False  http:204
webhook posts 2
radio health degraded False 200 source down: voh3
```

Use the temporary `--root` path so the test does not replace the real
`runtime/health/latest.json`.

## Delivery behaviour

- Method: `POST`
- Content type: `application/json`
- Timeout: 10 seconds
- Retries: none
- Success: any HTTP 2xx response
- Failure: transport error, TLS error, timeout or non-2xx HTTP response
- Service impact: none; the probe records the result and exits successfully

Because there are no retries, a receiver outage can lose one state-change
alert. The next state change will try again. If every alert must survive,
place a durable queue between the probe and the final destination.

The probe also has no debounce. A source that flaps between two probes can
produce a degraded alert and a recovery alert for each transition. Use
receiver-side suppression for noisy sources, or increase the health timer
interval if the capture retry loop is flapping.

## Troubleshooting

| Symptom | Check |
|---|---|
| `alert` is `null` | no webhook configured, or the probe did not change state |
| `alert` is `error:...` | receiver URL, DNS, TLS certificate, firewall, or receiver status |
| No POST reaches the receiver | `systemctl show radio-health.service -p Environment`, then run the service manually |
| Alerts repeat every five minutes | receiver is not returning a 2xx response, or `latest.json` cannot be written |
| Recovery alert missing | previous probe was not a failure |
| Payload has `status: 0` | `/health` was unreachable, inspect `docker compose ps` and container logs |

The probe writes its own state to:
- `runtime/health/health.jsonl`
- `runtime/health/latest.json`
- `runtime/health/boots.jsonl`

Use `runtime/health/latest.json` when you need the last probe without waiting
for the next timer.
