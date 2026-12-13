#!/usr/bin/env bash
set -euo pipefail

STATE_DIR=/var/lib/roadassist
STATE_FILE="$STATE_DIR/setup-state"
CONFIG=/boot/firmware/config.txt
START_MARKER="# roadassist-fan-start"
END_MARKER="# roadassist-fan-end"

fail() {
  echo "[pi-fan] $*" >&2
  exit 1
}

require_root() {
  [ "$(id -u)" -eq 0 ] || fail "run as root"
}

state_get() {
  local key="$1"
  [ -f "$STATE_FILE" ] || return 0
  sed -n "s/^${key}=//p" "$STATE_FILE" | tail -n 1
}

state_set() {
  local key="$1"
  local value="$2"
  local tmp
  mkdir -p "$STATE_DIR"
  chmod 700 "$STATE_DIR"
  tmp="$(mktemp)"
  if [ -f "$STATE_FILE" ]; then
    grep -v "^${key}=" "$STATE_FILE" > "$tmp" || true
  fi
  printf '%s=%s\n' "$key" "$value" >> "$tmp"
  install -m 600 "$tmp" "$STATE_FILE"
  rm -f "$tmp"
}

require_pi5() {
  local model
  model="$(tr '\0' '\n' </proc/device-tree/model 2>/dev/null || true)"
  case "$model" in
    *"Raspberry Pi 5"*) ;;
    *) fail "Raspberry Pi 5 required: $model" ;;
  esac
}

apply_curve() {
  local backup
  require_root
  require_pi5
  [ -f "$CONFIG" ] || fail "missing $CONFIG"
  if grep -qx "$START_MARKER" "$CONFIG"; then
    echo "[pi-fan] curve already present"
    return 0
  fi
  backup="$(state_get FAN_BACKUP)"
  if [ -z "$backup" ] || [ ! -f "$backup" ]; then
    backup="${CONFIG}.roadassist.$(date -u +%Y%m%dT%H%M%SZ).bak"
    cp -a "$CONFIG" "$backup"
    state_set FAN_BACKUP "$backup"
  fi
  if [ -n "$(tail -c 1 "$CONFIG" 2>/dev/null || true)" ]; then
    printf '\n' >> "$CONFIG"
  fi
  cat >> "$CONFIG" <<'EOF'
# roadassist-fan-start
[pi5]
dtparam=fan_temp0=0
dtparam=fan_temp0_hyst=0
dtparam=fan_temp0_speed=128
dtparam=fan_temp1=35000
dtparam=fan_temp1_hyst=3000
dtparam=fan_temp1_speed=192
dtparam=fan_temp2=38000
dtparam=fan_temp2_hyst=3000
dtparam=fan_temp2_speed=224
dtparam=fan_temp3=40000
dtparam=fan_temp3_hyst=3000
dtparam=fan_temp3_speed=255
# roadassist-fan-end
EOF
  state_set FAN_APPLIED 1
  echo "[pi-fan] applied; reboot required"
}

revert_curve() {
  local backup
  require_root
  [ -f "$CONFIG" ] || fail "missing $CONFIG"
  backup="$(state_get FAN_BACKUP)"
  if grep -qx "$START_MARKER" "$CONFIG"; then
    sed -i "/^# roadassist-fan-start$/,/^# roadassist-fan-end$/d" "$CONFIG"
    echo "[pi-fan] removed curve"
  elif [ -n "$backup" ] && [ -f "$backup" ]; then
    cp -a "$backup" "$CONFIG"
    echo "[pi-fan] restored backup"
  else
    echo "[pi-fan] no curve found"
  fi
  state_set FAN_APPLIED 0
  if [ -n "$backup" ] && [ -f "$backup" ]; then
    rm -f "$backup"
  fi
  state_set FAN_BACKUP ""
  echo "[pi-fan] reboot required"
}

verify_curve() {
  local hz
  local h
  local model
  model="$(tr '\0' '\n' </proc/device-tree/model 2>/dev/null || true)"
  printf '[pi-fan] model=%s\n' "$model"
  for hz in /sys/class/thermal/thermal_zone0/trip_point_*_temp; do
    [ -f "$hz" ] || continue
    printf '[pi-fan] %s=%s\n' "$(basename "$hz")" "$(cat "$hz")"
  done
  for h in /sys/class/hwmon/hwmon*; do
    [ -f "$h/name" ] || continue
    if [ "$(cat "$h/name")" = "pwmfan" ]; then
      printf '[pi-fan] pwm=%s fan=%s\n' "$(cat "$h/pwm1" 2>/dev/null || true)" "$(cat "$h/fan1_input" 2>/dev/null || true)"
    fi
  done
  if [ -f /sys/class/thermal/cooling_device0/cur_state ]; then
    printf '[pi-fan] state=%s\n' "$(cat /sys/class/thermal/cooling_device0/cur_state)"
  fi
  if command -v vcgencmd >/dev/null 2>&1; then
    vcgencmd measure_temp
    vcgencmd get_throttled
  fi
}

case "${1:-}" in
  apply)
    apply_curve
    ;;
  revert)
    revert_curve
    ;;
  verify)
    verify_curve
    ;;
  *)
    echo "usage: $(basename "$0") apply|revert|verify" >&2
    exit 1
    ;;
esac
