import hmac
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .control import strict_json_loads

KEY_ALIASES = {
    "fixedDutyPercent": "fixed_duty_percent",
    "hysteresisC": "hysteresis_c",
    "offBelowC": "off_below_c",
    "minRunningDutyPercent": "min_running_duty_percent",
    "rampStepPercent": "ramp_step_percent",
    "criticalTempC": "critical_temp_c",
}


def normalize_updates(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("request body must be a JSON object")
    normalized = {}
    for key, value in raw.items():
        target = KEY_ALIASES.get(key, key)
        normalized[target] = value
    return normalized


class FanApiServer:
    def __init__(self, service, host: str = "0.0.0.0", port: int = 8095, token: str = ""):
        self.service = service
        self.host = host
        self.port = int(port)
        self.token = token.strip()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def _authorized(self, headers) -> bool:
        if not self.token:
            return True
        return hmac.compare_digest(
            headers.get("X-Fan-Control-Token", ""),
            self.token,
        )

    def _handler(self):
        api = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format_string, *args) -> None:
                return None

            def _send(self, status_code: int, payload: dict) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status_code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _read_json(self) -> dict:
                length = int(self.headers.get("Content-Length", "0") or 0)
                if length <= 0:
                    return {}
                if length > 1024 * 1024:
                    raise ValueError("request body too large")
                raw = self.rfile.read(length)
                payload = strict_json_loads(raw.decode("utf-8"))
                if not isinstance(payload, dict):
                    raise ValueError("request body must be an object")
                return payload

            def do_GET(self) -> None:
                if self.path in ("/", "/status"):
                    status_payload = api.service.get_status()
                    self._send(200, status_payload or {"ok": False, "error": "starting"})
                    return
                if self.path == "/config":
                    self._send(200, api.service.get_config())
                    return
                self._send(404, {"error": "not found"})

            def do_POST(self) -> None:
                if not api._authorized(self.headers):
                    self._send(403, {"error": "forbidden"})
                    return
                try:
                    payload = self._read_json()
                    if self.path == "/mode":
                        updates = normalize_updates(payload)
                        config = api.service.update_settings(updates)
                        self._send(200, {"ok": True, "config": config})
                        return
                    if self.path == "/reset":
                        config = api.service.reset_settings()
                        self._send(200, {"ok": True, "config": config})
                        return
                    if self.path == "/curve":
                        updates = normalize_updates(payload)
                        config = api.service.update_settings(updates)
                        self._send(200, {"ok": True, "config": config})
                        return
                    self._send(404, {"error": "not found"})
                except (ValueError, json.JSONDecodeError) as error:
                    self._send(400, {"error": str(error)})
                except Exception as error:
                    self._send(500, {"error": str(error)})

            def do_PUT(self) -> None:
                if not api._authorized(self.headers):
                    self._send(403, {"error": "forbidden"})
                    return
                if self.path != "/curve":
                    self._send(404, {"error": "not found"})
                    return
                try:
                    updates = normalize_updates(self._read_json())
                    config = api.service.update_settings(updates)
                    self._send(200, {"ok": True, "config": config})
                except (ValueError, json.JSONDecodeError) as error:
                    self._send(400, {"error": str(error)})
                except Exception as error:
                    self._send(500, {"error": str(error)})

        return Handler

    def start(self) -> None:
        self._server = ThreadingHTTPServer((self.host, self.port), self._handler())
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        self._server = None
        self._thread = None
