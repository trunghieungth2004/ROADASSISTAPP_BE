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
) -> dict:
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    started = time.monotonic()
    try:
        req = urllib.request.Request(
            url,
            data=data,
            headers=headers,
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


def status(base: str | None = None, timeout: float = 15) -> dict:
    target = (base or valhalla_url()).rstrip("/")
    if not target:
        return {
            "statusCode": 0,
            "latencyMs": 0,
            "body": {},
            "error": "VALHALLA_URL is empty",
        }
    return request(f"{target}/status", timeout=timeout)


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
    )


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


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()
