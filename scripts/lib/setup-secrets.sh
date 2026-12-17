#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
JSON_FILE="$ROOT/functions/config/pushDeliverSecret.json"
ENV_FILE="$ROOT/functions/.env"
if [ ! -f "$JSON_FILE" ]; then
  echo "[setup:secrets] missing $JSON_FILE" >&2
  exit 1
fi
if ! python3 -c "import json; json.load(open('$JSON_FILE'))" 2>/dev/null; then
  echo "[setup:secrets] cannot read $JSON_FILE — git-crypt is likely locked" >&2
  echo "[setup:secrets] run: git-crypt unlock" >&2
  exit 1
fi
if [ ! -f "$ENV_FILE" ]; then
  echo "[setup:secrets] missing $ENV_FILE (copy functions/.env.example first)" >&2
  exit 1
fi
if ! git -C "$ROOT" check-ignore -q functions/.env; then
  echo "[setup:secrets] REFUSING: functions/.env is not gitignored" >&2
  exit 1
fi
python3 - "$JSON_FILE" "$ENV_FILE" <<'EOF'
import json, sys
json_path, env_path = sys.argv[1], sys.argv[2]
doc = json.load(open(json_path))
secret = doc.get("PUSH_DELIVER_SECRET", "")
assert isinstance(secret, str) and len(secret) == 64, "bad secret length"
lines = open(env_path).read().splitlines()
out, seen = [], False
for line in lines:
    if line.startswith("PUSH_DELIVER_SECRET="):
        if not seen:
            out.append("PUSH_DELIVER_SECRET=" + secret)
            seen = True
    else:
        out.append(line)
if not seen:
    out.append("PUSH_DELIVER_SECRET=" + secret)
open(env_path, "w").write("\n".join(out) + "\n")
EOF
echo "[setup:secrets] PUSH_DELIVER_SECRET synced into functions/.env (value not printed)"
for name in VALHALLA_URL FCM_ENABLED CLOUD_TASKS_ENABLED PUSH_DELIVER_URL DISPATCH_DELIVER_URL TASK_INVOKER_EMAIL TASK_QUEUE_LOCATION; do
  value="$(grep "^${name}=" "$ENV_FILE" | tail -n 1 | cut -d= -f2- || true)"
  if [ -z "$value" ]; then
    echo "[setup:secrets] note: $name is empty in functions/.env" >&2
  fi
done

SEPAY_JSON="$ROOT/functions/config/sepay.json"
if [ -f "$SEPAY_JSON" ]; then
  if ! python3 -c "import json; json.load(open('$SEPAY_JSON'))" 2>/dev/null; then
    echo "[setup:secrets] cannot read $SEPAY_JSON — git-crypt is likely locked" >&2
    exit 1
  fi
  python3 - "$SEPAY_JSON" "$ENV_FILE" <<'PYEOF'
import json, sys
json_path, env_path = sys.argv[1], sys.argv[2]
doc = json.load(open(json_path))
mapping = {
    "SEPAY_MERCHANT_ID": doc.get("merchantId", ""),
    "SEPAY_SECRET_KEY": doc.get("secret", ""),
    "SEPAY_ENV": doc.get("env", ""),
    "PAYMENT_BRIDGE_URL": doc.get("bridgeUrl", ""),
    "SEPAY_SUCCESS_URL": doc.get("successUrl", ""),
    "SEPAY_ERROR_URL": doc.get("errorUrl", ""),
    "SEPAY_CANCEL_URL": doc.get("cancelUrl", ""),
}
if not isinstance(mapping["SEPAY_MERCHANT_ID"], str) or not mapping["SEPAY_MERCHANT_ID"]:
    raise SystemExit("[setup:secrets] sepay.json merchantId is empty")
if not isinstance(mapping["SEPAY_SECRET_KEY"], str) or not mapping["SEPAY_SECRET_KEY"]:
    raise SystemExit("[setup:secrets] sepay.json secret is empty")
if mapping["SEPAY_ENV"] not in ("sandbox", "production"):
    raise SystemExit("[setup:secrets] sepay.json env must be sandbox or production")
