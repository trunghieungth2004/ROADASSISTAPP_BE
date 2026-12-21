# 12V PWM fan control

The custom fan path controls a 12V 4-wire fan (NMB-MAT 1611RL-04W-B86,
40×40×28 mm, 0.75A) from the Pi 5 through a BC547 open-collector stage. It is
a standalone service in `infra/fan/`, deployed on the Pi at
`/home/archlinux/roadassist-fan`, independent of the radio Compose project
and of the official Pi 5 JST fan header.

## Wiring and Pi pins

```text
12V adapter + ── fuse (1–1.5A) ── fan red
12V adapter − ── star GND
fan black ────── star GND
fan blue ─────── BC547 collector
BC547 base ───── 1kΩ ── Pi pin 12 (GPIO18, PWM)
BC547 base ───── 10kΩ ── star GND
BC547 emitter ── star GND
fan white ──┬── 10kΩ ── Pi pin 1 (3.3V)
            └── 1kΩ ── Pi pin 16 (GPIO23, tach input)
Pi pin 6 (GND) ── star GND
Pi power ─────── separate 5V USB-C supply
```

| Header pin | BCM / function | Use |
|---:|---|---|
| 1 | 3.3V | 10kΩ tach pull-up only |
| 6 | GND | logic reference to star ground |
| 12 | GPIO18 / PWM0_CHAN2 | 1kΩ → BC547 base |
| 16 | GPIO23 | tach input ← 1kΩ ← white tach node |

- Verify BC547 TO-92 pinout (normally C-B-E with the flat face toward you,
  leads down).
- Do not connect blue or white directly to a Pi GPIO.
- Do not use the official Pi 5 JST fan connector for this 12V fan.
- Route the fan’s 0.75A power return directly to the adapter negative star
  point; only the single Pi pin 6 ground reference goes to the Pi.
- A 12V 2A adapter is preferred over the 1A unit.

## Pi 5 PWM setup

Enable hardware PWM on GPIO18 in `/boot/firmware/config.txt`:

```text
[all]
dtoverlay=pwm
```

Reboot and verify:

```bash
pinctrl get 18
```

It reports `GPIO18 = PWM0_CHAN2`. `/sys/class/pwm` then exposes the RP1 PWM0
controller. On the current Pi 5 kernel the device path is:

```text
/sys/devices/platform/axi/1000120000.pcie/1f00098000.pwm
```

Set `FAN_PWM_DEVICE_PATH` in `.env` if a different kernel exposes another
path, and update `pwm.device_name` in `config/fan-control.json` if needed.

Check the GPIO chip device:

```bash
ls /dev/gpiochip*
cat .env
```

Set `FAN_GPIOCHIP=/dev/gpiochip0` if it differs.

The BC547 inverts the PWM signal:

```text
gpio duty = 100% − fan duty
```

GPIO low / transistor off leaves the blue wire pulled high and runs the fan
at full speed. This is the fail-safe state when the Pi is off or the service
stops.

## Default curve and modes

The shipped `config/fan-control.json` uses step interpolation, zero
hysteresis and an off-below threshold:

```text
below 25°C    off (0% fan duty)
25–39.9°C     30% duty
40°C          40% duty
45°C          60% duty
50°C          70% duty
60°C          85% duty
70–75°C       100% duty
≥ 78°C        critical override / 100% duty
```

- `min_running_duty_percent` is 30 and applies to curve mode only.
- `off_below_c` is 25.
- `hysteresis_c` is 0; increase it if threshold hunting is observed.
- The service supports two runtime modes:
  - `curve`: follow the temperature curve above.
  - `fixed`: hold the exact `fixed_duty_percent` (default 40%; 0% is off),
    while still enforcing critical-temperature, temperature-sensor fault and
    tach-fail full speed overrides.

Runtime settings are stored in `/data/fan/settings.json`
(`runtime/fan/settings.json` on the host) and override the shipped
`config/fan-control.json` defaults. The API can reset overrides.

