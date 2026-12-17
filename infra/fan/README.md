# fan

Standalone Pi 5 12V PWM fan controller.

```bash
cp .env.example .env
docker compose build
docker compose up -d
docker compose logs -f fan-control
cat runtime/fan/status.json
```

API listens on `127.0.0.1:8095` (`/status`, `/config`, `/mode`, `/curve`,
`/reset`). The `fantop` TUI is under `fantop/`; local wrapper:

```bash
cd fantop && ./pi-tui.sh
```

See [12V PWM Fan Control](../../documentation/operations/FAN.md) for wiring,
Pi pins, PWM setup, modes, API, verification and tuning.