lines = open(env_path).read().splitlines()
out, seen = [], set()
for line in lines:
    key = line.split("=", 1)[0]
    if key in mapping:
        if key not in seen:
            out.append(f"{key}={mapping[key]}")
            seen.add(key)
    else:
        out.append(line)
for key, value in mapping.items():
    if key not in seen:
        out.append(f"{key}={value}")
open(env_path, "w").write("\n".join(out) + "\n")
PYEOF
  echo "[setup:secrets] SePay config synced into functions/.env (values not printed)"
else
  echo "[setup:secrets] note: functions/config/sepay.json missing; SePay stays disabled" >&2
fi

if python3 - "$ROOT/functions/config/gemini.json" "$ROOT/functions/config/radioIngestSecret.json" "$ROOT/functions/config/engineRegistrySecret.json" "$ROOT/functions/config/maptiler.json" "$ENV_FILE" <<'PYEOF'
import json, os, sys
gemini_path, radio_path, engine_path, maptiler_path, env_path = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5]
mapping = {}
if os.path.exists(gemini_path):
    doc = json.load(open(gemini_path))
    key = doc.get("apiKey") or doc.get("api_key") or doc.get("key") or ""
    if isinstance(key, str) and key:
        mapping["GEMINI_API_KEY"] = key
    model = doc.get("model") or doc.get("geminiModel") or ""
    if isinstance(model, str) and model:
        mapping["GEMINI_MODEL"] = model
if os.path.exists(radio_path):
    doc = json.load(open(radio_path))
    secret = doc.get("secret") or doc.get("apiSecret") or ""
    if isinstance(secret, str) and secret:
        mapping["RADIO_INGEST_SECRET"] = secret
if os.path.exists(engine_path):
    doc = json.load(open(engine_path))
    secret = doc.get("secret") or doc.get("apiSecret") or ""
    if isinstance(secret, str) and secret:
        mapping["ENGINE_REGISTRY_SECRET"] = secret
if os.path.exists(maptiler_path):
    doc = json.load(open(maptiler_path))
    key = doc.get("apiKey") or doc.get("key") or ""
    if isinstance(key, str) and key:
        mapping["MAPTILER_KEY"] = key
if not mapping:
    print("[setup:secrets] note: Gemini/radio secrets are empty; radio publishing stays disabled")
    raise SystemExit(0)
lines = open(env_path).read().splitlines()
out, seen = [], set()
for line in lines:
    key = line.split("=", 1)[0]
    if key in mapping:
        if key not in seen:
            out.append(f"{key}={mapping[key]}")
            seen.add(key)
    else:
        out.append(line)
for key, value in mapping.items():
    if key not in seen:
        out.append(f"{key}={value}")
open(env_path, "w").write("\n".join(out) + "\n")
PYEOF
then
  echo "[setup:secrets] Gemini/MapTiler/radio/engine secrets synced into functions/.env (values not printed)"
else
  echo "[setup:secrets] cannot read Gemini/radio config — git-crypt is likely locked" >&2
  exit 1
fi

VALHALLA_ROUTING_JSON="$ROOT/functions/config/valhallaRouting.json"
if [ -f "$VALHALLA_ROUTING_JSON" ]; then
  if ! python3 - "$VALHALLA_ROUTING_JSON" "$ENV_FILE" <<'PYEOF'
import json, sys
json_path, env_path = sys.argv[1], sys.argv[2]
doc = json.load(open(json_path))
token = doc.get("token") or ""
if not isinstance(token, str) or len(token) < 32:
    raise SystemExit("[setup:secrets] valhallaRouting.json token is empty or too short")
lines = open(env_path).read().splitlines()
out, seen = [], False
for line in lines:
    if line.startswith("VALHALLA_AUTH_TOKEN="):
        if not seen:
            out.append("VALHALLA_AUTH_TOKEN=" + token)
            seen = True
    else:
        out.append(line)
if not seen:
    out.append("VALHALLA_AUTH_TOKEN=" + token)
