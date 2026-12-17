import json
import logging
import os
import re
import shutil
import signal
import socket
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone


BACKEND = os.getenv("BACKEND_URL", "").rstrip("/")
NODE_ID = os.getenv("NODE_ID", "")
NODE_SECRET = os.getenv("NODE_SECRET", "")
NODE_LABEL = os.getenv("NODE_LABEL", NODE_ID)
NODE_HOSTING = os.getenv("NODE_HOSTING", "LOCAL_DEV")
COMPOSE_DIR = os.getenv("COMPOSE_DIR", "")
COMPOSE_FILE = os.getenv("COMPOSE_FILE", "docker-compose.yml")
RADIO_ENGINE_ID = os.getenv("RADIO_ENGINE_ID", "radio-dev")
RADIO_SERVICE = os.getenv("RADIO_SERVICE", "radio")
RADIO_MODEL = os.getenv("RADIO_MODEL", "vinai/PhoWhisper-small")
RADIO_CONTROL_SECRET = os.getenv("RADIO_CONTROL_SECRET", "")
RADIO_CONTROL_URL = os.getenv(
    "RADIO_CONTROL_URL",
    "http://127.0.0.1:8090",
).rstrip("/")
ENABLE_VALHALLA = os.getenv("ENABLE_VALHALLA", "0") == "1"
VALHALLA_ENGINE_ID = os.getenv("VALHALLA_ENGINE_ID", "routing-pi")
VALHALLA_SERVICE = os.getenv("VALHALLA_SERVICE", "valhalla")
VALHALLA_SYNC_SCRIPT = os.getenv(
    "VALHALLA_SYNC_SCRIPT",
    "/home/archlinux/valhalla/tools/valhalla_sync.py",
)
VALHALLA_SYNC_ROOT = os.getenv(
    "VALHALLA_SYNC_ROOT",
    "/home/archlinux/roadassist-radio/runtime/valhalla",
)
VALHALLA_MANIFEST_URL = os.getenv(
    "VALHALLA_MANIFEST_URL",
    "https://storage.googleapis.com/roadassistapp-c2e37-valhalla-tiles-public/current/manifest.json",
)
HEARTBEAT_SECONDS = int(os.getenv("HEARTBEAT_SECONDS", "30"))
POLL_SECONDS = int(os.getenv("POLL_SECONDS", "10"))
AGENT_VERSION = "0.2.1"
REQUEST_TIMEOUT_SECONDS = 45
LOGGER = logging.getLogger("roadassist.agent")
_ERROR_LOG_AT: dict[str, float] = {}
_ERROR_LOG_COUNT: dict[str, int] = {}
_ERROR_LOG_INTERVAL = 300.0
socket.setdefaulttimeout(20)
_original_getaddrinfo = socket.getaddrinfo


def _ipv4_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    return _original_getaddrinfo(
        host,
        port,
        socket.AF_INET,
        type,
        proto,
        flags,
    )


socket.getaddrinfo = _ipv4_getaddrinfo


@contextmanager
def deadline(seconds: int):
    def handler(_signum, _frame):
        raise TimeoutError("request timed out")

    previous = signal.signal(signal.SIGALRM, handler)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)

SECRET_PATTERN = re.compile(
    r"(?i)(gemini|secret|token|password|authorization|api_key)"
    r"(\s*[=:]\s*)(\S+)",
)
BEARER_PATTERN = re.compile(r"(?i)bearer\s+\S+")


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def log_failure(context: str, error: BaseException) -> None:
    current = time.monotonic()
    last = _ERROR_LOG_AT.get(context, 0.0)
    if current - last < _ERROR_LOG_INTERVAL:
        _ERROR_LOG_COUNT[context] = _ERROR_LOG_COUNT.get(context, 0) + 1
        return
    suppressed = _ERROR_LOG_COUNT.pop(context, 0)
    _ERROR_LOG_AT[context] = current
    if suppressed:
        LOGGER.warning(
            "%s error=%s: %s (suppressed %d repeats)",
            context,
            type(error).__name__,
            mask(str(error))[:300],
            suppressed,
        )
    else:
        LOGGER.warning(
            "%s error=%s: %s",
            context,
            type(error).__name__,
            mask(str(error))[:300],
        )


