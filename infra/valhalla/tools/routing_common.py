import json
import os
import socket
import subprocess
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO_ROOT = os.path.dirname(os.path.dirname(ROOT))
_GETADDRINFO = socket.getaddrinfo


def _ipv4_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    results = _GETADDRINFO(host, port, family, type, proto, flags)
    return [item for item in results if item[0] == socket.AF_INET]


socket.getaddrinfo = _ipv4_getaddrinfo


def read_env_value(name: str, path: str | None = None) -> str:
    value = os.getenv(name, "").strip()
    if value:
        return value
    target = path or os.path.join(REPO_ROOT, "functions", ".env")
    try:
        with open(target, encoding="utf-8") as handle:
            for line in handle:
                if line.startswith(f"{name}="):
                    return line.split("=", 1)[1].strip()
    except OSError:
        pass
    return ""


def valhalla_url() -> str:
    return read_env_value("VALHALLA_URL").rstrip("/")


def valhalla_auth_token() -> str:
    return read_env_value("VALHALLA_AUTH_TOKEN")


def project() -> str:
    return (
        os.getenv("GCLOUD_PROJECT", "").strip()
        or read_env_value("GCLOUD_PROJECT")
        or "roadassistapp-c2e37"
    )


def region() -> str:
    return os.getenv("FUNCTION_REGION", "asia-southeast1")


def service() -> str:
    return os.getenv("VALHALLA_SERVICE", "valhalla")


def request(
    url: str,
    method: str = "GET",
    body: dict | None = None,
    timeout: float = 15,
    headers: dict[str, str] | None = None,
    auth: bool = False,
) -> dict:
    data = None
    request_headers = dict(headers or {})
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        request_headers["Content-Type"] = "application/json"
    if auth:
        token = valhalla_auth_token()
        if token:
            request_headers.setdefault("Authorization", f"Bearer {token}")
    started = time.monotonic()
    try:
        req = urllib.request.Request(
            url,
            data=data,
            headers=request_headers,
            method=method,
        )
        with urllib.request.urlopen(req, timeout=timeout) as response:
            raw = response.read().decode("utf-8")
            status = response.status
    except urllib.error.HTTPError as error:
        raw = error.read().decode("utf-8", errors="replace")
        status = error.code
    except (urllib.error.URLError, OSError) as error:
        return {
            "statusCode": 0,
            "latencyMs": round((time.monotonic() - started) * 1000),
            "body": {},
            "error": str(error),
        }
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        payload = {"raw": raw[:500]}
    return {
        "statusCode": status,
        "latencyMs": round((time.monotonic() - started) * 1000),
        "body": payload,
        "error": None,
    }


def recent_routes(
    api_url: str,
    secret: str,
    timeout: float = 10,
) -> dict:
    if not api_url or not secret:
        return {
            "statusCode": 0,
            "body": {},
            "routes": [],
            "error": "routing API URL or TUI secret is not configured",
        }
    target = api_url.rstrip("/") + "/internal/routing/routes"
    result = request(
        target,
        method="POST",
        body={},
        timeout=timeout,
        headers={"X-Routing-TUI-Secret": secret},
    )
    body = result.get("body") if isinstance(result.get("body"), dict) else {}
    data = body.get("data") if isinstance(body.get("data"), dict) else {}
    raw = data.get("routes") if isinstance(data.get("routes"), list) else []
    routes = [route for route in raw if isinstance(route, dict)]
    status = result.get("statusCode")
    error = result.get("error")
    if status != 200 and not error:
        error = str(body.get("message") or f"HTTP {status}")
    return {
        "statusCode": status,
        "latencyMs": result.get("latencyMs"),
        "routes": routes,
        "error": error,
    }


def status(base: str | None = None, timeout: float = 15) -> dict:
    target = (base or valhalla_url()).rstrip("/")
    if not target:
        return {
            "statusCode": 0,
            "latencyMs": 0,
            "body": {},
            "error": "VALHALLA_URL is empty",
        }
    return request(f"{target}/status", timeout=timeout, auth=True)


def smoke(base: str | None = None, timeout: float = 20) -> dict:
    target = (base or valhalla_url()).rstrip("/")
    if not target:
        return {
            "statusCode": 0,
            "latencyMs": 0,
            "body": {},
            "error": "VALHALLA_URL is empty",
        }
    return request(
        f"{target}/route",
        method="POST",
        body={
            "locations": [
                {"lat": 10.7626, "lon": 106.6602},
                {"lat": 10.7758, "lon": 106.7019},
            ],
            "costing": "motor_scooter",
        },
        timeout=timeout,
        auth=True,
    )