## Docker service and API

Generate a token (for example with `openssl rand -hex 24`) and set it as
`FAN_CONTROL_TOKEN` in `.env` before starting the service:

```bash
cd /home/archlinux/roadassist-fan
cp .env.example .env
docker compose build fan-control
docker compose up -d fan-control
```

The container has no host-network exposure except the loopback API:

```text
127.0.0.1:8095
```

API endpoints:

```text
GET  /status    current temp, duty, target, GPIO duty, RPM, mode, faults
GET  /config    active curve, mode, hysteresis, limits and device config
POST /mode      {"mode":"curve"} or {"mode":"fixed","fixed_duty_percent":40}
PUT  /curve     update curve / hysteresis / off_below_c / limits / mode
POST /curve     same as PUT for compatibility
POST /reset     remove runtime overrides and restore defaults
```

Set a nonempty `FAN_CONTROL_TOKEN` in `.env` to require
`X-Fan-Control-Token` on write endpoints; when it is empty, any local process
that can reach the loopback port can change settings. Export the same token in
the shell that starts `fantop/pi-tui.sh`. The API is bound to localhost on the
host; use SSH tunnels for remote access.

The service validates finite numbers, monotonic curve temperatures in
-50–150°C, hysteresis in 0–100°C, duty ranges (0–100), mode values and
settings keys before persisting. Invalid updates (including NaN/Infinity)
return `400` and do not change live settings.

## Status and operation

Status is updated every poll second at:

```text
/home/archlinux/roadassist-fan/runtime/fan/status.json
```

Fields include `ok`, `mode` (`hardware`/`fake`), `controlMode`
(`curve`/`fixed`), `fixedDutyPercent`, `tempC`, `fanDutyPercent`,
`targetDutyPercent`, `gpioDutyPercent`, `rpm`, `piFan` (`rpm` and `pwm` from
the official `pwmfan` hwmon), fault flags and `error`. The fan container
mounts `/sys/devices/platform/cooling_fan` read-only; override the hwmon root
with `FAN_PI_FAN_HWMON_DIR` if the kernel path differs. The Compose
healthcheck requires fresh status (`<15s`), `ok:true` in the status file and a
reachable API reporting `ok:true`.

Tach faults force 100% fan duty and clear automatically after tach pulses
return continuously for `stall_grace_seconds` (5s). The startup tach test
begins after PWM and tach hardware are opened and counts pulses from the
post-open baseline.

```bash
cd /home/archlinux/roadassist-fan
docker compose logs -f fan-control
cat runtime/fan/status.json
curl -sS http://127.0.0.1:8095/status
curl -sS http://127.0.0.1:8095/config
docker compose stop fan-control
```

Stopping the container with SIGTERM drives the safe full-speed state before
exit. An abrupt kill (SIGKILL/OOM) leaves the PWM at its last commanded duty
until the container restarts and runs the startup full-speed test.

## fantop TUI

`fantop` is the shared-theme fan dashboard in
`/home/archlinux/roadassist-fan/fantop` or `infra/fan/fantop/`:

```bash
cd /home/archlinux/roadassist-fan/fantop
./pi-tui.sh
```

The wrapper tunnels Pi `127.0.0.1:8095` to local `18094`. Direct on the Pi:

```bash
./run --url http://127.0.0.1:8095
./run --url http://127.0.0.1:8095 --once
```

Keys:

```text
m            toggle curve / fixed mode
e / enter    edit selected curve point or fixed speed
a            add curve point
d            delete selected curve point
+ / -        adjust fixed speed or selected point duty
h            edit hysteresis / off-below / min / ramp / critical
x            reset runtime settings to defaults
r            refresh now
?            help
q            quit
```

Curve edits validate duplicates/ranges via the API; errors stay in the TUI.
Toggle `m` to fixed mode to run a chosen fixed speed; safety overrides still
force 100% on critical temperature or sensor/tach faults. The status is
grouped as `12v fan ...`, `pi fan ... firmware` and `temp ...`; the official
Pi fan is read-only.