def post(path: str, body: dict) -> dict:
    request = urllib.request.Request(
        f"{BACKEND}{path}",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        payload = json.loads(response.read().decode("utf-8"))
    return payload.get("data", payload)


def control_request(
    method: str,
    path: str,
    body: dict | None = None,
) -> dict:
    if not RADIO_CONTROL_SECRET:
        raise RuntimeError("RADIO_CONTROL_SECRET is not configured")
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(
        f"{RADIO_CONTROL_URL}{path}",
        data=data,
        headers={
            "Content-Type": "application/json",
            "X-Radio-Control": RADIO_CONTROL_SECRET,
        },
        method=method,
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        payload = json.loads(response.read().decode("utf-8"))
    return payload


def radio_sources() -> dict:
    return control_request("GET", "/sources")


def radio_summary() -> dict:
    with urllib.request.urlopen(
        f"{RADIO_CONTROL_URL}/health/summary",
        timeout=5,
    ) as response:
        payload = json.loads(response.read().decode("utf-8"))
    return payload if isinstance(payload, dict) else {}


def radio_source_set(source_id: str, enabled: bool) -> dict:
    if not re.match(r"^[a-z0-9-]{3,60}$", source_id):
        raise RuntimeError("invalid sourceId")
    if not isinstance(enabled, bool):
        raise RuntimeError("enabled must be boolean")
    return control_request(
        "PATCH",
        f"/sources/{source_id}",
        {"enabled": enabled},
    )


def run(args: list[str], timeout: int = 120) -> dict:
    if not COMPOSE_DIR:
        raise RuntimeError("COMPOSE_DIR is required")
    completed = subprocess.run(
        ["docker", "compose", "-f", COMPOSE_FILE, *args],
        cwd=COMPOSE_DIR,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    return {
        "code": completed.returncode,
        "stdout": completed.stdout[-120000:],
        "stderr": completed.stderr[-20000:],
    }


def mask(text: str) -> str:
    value = SECRET_PATTERN.sub(r"\1\2***", text)
    return BEARER_PATTERN.sub("Bearer ***", value)


def metrics() -> dict:
    memory = {}
    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as handle:
            for line in handle:
                key, rest = line.split(":", 1)
                if key in {"MemTotal", "MemAvailable"}:
                    memory[key] = int(rest.strip().split()[0]) // 1024
    except OSError:
        pass
    disk = {}
    try:
        usage = shutil.disk_usage(COMPOSE_DIR or "/")
        disk = {
            "totalGb": round(usage.total / 1024**3, 1),
            "freeGb": round(usage.free / 1024**3, 1),
        }
    except OSError:
        pass
    temperature = None
    try:
        with open(
            "/sys/class/thermal/thermal_zone0/temp",
            "r",
            encoding="utf-8",
        ) as handle:
            temperature = round(int(handle.read().strip()) / 1000, 1)
    except (OSError, ValueError):
        pass
    sources = []
    try:
        payload = radio_summary()
        if not payload:
            payload = radio_sources()
        for source in payload.get("sources", []):
            queue = source.get("queue") or {}
            sources.append({
                "id": source.get("id"),
                "name": source.get("name"),
                "enabled": source.get("enabled"),
                "capture": source.get("capture_running"),
                "lastSegmentAt": source.get("last_segment_at"),
                "pending": queue.get("pending"),
                "failed": queue.get("failed"),
            })
    except (OSError, ValueError, RuntimeError, urllib.error.HTTPError):
        try:
            payload = radio_sources()
            for source in payload.get("sources", []):
                queue = source.get("queue") or {}
                sources.append({
                    "id": source.get("id"),
                    "name": source.get("name"),
                    "enabled": source.get("enabled"),
                    "capture": source.get("capture_running"),
                    "lastSegmentAt": source.get("last_segment_at"),
                    "pending": queue.get("pending"),
                    "failed": queue.get("failed"),
                })
        except Exception:
            sources = []
    return {
        "load1": os.getloadavg()[0] if hasattr(os, "getloadavg") else None,
        "memory": memory,
        "disk": disk,
        "temperatureC": temperature,
        "radioSources": sources,
        "composeAccessible": os.access(COMPOSE_DIR, os.X_OK),
    }


def register() -> dict:
    engines = [
        {
            "engineId": RADIO_ENGINE_ID,
            "kind": "RADIO",
            "model": RADIO_MODEL,
            "version": AGENT_VERSION,
        }
    ]
    if ENABLE_VALHALLA:
        engines.append(
            {
                "engineId": VALHALLA_ENGINE_ID,
                "kind": "ROUTING",
                "version": AGENT_VERSION,
            }
        )
    return post(
        "/nodes/register",
        {
            "nodeId": NODE_ID,
            "label": NODE_LABEL,
            "hosting": NODE_HOSTING,
            "secret": NODE_SECRET,
            "agentVersion": AGENT_VERSION,
            "capabilities": ["RADIO"] + (["ROUTING"] if ENABLE_VALHALLA else []),
            "metrics": metrics(),
            "engines": engines,
        },
    )


def heartbeat() -> dict:
    return post(
        "/nodes/heartbeat",
        {
            "nodeId": NODE_ID,
            "secret": NODE_SECRET,
            "agentVersion": AGENT_VERSION,
            "metrics": metrics(),
        },
    )


def next_command() -> dict:
    return post(
        "/nodes/commands/next",
        {"nodeId": NODE_ID, "secret": NODE_SECRET},
    )


def command_result(command_id: str, result: dict | None, error: str | None) -> dict:
    return post(
        "/nodes/commands/result",
        {
            "nodeId": NODE_ID,
            "secret": NODE_SECRET,
            "commandId": command_id,
            "result": result,
            "error": error,
        },
    )


def download_audio(url: str) -> str:
    target_dir = os.path.join(COMPOSE_DIR, "runtime", "uploads")
    os.makedirs(target_dir, exist_ok=True)
    target = os.path.join(target_dir, f"agent-test-{uuid.uuid4().hex}.mp3")
    with urllib.request.urlopen(url, timeout=60) as response:
        with open(target, "wb") as handle:
            shutil.copyfileobj(response, handle)
    return target


def run_cli(mode: str, url: str) -> dict:
    target = download_audio(url)
    relative = f"/data/uploads/{os.path.basename(target)}"
    try:
        result = run(
            [
                "exec",
                "-T",
                RADIO_SERVICE,
                "python",
                "-m",
                "app.cli",
                mode,
                relative,
            ],
            timeout=600,
        )
        return {
            "mode": mode,
            "text": result["stdout"],
            "code": result["code"],
            "error": result["stderr"] if result["code"] != 0 else None,
        }
    finally:
        try:
            os.unlink(target)
        except OSError:
            pass


def radio_status() -> dict:
    result = run(["ps", RADIO_SERVICE])
    health = run(
        [
            "exec",
            "-T",
            RADIO_SERVICE,
            "python",
            "-c",
            (
                "import urllib.request;"
                "print(urllib.request.urlopen("
                "'http://127.0.0.1:8090/health',timeout=5)"
                ".read().decode())"
            ),
        ],
        timeout=20,
    )
    return {"compose": result, "health": health["stdout"]}


def valhalla_smoke() -> dict:
    body = {
        "locations": [
            {"lat": 10.7626, "lon": 106.6602},
            {"lat": 10.7758, "lon": 106.7019},
        ],
        "costing": "motor_scooter",
    }
    request = urllib.request.Request(
        "http://127.0.0.1:8002/route",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    started = time.time()
    with urllib.request.urlopen(request, timeout=20) as response:
        payload = json.loads(response.read().decode("utf-8"))
    return {
        "latencyMs": round((time.time() - started) * 1000),
        "status": payload.get("trip", {}).get("status"),
    }


def valhalla_sync() -> dict:
    command = [
        "/usr/bin/python3",
        VALHALLA_SYNC_SCRIPT,
        "--root",
        VALHALLA_SYNC_ROOT,
        "--manifest-url",
        VALHALLA_MANIFEST_URL,
        "--compose-dir",
        COMPOSE_DIR,
    ]
    completed = subprocess.run(
        command,
        cwd=COMPOSE_DIR,
        capture_output=True,
        text=True,
        timeout=900,
    )
    stdout = completed.stdout.strip()
    parsed = None
    if stdout:
        try:
            parsed = json.loads(stdout.splitlines()[-1])
        except (ValueError, IndexError):
            parsed = None
    return {
        "code": completed.returncode,
        "stdout": stdout[-40000:],
        "stderr": completed.stderr[-4000:],
        "result": parsed,
    }


def execute(command: dict) -> dict:
    action = command.get("action")
    payload = command.get("payload") or {}
    if action in {"RADIO_STATUS", "NODE_DIAGNOSTICS"}:
        return {
            "radio": radio_status(),
            "sources": radio_sources(),
            "metrics": metrics(),
        }
    if action == "RADIO_SOURCES_STATUS":
        return radio_sources()
    if action == "RADIO_SOURCE_SET":
        source_id = str(payload.get("sourceId", "")).strip()
        enabled = payload.get("enabled")
        return radio_source_set(source_id, enabled)
    if action == "RADIO_START":
        return run(["up", "-d", RADIO_SERVICE])
    if action == "RADIO_STOP":
        return run(["stop", RADIO_SERVICE])
    if action == "RADIO_RESTART":
        return run(["restart", RADIO_SERVICE], timeout=180)
    if action == "RADIO_PAUSE_PUBLISH":
        with open(
            os.path.join(COMPOSE_DIR, "runtime", "pause_publish"),
            "w",
            encoding="utf-8",
        ):
            pass
        return {"paused": True}
    if action == "RADIO_RESUME_PUBLISH":
        try:
            os.unlink(os.path.join(COMPOSE_DIR, "runtime", "pause_publish"))
        except OSError:
            pass
        return {"paused": False}
    if action in {"RADIO_LOGS", "VALHALLA_LOGS"}:
        service = payload.get("service") or (
            RADIO_SERVICE if action == "RADIO_LOGS" else VALHALLA_SERVICE
        )
        lines = min(max(int(payload.get("lines", 500)), 1), 2000)
        since = str(payload.get("since", "1h"))
        result = run(
            [
                "logs",
                "--no-color",
                "--tail",
                str(lines),
                "--since",
                since,
                service,
            ],
            timeout=60,
        )
        text = mask(result["stdout"] + result["stderr"])
        return {"text": text, "service": service, "lines": lines, "since": since}
    if action in {"RADIO_TEST_TRANSCRIBE", "RADIO_TEST_PROCESS"}:
        url = str(payload.get("audioUrl", ""))
        if not url:
            raise RuntimeError("audioUrl is required")
        mode = "transcribe" if action == "RADIO_TEST_TRANSCRIBE" else "process"
        return run_cli(mode, url)
    if action == "VALHALLA_STATUS":
        return {"compose": run(["ps", VALHALLA_SERVICE])}
    if action == "VALHALLA_RESTART":
        return run(["restart", VALHALLA_SERVICE], timeout=180)
    if action == "VALHALLA_SYNC":
        return valhalla_sync()
    if action == "VALHALLA_SMOKE":
        return valhalla_smoke()
    raise RuntimeError(f"unsupported action {action}")


def main() -> None:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    if not BACKEND or not NODE_ID or not NODE_SECRET or not COMPOSE_DIR:
        raise SystemExit("BACKEND_URL, NODE_ID, NODE_SECRET and COMPOSE_DIR are required")
    LOGGER.info(
        "node agent starting node=%s version=%s poll=%ss heartbeat=%ss",
        NODE_ID,
        AGENT_VERSION,
        POLL_SECONDS,
        HEARTBEAT_SECONDS,
    )
    last_heartbeat = 0.0
    poll_failures = 0
    completed: dict[str, tuple[dict | None, str | None]] = {}
    while True:
        try:
            if time.time() - last_heartbeat > HEARTBEAT_SECONDS:
                try:
                    with deadline(REQUEST_TIMEOUT_SECONDS):
                        heartbeat()
                    last_heartbeat = time.time()
                except Exception as error:
                    log_failure("heartbeat", error)
            with deadline(REQUEST_TIMEOUT_SECONDS):
                response = next_command()
            command = response.get("command")
            if not command:
                time.sleep(POLL_SECONDS)
                continue
            poll_failures = 0
            command_id = str(command.get("id"))
            try:
                if command_id in completed:
                    result, error_text = completed[command_id]
                else:
                    result = execute(command)
                    error_text = None
                    completed[command_id] = (result, error_text)
                    if len(completed) > 100:
                        completed.pop(next(iter(completed)))
                with deadline(REQUEST_TIMEOUT_SECONDS):
                    command_result(command_id, result, error_text)
                LOGGER.info(
                    "command completed id=%s action=%s",
                    command_id,
                    command.get("action"),
                )
            except Exception as error:
                log_failure("command", error)
                try:
                    with deadline(REQUEST_TIMEOUT_SECONDS):
                        command_result(command_id, None, str(error))
                except Exception as result_error:
                    log_failure("command_result", result_error)
        except urllib.error.HTTPError as error:
            if error.code == 404:
                try:
                    register()
                    LOGGER.info("node registered node=%s", NODE_ID)
                except Exception as register_error:
                    log_failure("register", register_error)
            else:
                log_failure("next_command", error)
            poll_failures += 1
            delay = min(60, POLL_SECONDS * (2 ** min(poll_failures, 4)))
            LOGGER.info("poll backoff %.1fs", delay)
            time.sleep(delay)
        except Exception as error:
            log_failure("poll", error)
            poll_failures += 1
            delay = min(60, POLL_SECONDS * (2 ** min(poll_failures, 4)))
            time.sleep(delay)

if __name__ == "__main__":
    main()
