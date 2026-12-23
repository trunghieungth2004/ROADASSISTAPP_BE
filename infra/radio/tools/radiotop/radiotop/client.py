import os
from pathlib import Path
from typing import Any

import httpx


DEFAULT_URL = "http://127.0.0.1:8090"


class RadioError(RuntimeError):
    pass


def load_secret(
    env_file: str | None = None,
    explicit: str | None = None,
) -> str:
    if explicit:
        return explicit
    value = os.getenv("RADIO_CONTROL_SECRET", "").strip()
    if value:
        return value
    path = Path(env_file) if env_file else (
        Path(__file__).resolve().parents[3] / ".env"
    )
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("RADIO_CONTROL_SECRET="):
                return line.split("=", 1)[1].strip()
    except OSError:
        pass
    return ""


class RadioClient:
    def __init__(
        self,
        base_url: str = DEFAULT_URL,
        secret: str = "",
        timeout: float = 5.0,
    ):
        self.base_url = base_url.rstrip("/")
        self.secret = secret
        self.timeout = timeout
        self._client = httpx.Client(
            base_url=self.base_url,
            timeout=timeout,
        )
        self._health_etag = ""
        self._health_payload: dict | None = None

    def close(self) -> None:
        self._client.close()

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        self.close()

    def _headers(self) -> dict[str, str]:
        if not self.secret:
            raise RadioError("RADIO_CONTROL_SECRET is not configured")
        return {"X-Radio-Control": self.secret}

    def _request(
        self,
        method: str,
        path: str,
        *,
        control: bool = True,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
    ) -> dict:
        headers = self._headers() if control else {}
        try:
            response = self._client.request(
                method,
                path,
                headers=headers,
                params=params,
                json=body,
            )
        except httpx.HTTPError as error:
            raise RadioError(str(error)) from error
        if response.status_code >= 400:
            detail = response.text[:300]
            raise RadioError(f"{response.status_code}: {detail}")
        payload = response.json()
        return payload if isinstance(payload, dict) else {"data": payload}

    def health(self) -> dict:
        headers = {}
        if self._health_etag:
            headers["If-None-Match"] = self._health_etag
        try:
            response = self._client.request(
                "GET",
                "/health",
                headers=headers,
            )
        except httpx.HTTPError as error:
            raise RadioError(str(error)) from error
        if response.status_code == 304 and self._health_payload is not None:
            return self._health_payload
        if response.status_code >= 400:
            detail = response.text[:300]
            raise RadioError(f"{response.status_code}: {detail}")
        payload = response.json()
        if not isinstance(payload, dict):
            payload = {"data": payload}
        self._health_payload = payload
        self._health_etag = response.headers.get("etag") or ""
        return payload

    def health_summary(self) -> dict:
        return self._request("GET", "/health/summary", control=False)

    def events(self, after: int = 0) -> dict:
        return self._request(
            "GET",
            "/events",
            params={"after": max(0, after)},
        )

    def incidents(
        self,
        after: int = 0,
        source: str | None = None,
        view: str = "grouped",
    ) -> dict:
        params = {"after": max(0, after), "view": view}
        if source:
            params["source"] = source
        return self._request(
            "GET",
            "/incidents",
            params=params,
        )

    def audit(self) -> dict:
        return self._request("GET", "/audit")

    def evaluation(self) -> dict:
        return self._request("GET", "/audit/evaluation")

    def hotspots(self, days: int = 7) -> dict:
        return self._request(
            "GET",
            "/analytics/hotspots",
            control=False,
            params={"days": max(1, min(int(days), 90))},
        )

    def set_source(self, source_id: str, enabled: bool) -> dict:
        return self._request(
            "PATCH",
            f"/sources/{source_id}",
            body={"enabled": enabled},
        )

    def restart_source(self, source_id: str) -> dict:
        return self._request(
            "POST",
            f"/sources/{source_id}/restart",
        )

    def pause_publish(self) -> dict:
        return self._request("POST", "/publish/pause")

    def resume_publish(self) -> dict:
        return self._request("POST", "/publish/resume")

    def settings(self) -> dict:
        return self._request("GET", "/settings")

    def update_settings(self, payload: dict) -> dict:
        return self._request("PATCH", "/settings", body=payload)