## Radio and routing TUIs

Both `radiotop` and `routetop` show grouped fans and system metrics in their
**PI RESOURCES** card:

```text
 PI RESOURCES
 cpu     29.2%  load 0.49/0.65/0.53
 ram     1.3/7.9 GB (17%)  disk 28%
 temp    39.1C  throttle ok
 12v fan 40%  5.8k rpm  curve
 pi fan  pwm 224 (88%)  8.0k rpm
 uptime  0.4h  Pi 5 Model B Rev 1.1
```

The custom 12V fan is fetched separately from the fan API; if unavailable the
card shows `12v fan unavailable`/`12v fan not configured` without breaking the
rest of the TUI. The official Pi 5 fan line is read-only telemetry from the
host health payload's `pwmfan` hwmon reading and shows `pi fan n/a` on Pi
when missing. `radiotop` omits the `uptime` value inside the card because its
header already shows it; `routetop` keeps it. Fan/model/error lines sit below
the core metric rows, and cards stack vertically on narrow terminals.

- `radiotop` has three cards:
  - **PI RESOURCES**: CPU, load, RAM, disk, temperature, 12V fan, official
    Pi fan, throttle and model only
  - **RADIO SERVICE**: radio process RSS/threads, worker queue, publish queue
    and music-gate state
  - **CORAL TPU**: Coral hardware status, device, model, latency, runs and
    errors only
- `routetop` has:
  - **PI RESOURCES**: the same Pi hardware, both fan lines, uptime and model
  - **VALHALLA / CADDY / TILES**: routing engine telemetry

SSH tunnel ports used by the wrappers:

```text
radiotop/pi-tui.sh   18090 -> radio 8090
                     18092 -> fan 8095
routetop/pi-tui.sh   18002 -> Valhalla 8002
                     18091 -> radio 8090
                     18093 -> fan 8095
fantop/pi-tui.sh     18094 -> fan 8095
mastertop/pi-tui.sh  18095 -> radio 8090, 18096 -> Valhalla 8002, 18097 -> fan 8095
```

`infra/mastertop/pi-tui.sh` runs the combined Radio/Routing/Fan/Watch-tiles
dashboard over one SSH tunnel with shared `--tz-offset`, `--ssh-host`/`--ssh-key`,
and `--fan-url` options. Each tab focuses its primary table so `Enter` opens
details or the fan curve-point editor; Watch tiles includes a Pi resources
card with the same fan telemetry, and tabs show only compact numeric prefixes
plus status badges. See `infra/mastertop/README.md`.

Override with `RADIO_FAN_TUI_PORT`, `ROUTING_FAN_TUI_PORT` or
`FAN_TUI_PORT`. The TUI `--fan-url` flags override the endpoints directly.

## Install and hardware verification

1. Finish wiring and check continuity: `+12V` must not short to ground,
   3.3V, blue or white.
2. Verify `pinctrl get 18` reports `PWM0_CHAN2` and the RP1 PWM0 device path
   and `/dev/gpiochip*` exist.
3. Build the arm64 image on the Pi and run a fake-mode smoke test.
4. Start `fan-control`; startup runs full speed briefly for the tach test,
   then follows the curve.
5. Verify `GET /status` reports `ok:true`, expected duty and RPM.
6. Test `POST /mode` fixed speed, then return to `curve` and verify the 40°C /
   25°C curve behavior.
7. Stop the container and confirm full-speed fail-safe.
8. Edit a curve point through `fantop`; verify persistence in
   `runtime/fan/settings.json` and reset via `x`.

## Firmware fan curve

`setup.sh -fan` / `tools/pi_fan_curve.sh` modifies the Pi 5 firmware curve
for the official four-pin JST fan header. It does not control this 12V fan.
If no official fan is connected, set `RADIO_FAN_CURVE=off` to skip that
firmware change; otherwise it is independent of the standalone `fan-control`
service.
