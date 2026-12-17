import json
import os
import urllib.error
import urllib.request


DEFAULT_URL = os.getenv("FAN_CONTROL_URL", "http://127.0.0.1:8095")


class FanError(RuntimeError):
    pass


class FanClient:
    def __init__(
        self,
        base_url: str = DEFAULT_URL,
        token: str = "",
        timeout: float = 3.0,
    ):
        self.base_url = base_url.rstrip("/")
        self.token = token.strip()
        self.timeout = timeout

    def _request(
        self,
        method: str,
        path: str,
        body: dict | None = None,
    ) -> dict:
        data = None
        headers = {}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if self.token:
            headers["X-Fan-Control-Token"] = self.token
        request = urllib.request.Request(
            self.base_url + path,
            data=data,
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            detail = ""
            try:
                parsed = json.loads(error.read().decode("utf-8"))
                detail = str(parsed.get("error") or parsed.get("message") or "")
            except Exception:
                detail = ""
            finally:
                error.close()
            raise FanError(f"{error.code}: {detail or error.reason}") from error
        except (urllib.error.URLError, OSError, ValueError) as error:
            raise FanError(str(error)) from error
        if not isinstance(payload, dict):
            raise FanError("invalid response")
        return payload

    def status(self) -> dict:
        return self._request("GET", "/status")

    def config(self) -> dict:
        return self._request("GET", "/config")

    def set_mode(self, mode: str, fixed_duty_percent: float | None = None) -> dict:
        body: dict = {"mode": mode}
        if fixed_duty_percent is not None:
            body["fixed_duty_percent"] = fixed_duty_percent
        return self._request("POST", "/mode", body)

    def update_config(self, updates: dict) -> dict:
        return self._request("PUT", "/curve", updates)

    def update_curve(self, updates: dict) -> dict:
        return self.update_config(updates)

    def reset(self) -> dict:
        return self._request("POST", "/reset", {})
