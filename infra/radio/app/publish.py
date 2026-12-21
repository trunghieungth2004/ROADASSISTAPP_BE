import json
import os
import re
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from typing import Any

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
        return heard.replace(tzinfo=timezone.utc)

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

    def _account_result(self, result: dict[str, Any]) -> None:
        now = datetime.now(timezone.utc).isoformat()
        self.queue.bump_stat("published", int(result.get("published", 0) or 0))
        self.queue.bump_stat(
            "duplicates",
            int(result.get("duplicates", 0) or 0),
        )
        self.queue.bump_stat("skipped", int(result.get("skipped", 0) or 0))
        self.queue.bump_stat("cleared", int(result.get("cleared", 0) or 0))
        self.queue.bump_stat("touched", int(result.get("touched", 0) or 0))
        self.queue.set_stat("last_success_at", now)
        self.queue.set_stat(
            "last_result",
            json.dumps({
                "published": int(result.get("published", 0) or 0),
                "duplicates": int(result.get("duplicates", 0) or 0),
                "cleared": int(result.get("cleared", 0) or 0),
                "skipped": int(result.get("skipped", 0) or 0),
                "touched": int(result.get("touched", 0) or 0),
            }),
        )

    def _account_error(self, error: BaseException | str) -> None:
        self.queue.bump_stat("api_errors")
        self.queue.set_stat(
            "last_attempt_at",
            datetime.now(timezone.utc).isoformat(),
        )
        self.queue.set_stat("last_error", str(error)[:500])

    def _publish_remote(
        self,
        incidents: list[dict[str, Any]],
        transcript: str,
        source: dict[str, Any],
        repeat: bool = False,
    ) -> dict[str, Any]:
        self.queue.bump_stat("api_calls")
        self.queue.set_stat(
            "last_attempt_at",
            datetime.now(timezone.utc).isoformat(),
        )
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
            self._account_error(error)
            raise PublishError(str(error), True) from error
        if response.status_code >= 400:
            message = (
                f"radio API returned {response.status_code}: "
                f"{response.text[:300]}"
            )
            self._account_error(message)
            retryable = response.status_code == 429 or response.status_code >= 500
            raise PublishError(message, retryable)
        try:
            payload = response.json()
        except ValueError as error:
            self._account_error("radio API returned invalid JSON")
            raise PublishError("radio API returned invalid JSON", True) from error
        data = payload.get("data", payload)
        if not isinstance(data, dict):
            result = {
                "published": 0,
                "duplicates": 0,
                "cleared": 0,
                "skipped": 0,
                "touched": 0,
            }
            self._account_result(result)
            return result
        result = data
        self._account_result(result)
        return result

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

    def _extraction_telemetry(self, extraction: dict[str, Any]) -> dict[str, Any]:
        return {
            "latencyMs": extraction.get("latencyMs"),
            "resolverLatencyMs": extraction.get("resolverLatencyMs"),
            "telemetry": extraction.get("telemetry"),
        }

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
                        "extractionTelemetry": self._extraction_telemetry(extraction),
                        "createdAt": datetime.now(timezone.utc).isoformat(),
                    }
                )
            self.queue.bump_stat("stale_dropped", len(incidents))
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
                        "extractionTelemetry": self._extraction_telemetry(extraction),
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
                    "extractionTelemetry": self._extraction_telemetry(extraction),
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
                    "extractionTelemetry": self._extraction_telemetry(extraction),
                    "createdAt": datetime.now(timezone.utc).isoformat(),
                }
            )
            return {
                "published": 0,
                "queued": queued,
                "cleared": 0,
            }

    def flush_queue(self, limit: int = 100) -> dict[str, int]:
        if not self._live():
            return {"sent": 0, "failed": 0}
        sent = 0
        failed = 0
        processed = 0
        while processed < limit and self._allow_send():
            groups = self.queue.claim_due_batch(
                limit=max(1, limit - processed),
            )
            if not groups:
                break
            for group in groups:
                items = group["items"]
                processed += len(items)
                group_source = {
                    "id": group.get("source_id"),
                    "station": group.get("station"),
                    "frequency": group.get("frequency"),
                    "segment": group.get("segment"),
                }
                if group.get("heard_at"):
                    group_source["heardAt"] = group.get("heard_at")
                stale_items = []
                live_items = []
                for item in items:
                    incident = None
                    try:
                        incident = json.loads(item["incident"])
                    except (TypeError, ValueError):
                        stale_items.append((item, None))
                        continue
                    source = dict(group_source)
                    if item.get("heard_at"):
                        source["heardAt"] = item.get("heard_at")
                    if self._stale(source):
                        stale_items.append((item, incident))
                    elif not isinstance(incident, dict) or not self._valid(incident):
                        stale_items.append((item, incident))
                    else:
                        live_items.append((item, incident, source))
                if stale_items:
                    stale_ids = [int(item["id"]) for item, _ in stale_items]
                    self.queue.expire(stale_ids, "stale queue item")
                    self.queue.bump_stat("stale_dropped", len(stale_ids))
                    for item, incident in stale_items:
                        self._write_outbox(
                            {
                                "decision": "stale_queue",
                                "incident": incident,
                                "source": dict(
                                    group_source,
                                    itemId=int(item["id"]),
                                ),
                                "createdAt": datetime.now(timezone.utc).isoformat(),
                            }
                        )
                if not live_items:
                    continue
                try:
                    valid_incidents = [incident for _, incident, _ in live_items]
                    first_source = live_items[0][2]
                    result = self._publish_remote(
                        valid_incidents,
                        str(group.get("transcript") or ""),
                        first_source,
                        repeat=bool(group.get("repeat")),
                    )
                    self._sent.append(time.time())
                    live_ids = [int(item["id"]) for item, _, _ in live_items]
                    self.queue.complete_many(live_ids)
                    self.queue.bump_stat("queue_sent", len(live_ids))
                    self._write_outbox(
                        {
                            "decision": "queue_api",
                            "incident": valid_incidents[0] if len(valid_incidents) == 1 else None,
                            "incidents": valid_incidents,
                            "source": first_source,
                            "result": result,
                            "createdAt": datetime.now(timezone.utc).isoformat(),
                        }
                    )
                    sent += len(live_ids)
                except PublishError as error:
                    statuses = []
                    for item, incident, source in live_items:
                        status = self.queue.fail(
                            int(item["id"]),
                            str(error),
                            error.retryable,
                        )
                        statuses.append(status)
                    self.queue.bump_stat("queue_failed", len(live_items))
                    failed += len(live_items)
                    self._write_outbox(
                        {
                            "decision": "queue_api_error" if error.retryable
                            else "queue_api_rejected",
                            "items": [
                                int(item["id"]) for item, _, _ in live_items
                            ],
                            "statuses": statuses,
                            "error": str(error),
                            "createdAt": datetime.now(timezone.utc).isoformat(),
                        }
                    )
                except (ValueError, TypeError, KeyError) as error:
                    for item, incident, source in live_items:
                        self.queue.fail(int(item["id"]), str(error), False)
                    self.queue.bump_stat("queue_failed", len(live_items))
                    failed += len(live_items)
                    self._write_outbox(
                        {
                            "decision": "queue_api_rejected",
                            "items": [
                                int(item["id"]) for item, _, _ in live_items
                            ],
                            "error": str(error),
                            "createdAt": datetime.now(timezone.utc).isoformat(),
                        }
                    )
        return {"sent": sent, "failed": failed}

    def queue_stats(self) -> dict:
        return self.queue.stats()

    def publish_stats(self) -> dict:
        raw = self.queue.get_stats()
        last_result = None
        if raw.get("last_result"):
            try:
                last_result = json.loads(raw["last_result"])
            except (TypeError, ValueError):
                last_result = None
        result = {
            "apiCalls": int(float(raw.get("api_calls", 0) or 0)),
            "apiErrors": int(float(raw.get("api_errors", 0) or 0)),
            "published": int(float(raw.get("published", 0) or 0)),
            "duplicates": int(float(raw.get("duplicates", 0) or 0)),
            "skipped": int(float(raw.get("skipped", 0) or 0)),
            "cleared": int(float(raw.get("cleared", 0) or 0)),
            "touched": int(float(raw.get("touched", 0) or 0)),
            "queued": int(float(raw.get("queued", 0) or 0)),
            "queueSent": int(float(raw.get("queue_sent", 0) or 0)),
            "queueFailed": int(float(raw.get("queue_failed", 0) or 0)),
            "staleDropped": int(float(raw.get("stale_dropped", 0) or 0)),
            "expired": int(float(raw.get("expired", 0) or 0)),
            "lastAttemptAt": raw.get("last_attempt_at"),
            "lastSuccessAt": raw.get("last_success_at"),
            "lastError": raw.get("last_error"),
            "lastResult": last_result,
        }
        return result