def host_health(url: str, timeout: float = 5) -> dict:
    target = (url or "").rstrip("/")
    if not target:
        return {"statusCode": 0, "body": {}, "error": "host URL is empty"}
    return request(target, timeout=timeout)


def container_name(service: str) -> str:
    name = service.strip().lower()
    if name == "caddy":
        return "roadassist-pi-gateway-caddy-1"
    return "roadassist-radio-valhalla-1"


def container_logs(
    service: str = "valhalla",
    lines: int = 80,
    ssh_host: str = "",
    ssh_key: str = "",
) -> dict:
    name = container_name(service)
    remote = ["docker", "logs", "--tail", str(max(1, lines)), name]
    command = remote
    if ssh_host:
        command = [
            "ssh",
            "-i",
            os.path.expanduser(ssh_key or "~/.ssh/roadassist_pi"),
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=10",
            ssh_host,
            " ".join(remote),
        ]
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError) as error:
        return {"text": "", "error": str(error)}
    text = (completed.stdout or "") + (completed.stderr or "")
    if completed.returncode != 0 and not text:
        return {"text": "", "error": f"exit {completed.returncode}"}
    return {"text": text.strip(), "service": service, "lines": lines}


def cloud_run() -> dict:
    command = [
        "gcloud",
        "run",
        "services",
        "describe",
        service(),
        "--region",
        region(),
        "--project",
        project(),
        "--format=json",
    ]
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        return {"available": False, "error": str(error)}
    if result.returncode != 0:
        return {
            "available": False,
            "error": (result.stderr or result.stdout).strip()[:300],
        }
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        return {"available": False, "error": str(error)}
    template = payload.get("template", {}).get("metadata", {})
    containers = payload.get("template", {}).get("containers", [])
    image = None
    if containers and isinstance(containers[0], dict):
        image = containers[0].get("image")
    return {
        "available": True,
        "url": payload.get("status", {}).get("url"),
        "revision": template.get("name"),
        "image": image,
        "minInstances": payload.get("template", {}).get("scaling", {}).get(
            "minInstanceCount",
        ),
        "maxInstances": payload.get("template", {}).get("scaling", {}).get(
            "maxInstanceCount",
        ),
        "lastModifier": payload.get("metadata", {}).get("lastModifier"),
    }


def cloud_logs(lines: int = 80) -> dict:
    command = [
        "gcloud",
        "logging",
        "read",
        (
            'resource.type="cloud_run_revision" AND '
            f'resource.labels.service_name="{service()}"'
        ),
        "--project",
        project(),
        "--limit",
        str(max(1, min(lines, 500))),
        "--format=value(timestamp,severity,textPayload)",
        "--freshness=1d",
    ]
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        return {"available": False, "text": "", "error": str(error)}
    if result.returncode != 0:
        return {
            "available": False,
            "text": "",
            "error": (result.stderr or result.stdout).strip()[:500],
        }
    return {"available": True, "text": result.stdout, "error": None}


