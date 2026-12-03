import json
import os
import uuid
from datetime import datetime, timezone
from typing import Any

import httpx

from .config import Settings


class Publisher:
    def __init__(self, settings: Settings):
        self.settings = settings
        os.makedirs(settings.outbox_dir, exist_ok=True)

    def _write_outbox(self, payload: dict[str, Any]) -> str:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
        path = os.path.join(
            self.settings.outbox_dir,
            f"{stamp}-{uuid.uuid4().hex[:8]}.json",
        )
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
        return path

    def _valid(self, incident: dict[str, Any]) -> bool:
        lat = incident.get("lat")
        lng = incident.get("lng")
        return (
            isinstance(lat, (int, float))
            and isinstance(lng, (int, float))
            and isinstance(incident.get("type"), str)
            and isinstance(incident.get("confidence"), (int, float))
        )

    def _publish_remote(
        self,
        incidents: list[dict[str, Any]],
        extraction: dict[str, Any],
        source: dict[str, Any],
        repeat: bool = False,
    ) -> dict[str, Any]:
        body = {
            "source": source,
            "transcript": extraction.get("text", ""),
            "incidents": incidents,
            "repeat": repeat,
        }
        response = httpx.post(
            self.settings.radio_api_url,
            json=body,
            headers={
                "X-Radio-Secret": self.settings.radio_api_secret,
                "Content-Type": "application/json",
            },
            timeout=float(self.settings.radio_api_timeout_seconds),
        )
        if response.status_code >= 400:
            raise RuntimeError(
                f"radio API returned {response.status_code}: "
                f"{response.text[:300]}"
            )
        payload = response.json()
        data = payload.get("data", payload)
        if not isinstance(data, dict):
            return {"published": 0, "duplicates": 0, "cleared": 0, "skipped": 0}
        return data

    def publish(
        self,
        extraction: dict[str, Any],
        source: dict[str, Any],
    ) -> dict[str, Any]:
        incidents = [
            incident
            for incident in extraction.get("incidents", [])
            if isinstance(incident, dict) and self._valid(incident)
        ]
        if not incidents:
            return {"published": 0, "queued": 0, "cleared": 0}
        configured = bool(
            self.settings.radio_api_url
            and self.settings.radio_api_secret
        )
        paused = os.path.exists(
            os.path.join(self.settings.data_dir, "pause_publish")
        )
        live = (
            not self.settings.dry_run
            and self.settings.publish_enabled
            and configured
            and not paused
        )
        repeat = extraction.get("repeat") is True
        if repeat and not live:
            return {
                "published": 0,
                "queued": 0,
                "cleared": 0,
                "repeat": len(incidents),
            }
        if not live:
            decision = "dry_run"
            if paused:
                decision = "paused"
            elif not self.settings.publish_enabled:
                decision = "publish_disabled"
            elif not configured:
                decision = "api_not_configured"
            for incident in incidents:
                self._write_outbox(
                    {
                        "decision": decision,
                        "incident": incident,
                        "source": source,
                        "transcript": extraction.get("text", ""),
                        "engine": extraction.get("engine", ""),
                        "createdAt": datetime.now(timezone.utc).isoformat(),
                    }
                )
            return {
                "published": 0,
                "queued": len(incidents),
                "cleared": 0,
            }
        try:
            result = self._publish_remote(
                incidents,
                extraction,
                source,
                repeat=repeat,
            )
            self._write_outbox(
                {
                    "decision": "repeat_api" if repeat else "api",
                    "incidents": incidents,
                    "source": source,
                    "result": result,
                    "createdAt": datetime.now(timezone.utc).isoformat(),
                }
            )
            return {
                "published": int(result.get("published", 0)),
                "queued": int(result.get("skipped", 0))
                + int(result.get("duplicates", 0)),
                "cleared": int(result.get("cleared", 0)),
                "repeat": int(result.get("touched", 0)) if repeat else 0,
            }
        except (httpx.HTTPError, RuntimeError, ValueError) as error:
            self._write_outbox(
                {
                    "decision": "api_error",
                    "incidents": incidents,
                    "source": source,
                    "error": str(error),
                    "createdAt": datetime.now(timezone.utc).isoformat(),
                }
            )
            return {
                "published": 0,
                "queued": len(incidents),
                "cleared": 0,
            }
