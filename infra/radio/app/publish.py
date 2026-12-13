import json
import os
import re
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from .config import Settings
from .publish_queue import PublishQueue


class PublishError(RuntimeError):
    def __init__(self, message: str, retryable: bool = True):
        super().__init__(message)
        self.retryable = retryable


class Publisher:
    def __init__(self, settings: Settings):
        self.settings = settings
        os.makedirs(settings.outbox_dir, exist_ok=True)
        self.queue = PublishQueue(settings.queue_db)
        self._sent: deque[float] = deque()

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

    def _live(self) -> bool:
        configured = bool(
            self.settings.radio_api_url
            and self.settings.radio_api_secret
        )
        paused = os.path.exists(
            os.path.join(self.settings.data_dir, "pause_publish")
        )
        return (
            not self.settings.dry_run
            and self.settings.publish_enabled
            and configured
            and not paused
        )

    def _heard_at(self, source: dict[str, Any]) -> datetime | None:
        value = source.get("heardAt")
        if isinstance(value, str) and value:
            try:
                heard = datetime.fromisoformat(value)
            except ValueError:
                heard = None
            if heard is not None:
                if heard.tzinfo is None:
                    heard = heard.replace(tzinfo=timezone.utc)
                return heard.astimezone(timezone.utc)
        segment = str(source.get("segment") or "")
        match = re.match(r"segment-(\d{8})-(\d{6})", segment)
        if not match:
            return None
        try:
            heard = datetime.strptime(
                f"{match.group(1)}{match.group(2)}",
                "%Y%m%d%H%M%S",
            )
        except ValueError:
            return None
        try:
            zone = ZoneInfo(self.settings.timezone)
        except Exception:
            zone = timezone.utc
        return heard.replace(tzinfo=zone).astimezone(timezone.utc)

    def _stale(self, source: dict[str, Any]) -> bool:
        max_age = int(
            getattr(self.settings, "publish_max_age_seconds", 0) or 0
        )
        if max_age <= 0:
            return False
        heard = self._heard_at(source)
        if heard is None:
            return False
        return (datetime.now(timezone.utc) - heard).total_seconds() > max_age

    def _allow_send(self) -> bool:
        limit = self.settings.max_publish_per_hour
        if limit <= 0:
            return True
        now = time.time()
        while self._sent and now - self._sent[0] > 3600:
            self._sent.popleft()
        return len(self._sent) < limit

    def _publish_remote(
        self,
        incidents: list[dict[str, Any]],
        transcript: str,
        source: dict[str, Any],
        repeat: bool = False,
    ) -> dict[str, Any]:
        body = {
            "source": source,
            "transcript": transcript,
            "incidents": incidents,
            "repeat": repeat,
        }
        try:
            response = httpx.post(
                self.settings.radio_api_url,
                json=body,
                headers={
                    "X-Radio-Secret": self.settings.radio_api_secret,
                    "Content-Type": "application/json",
                },
                timeout=float(self.settings.radio_api_timeout_seconds),
            )
        except httpx.HTTPError as error:
            raise PublishError(str(error), True) from error
        if response.status_code >= 400:
            retryable = response.status_code == 429 or response.status_code >= 500
            raise PublishError(
                f"radio API returned {response.status_code}: "
                f"{response.text[:300]}",
                retryable,
            )
        try:
            payload = response.json()
        except ValueError as error:
            raise PublishError("radio API returned invalid JSON", True) from error
        data = payload.get("data", payload)
        if not isinstance(data, dict):
            return {"published": 0, "duplicates": 0, "cleared": 0, "skipped": 0}
        return data

    def _source_id(self, source: dict[str, Any]) -> str:
        return str(source.get("id") or source.get("sourceId") or "voh3")

    def _enqueue(
        self,
        incidents: list[dict[str, Any]],
        transcript: str,
        source: dict[str, Any],
        repeat: bool,
    ) -> int:
        source_id = self._source_id(source)
        queued = 0
        for incident in incidents:
            if self.queue.enqueue(
                source_id,
                source,
                transcript,
                incident,
                repeat=repeat,
            ):
                queued += 1
        return queued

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
        if live and self._stale(source):
            for incident in incidents:
                self._write_outbox(
                    {
                        "decision": "stale",
                        "incident": incident,
                        "source": source,
                        "transcript": extraction.get("text", ""),
                        "engine": extraction.get("engine", ""),
                        "createdAt": datetime.now(timezone.utc).isoformat(),
                    }
                )
            return {
                "published": 0,
                "queued": 0,
                "cleared": 0,
                "stale": len(incidents),
            }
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
        if not self._allow_send():
            queued = self._enqueue(
                incidents,
                extraction.get("text", ""),
                source,
                repeat,
            )
            return {
                "published": 0,
                "queued": queued,
                "cleared": 0,
            }
        try:
            result = self._publish_remote(
                incidents,
                extraction.get("text", ""),
                source,
                repeat=repeat,
            )
            self._sent.append(time.time())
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
        except PublishError as error:
            self._sent.append(time.time())
            queued = 0
            if error.retryable:
                queued = self._enqueue(
                    incidents,
                    extraction.get("text", ""),
                    source,
                    repeat,
                )
            self._write_outbox(
                {
                    "decision": "api_error" if error.retryable else "api_rejected",
                    "incidents": incidents,
                    "source": source,
                    "error": str(error),
                    "queued": queued,
                    "createdAt": datetime.now(timezone.utc).isoformat(),
                }
            )
            return {
                "published": 0,
                "queued": queued,
                "cleared": 0,
            }

    def flush_queue(self, limit: int = 5) -> dict[str, int]:
        if not self._live():
            return {"sent": 0, "failed": 0}
        sent = 0
        failed = 0
        while sent < limit and self._allow_send():
            item = self.queue.claim_due()
            if item is None:
                break
            source = {
                "id": item.get("source_id"),
                "station": item.get("station"),
                "frequency": item.get("frequency"),
                "segment": item.get("segment"),
            }
            try:
                incident = json.loads(item["incident"])
                if self._stale(source):
                    self.queue.complete(int(item["id"]))
                    self._write_outbox(
                        {
                            "decision": "stale_queue",
                            "incident": incident,
                            "source": source,
                            "createdAt": datetime.now(timezone.utc).isoformat(),
                        }
                    )
                    continue
                result = self._publish_remote(
                    [incident],
                    str(item.get("transcript") or ""),
                    source,
                    repeat=bool(item.get("repeat")),
                )
                self._sent.append(time.time())
                self.queue.complete(int(item["id"]))
                self._write_outbox(
                    {
                        "decision": "queue_api",
                        "incident": incident,
                        "source": source,
                        "result": result,
                        "createdAt": datetime.now(timezone.utc).isoformat(),
                    }
                )
                sent += 1
            except PublishError as error:
                self._sent.append(time.time())
                status = self.queue.fail(
                    int(item["id"]),
                    str(error),
                    error.retryable,
                )
                self._write_outbox(
                    {
                        "decision": "queue_api_error" if error.retryable
                        else "queue_api_rejected",
                        "item": item.get("id"),
                        "status": status,
                        "error": str(error),
                        "createdAt": datetime.now(timezone.utc).isoformat(),
                    }
                )
                failed += 1
            except (ValueError, TypeError, KeyError) as error:
                status = self.queue.fail(
                    int(item["id"]),
                    str(error),
                    False,
                )
                self._write_outbox(
                    {
                        "decision": "queue_api_rejected",
                        "item": item.get("id"),
                        "status": status,
                        "error": str(error),
                        "createdAt": datetime.now(timezone.utc).isoformat(),
                    }
                )
                failed += 1
        return {"sent": sent, "failed": failed}

    def queue_stats(self) -> dict:
        return self.queue.stats()