REMOTE_PROBE_SCRIPT = r'''
import json
import os
import subprocess
from datetime import datetime, timezone, timedelta

def run(args):
    return subprocess.run(
        args,
        capture_output=True,
        text=True,
        timeout=10,
    )

def parse_ts(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment

def percentile(values, share):
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, int(round((len(ordered) - 1) * share)))
    return ordered[index]

data = {"containers": {}, "tiles": {}, "health": {}}
stats = {}
try:
    result = run([
        "docker",
        "stats",
        "--no-stream",
        "--format",
        "{{.Name}}|{{.MemUsage}}|{{.CPUPerc}}",
        "roadassist-radio-valhalla-1",
        "roadassist-pi-gateway-caddy-1",
    ])
    for line in result.stdout.splitlines():
        parts = line.split("|", 2)
        if len(parts) == 3:
            stats[parts[0]] = {
                "memoryUsage": parts[1].strip(),
                "cpuPercent": parts[2].strip(),
            }
except Exception:
    pass

names = (
    ("valhalla", "roadassist-radio-valhalla-1"),
    ("caddy", "roadassist-pi-gateway-caddy-1"),
)
for key, name in names:
    entry = {"name": name}
    try:
        result = run([
            "docker",
            "inspect",
            "--format",
            "{{json .State}}|{{json .HostConfig.Memory}}|{{.RestartCount}}|{{json .HostConfig.NanoCpus}}|{{json .Config.Healthcheck}}",
            name,
        ])
        if result.returncode == 0 and result.stdout.strip():
            state_text, memory, restarts, cpus, healthcheck = (
                result.stdout.strip().split("|", 4)
            )
            state = json.loads(state_text)
            health = state.get("Health") or {}
            entry.update({
                "status": state.get("Status"),
                "startedAt": state.get("StartedAt"),
                "restartCount": int(restarts or 0),
                "memoryLimitBytes": int(memory) if memory.isdigit() else None,
                "nanoCpus": int(cpus) if cpus.isdigit() else None,
                "health": health.get("Status"),
                "hasHealthcheck": healthcheck not in ("null", "", "None"),
            })
    except Exception as error:
        entry["error"] = str(error)[:200]
    entry.update(stats.get(name, {}))
    data["containers"][key] = entry

try:
    base = os.path.expanduser("~/roadassist-radio/runtime/valhalla")
    state_path = os.path.join(base, "state.json")
    state = {}
    try:
        with open(state_path, encoding="utf-8") as handle:
            state = json.load(handle)
    except (OSError, ValueError):
        pass
    versions = []
    versions_dir = os.path.join(base, "versions")
    try:
        for name in sorted(os.listdir(versions_dir)):
            path = os.path.join(versions_dir, name)
            if not os.path.isdir(path):
                continue
            size = 0
            for root, _dirs, files in os.walk(path):
                for filename in files:
                    try:
                        size += os.path.getsize(os.path.join(root, filename))
                    except OSError:
                        pass
            versions.append({"version": name, "bytes": size})
    except OSError:
        pass
    current_path = os.path.join(base, "tiles", "current")
    try:
        current = os.readlink(current_path)
    except OSError:
        current = None
    manifest_present = os.path.exists(os.path.join(current_path, "manifest.json"))
    data["tiles"] = {
        "version": state.get("version"),
        "syncedAt": state.get("syncedAt"),
        "current": current,
        "manifestPresent": manifest_present,
        "versions": versions,
    }
except Exception as error:
    data["tiles"] = {"error": str(error)[:200]}

try:
    health_dir = os.path.expanduser("~/valhalla/runtime/routing-health")
    latest_path = os.path.join(health_dir, "latest.json")
    latest = {}
    try:
        with open(latest_path, encoding="utf-8") as handle:
            latest = json.load(handle)
    except (OSError, ValueError):
        pass
    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
    rows = []
    try:
        with open(os.path.join(health_dir, "health.jsonl"), encoding="utf-8") as handle:
            for line in handle:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                moment = parse_ts(row.get("ts"))
                if moment is not None and moment >= cutoff:
                    rows.append((moment, row))
    except OSError:
        pass
    rows.sort(key=lambda item: item[0])
    latencies = [
        float(row["latencyMs"]) for _, row in rows
        if isinstance(row.get("latencyMs"), (int, float))
    ]
    smoke_latencies = [
        float(row["smokeLatencyMs"]) for _, row in rows
        if isinstance(row.get("smokeLatencyMs"), (int, float)) and row.get("smokeStatusCode") == 200
    ]
    gaps = [
        int((current - previous).total_seconds())
        for (previous, _), (current, _) in zip(rows, rows[1:])
    ]
    last = rows[-1][1] if rows else latest
    data["health"] = {
        "latest": last,
        "probes24h": len(rows),
        "ok24h": sum(1 for _, row in rows if row.get("ok") is True),
        "smokeOk24h": sum(
            1 for _, row in rows
            if row.get("smokeStatusCode") == 200 and row.get("smokeTripStatus") == 0
        ),
        "p95LatencyMs": percentile(latencies, 0.95),
        "p95SmokeLatencyMs": percentile(smoke_latencies, 0.95),
        "maxGapSeconds": max(gaps) if gaps else 0,
    }
except Exception as error:
    data["health"] = {"error": str(error)[:200]}

print(json.dumps(data, ensure_ascii=False))
'''


def remote_probe(
    ssh_host: str,
    ssh_key: str = "",
    timeout: float = 25,
) -> dict:
    if not ssh_host:
        return {"data": {}, "latencyMs": 0, "error": "SSH host is not configured"}
    command = [
        "ssh",
        "-i",
        os.path.expanduser(ssh_key or "~/.ssh/roadassist_pi"),
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=10",
        ssh_host,
        "python3 -",
    ]
    started = time.monotonic()
    try:
        completed = subprocess.run(
            command,
            input=REMOTE_PROBE_SCRIPT,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError) as error:
        return {
            "data": {},
            "latencyMs": round((time.monotonic() - started) * 1000),
            "error": str(error),
        }
    latency = round((time.monotonic() - started) * 1000)
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()[:300]
        return {"data": {}, "latencyMs": latency, "error": detail or f"exit {completed.returncode}"}
    try:
        payload = json.loads(completed.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError) as error:
        return {"data": {}, "latencyMs": latency, "error": str(error)}
    return {
        "data": payload if isinstance(payload, dict) else {},
        "latencyMs": latency,
        "error": None,
    }


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()
