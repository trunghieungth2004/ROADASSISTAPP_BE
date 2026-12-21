# Control plane

Admin management for the routing engine and the radio pipeline. The registry
is hosting-agnostic: Cloud Run engines use the GCP adapter, local engines use
the node agent.

### Current scope

- Routing: Valhalla on the Pi behind Tailscale Funnel and the Pi gateway Caddy.
- Radio: Docker Compose on the Pi (production) or an on-demand offline lab.
- The Pi node agent manages radio and routing commands.

### Records

`engine_nodes`:

```json
{
  "id": "node-dev",
  "label": "Dev radio host",
  "hosting": "LOCAL_DEV",
  "status": "ONLINE",
  "agentVersion": "0.1.0",
  "capabilities": ["RADIO"],
  "metrics": {"load1": 0.4, "memory": {}, "disk": {}, "temperatureC": null},
  "approvedAt": "...",
  "approvedBy": "<admin uid>",
  "lastHeartbeat": "..."
}
```

`engines`:

```json
{
  "id": "radio-dev",
  "kind": "RADIO",
  "hosting": "LOCAL_DEV",
  "control": "AGENT",
  "nodeId": "node-dev",
  "status": "ONLINE",
  "model": "zipformer-vi-70k-int8"
}
```

```json
{
  "id": "routing-cloud",
  "kind": "ROUTING",
  "hosting": "CLOUD_RUN",
  "control": "GCP",
  "service": "valhalla",
  "region": "asia-southeast1",
  "url": "https://...",
  "image": "...",
  "version": "..."
}
```

### Registration

#### Cloud Run

`infra/valhalla/setup.sh` writes
`functions/.engine-registry/routing-cloud.json` after the smoke test and tries
`POST /engines/register` directly. If the endpoint is unavailable, the
manifest stays. `scripts/deploy.sh` has an `engines` step after functions that
replays every pending manifest and deletes successful ones.

This handles first deploy ordering:

```text
engine → push → storage → functions → engines → radio → indexes → seeds
```

`scripts/deploy.sh --only engines` retries pending registrations.

#### Local node

The agent calls `POST /nodes/register` with a 64-character secret. A new node
starts `PENDING`; commands are refused until an admin approves it in the
Engines panel. Re-registration with the same node ID and secret is accepted
after approval.

The node secret is stored in `/etc/roadassist-agent.env`, mode 600.

### Agent

`infra/node-agent/agent.py` runs as a system service:

```text
[Service]
User=roadassist-agent
SupplementaryGroups=docker
```

The agent polls commands every `POLL_SECONDS` (default 10), reads compact
radio metrics from `/health/summary` with control `/sources` fallback, emits
structured rate-limited error/backoff logs, and caches recently completed
command results before resending so a result-delivery failure does not execute
a command twice. Pi setup defaults node/engine IDs to node-level
`node-pi`/`radio-pi`; older source-suffixed IDs remain valid aliases.

Install from the compose directory:

```bash
sudo BACKEND_URL=https://api-pgjgmzblba-as.a.run.app \
  NODE_ID=node-dev \
  NODE_LABEL="Local radio host" \
  NODE_HOSTING=LOCAL_DEV \
  COMPOSE_DIR=/home/archlinux/ROADASSISTAPP_BE/infra/radio \
  RADIO_ENGINE_ID=radio-dev \
  RADIO_SERVICE=radio \
  RADIO_MODEL=zipformer-vi-70k-int8 \
  ENABLE_VALHALLA=1 \
  VALHALLA_ENGINE_ID=routing-pi \
  bash /home/archlinux/ROADASSISTAPP_BE/infra/node-agent/install.sh
```

The installer creates the dedicated user, generates a secret when absent,
writes the systemd unit, adds the Docker group and starts the service. It
keeps `runtime/` and `models/` owned by the invoking user (or `RADIO_UID` /
`RADIO_GID`) so the radio container can still write its SQLite queue; the
agent only needs read access to the compose file and `.env`.

Re-running the installer reuses `NODE_ID`, `NODE_SECRET` and the other
settings from `/etc/roadassist-agent.env` unless they are passed explicitly,
so an approved node is not re-registered with a new secret.

Fixed command whitelist:

```text
RADIO_STATUS
RADIO_START
RADIO_STOP
RADIO_RESTART
RADIO_PAUSE_PUBLISH
RADIO_RESUME_PUBLISH
RADIO_LOGS
RADIO_DIAGNOSTICS
RADIO_TEST_TRANSCRIBE
RADIO_TEST_PROCESS
RADIO_SOURCES_STATUS
RADIO_SOURCE_SET
VALHALLA_STATUS
VALHALLA_RESTART
VALHALLA_SYNC
VALHALLA_SMOKE
VALHALLA_LOGS
NODE_DIAGNOSTICS
```

No arbitrary shell. Commands expire after two minutes.

Pause/resume uses `runtime/pause_publish`; the radio publisher writes a
`paused` dry-run decision while the file exists.

Test audio comes from a short-lived Storage signed URL; the agent writes it
under `runtime/uploads`, runs the radio CLI, deletes the local file and
returns the JSON result.

### Logs

Local logs are fetched with:

```text
docker compose logs --no-color --tail=N --since=...
```

Known secret values are masked. The result is stored in `engine_logs` with a
30-day `expiresAt`; admins can download it from the Engines panel. Every
download is audited.

Pi routing logs come through the node agent and Cloud Run logs use Cloud
Logging; the same admin viewer displays and downloads them. Pi restart and
tile sync are queued as `VALHALLA_RESTART` and `VALHALLA_SYNC`. Tile build
refresh still runs the Cloud Run job; use `/admin/engines/routing/sync` to make
the Pi pull the current manifest immediately. Smoke tests and cache clear
remain available.

### Admin API

```text
POST /admin/engines/overview
POST /admin/engines/nodes/approve
POST /admin/engines/nodes/revoke
POST /admin/engines/command
POST /admin/engines/commands
POST /admin/engines/logs
POST /admin/engines/logs/download
POST /admin/engines/logs/list
POST /admin/engines/routing/refresh
POST /admin/engines/routing/logs
POST /admin/engines/routing/restart
POST /admin/engines/routing/sync
POST /admin/engines/routing/smoke
POST /admin/engines/routing/cache/clear
```

Node-agent API:

```text
POST /nodes/register
POST /nodes/deregister
POST /nodes/heartbeat
POST /nodes/commands/next
POST /nodes/commands/result
```

Engine registration:

```text
POST /engines/register
POST /engines/deregister
X-Engine-Secret: ENGINE_REGISTRY_SECRET
```

### Teardown

- `infra/valhalla/remove.sh` deletes the local container, Cloud Run service,
  refresh job and scheduler, Artifact Registry images, the `VALHALLA_URL`
  line and any pending `functions/.engine-registry/<id>.json` manifest. It
  deregisters the engine record and keeps the tiles bucket unless
  `VALHALLA_TILES_PURGE=on`.
- `infra/node-agent/uninstall.sh` stops the service, deregisters the node
  with its stored secret, and removes the unit, environment file and agent
  directory. `REMOVE_USER=on` also removes the service user.
- `infra/radio/setup.sh -remove` uninstalls the monitoring timers and node
  agent, then stops the Compose stack and removes the radio image. Runtime,
  models, `.env` and `config/radio.json` are kept unless `RADIO_PURGE=on`.
  `-remove-cloud` deletes the cloud VM and optionally the data disk.
- Expired `engine_logs` rows are deleted by the `sweepData` scheduled
  function, so the 30-day retention is enforced in storage as well as at
  read time.