open(env_path, "w").write("\n".join(out) + "\n")
PYEOF
  then
    echo "[setup:secrets] cannot read valhallaRouting.json - git-crypt is likely locked" >&2
    exit 1
  fi
  echo "[setup:secrets] VALHALLA_AUTH_TOKEN synced into functions/.env (value not printed)"
else
  echo "[setup:secrets] note: valhallaRouting.json missing; VALHALLA_AUTH_TOKEN stays empty" >&2
fi

ROUTING_TUI_JSON="$ROOT/functions/config/routingTui.json"
if [ -f "$ROUTING_TUI_JSON" ]; then
  if ! python3 - "$ROUTING_TUI_JSON" "$ENV_FILE" <<'PYEOF'
import json, sys
json_path, env_path = sys.argv[1], sys.argv[2]
doc = json.load(open(json_path))
secret = doc.get("secret") or ""
if not isinstance(secret, str) or len(secret) < 32:
    raise SystemExit("[setup:secrets] routingTui.json secret is empty or too short")
lines = open(env_path).read().splitlines()
out, seen = [], False
for line in lines:
    if line.startswith("ROUTING_TUI_SECRET="):
        if not seen:
            out.append("ROUTING_TUI_SECRET=" + secret)
            seen = True
    else:
        out.append(line)
if not seen:
    out.append("ROUTING_TUI_SECRET=" + secret)
open(env_path, "w").write("\n".join(out) + "\n")
PYEOF
  then
    echo "[setup:secrets] cannot read routingTui.json - git-crypt is likely locked" >&2
    exit 1
  fi
  echo "[setup:secrets] ROUTING_TUI_SECRET synced into functions/.env (value not printed)"
else
  echo "[setup:secrets] note: routingTui.json missing; ROUTING_TUI_SECRET stays empty" >&2
fi

TOLL_JSON="$ROOT/functions/config/toll.json"
if [ -f "$TOLL_JSON" ]; then
  set +e
  python3 - "$TOLL_JSON" "$ENV_FILE" <<'PYEOF'
import json, sys
json_path, env_path = sys.argv[1], sys.argv[2]
doc = json.load(open(json_path))
provider = doc.get("provider") or "vietmap"
vietmap = doc.get("vietmap") or {}
toll_tally = doc.get("tollTally") or {}
api_key = vietmap.get("apiKey") or ""
base_url = vietmap.get("baseUrl") or "https://maps.vietmap.vn"
toll_tally_key = toll_tally.get("apiKey") or ""
if not isinstance(api_key, str) or len(api_key) < 20:
    raise SystemExit(2)
if not isinstance(base_url, str) or not base_url.startswith("https://"):
    raise SystemExit("[setup:secrets] toll.json vietmap.baseUrl must be https")
if not isinstance(provider, str) or provider == "":
    raise SystemExit("[setup:secrets] toll.json provider is empty")
mapping = {
    "TOLL_PROVIDER": provider,
    "VIETMAP_API_KEY": api_key,
    "VIETMAP_BASE_URL": base_url,
}
if isinstance(toll_tally_key, str) and toll_tally_key:
    mapping["TOLLTALLY_API_KEY"] = toll_tally_key
lines = open(env_path).read().splitlines()
out, seen = [], set()
for line in lines:
    key = line.split("=", 1)[0]
    if key in mapping:
        if key not in seen:
            out.append(f"{key}={mapping[key]}")
            seen.add(key)
    else:
        out.append(line)
for key, value in mapping.items():
    if key not in seen:
        out.append(f"{key}={value}")
open(env_path, "w").write("\n".join(out) + "\n")
PYEOF
  status=$?
  set -e
  if [ "$status" -eq 2 ]; then
    echo "[setup:secrets] note: toll.json key is empty; toll pricing stays disabled" >&2
  elif [ "$status" -ne 0 ]; then
    echo "[setup:secrets] cannot read toll.json - git-crypt is likely locked" >&2
    exit 1
  else
    echo "[setup:secrets] Toll provider config synced into functions/.env (values not printed)"
  fi
else
  echo "[setup:secrets] note: toll.json missing; toll pricing stays disabled" >&2
fi
