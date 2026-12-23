import logging
import math
import os
import time
from collections import Counter, deque
from datetime import datetime, timezone
from typing import Any

import httpx

from .config import Settings
from .dedupe import TranscriptDeduper
from .extract import Extractor, usable_matches
from .gate import GateDecision, TrafficGate
from .geocode import component_span_meters
from .transcripts import TranscriptStore


LOGGER = logging.getLogger("radio.extract")
RETRY_ATTEMPTS = 1
COMPONENT_SPAN_MAX_METERS = 500000.0
MAX_CANDIDATE_ENTITY_IDS = 120
MAX_CANDIDATE_COMPONENT_IDS = 120
MAX_CANDIDATE_SCOPES = 120
MAX_SCOPE_CODES = 10


class ExtractionError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        retryable: bool = True,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.status_code = status_code


def _sample_points(points, limit: int = 100):
    if len(points) <= limit:
        return list(points)
    if limit <= 1:
        return [points[0]]
    step = (len(points) - 1) / (limit - 1)
    return [points[round(index * step)] for index in range(limit)]


def _bounded_span(value: Any) -> float:
    try:
        span = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(span):
        return 0.0
    return max(0.0, min(span, COMPONENT_SPAN_MAX_METERS))


def _retry_attempts() -> int:
    try:
        value = int(os.getenv("RADIO_EXTRACT_RETRY_ATTEMPTS", str(RETRY_ATTEMPTS)))
    except ValueError:
        value = RETRY_ATTEMPTS
    return max(1, min(3, value))


def _post_with_retry(settings: Settings, body: dict[str, Any]):
    attempts = _retry_attempts()
    for attempt in range(attempts):
        try:
            response = httpx.post(
                settings.radio_extract_url,
                json=body,
                headers={"X-Radio-Secret": settings.radio_extract_secret},
                timeout=float(settings.radio_extract_timeout_seconds),
            )
        except httpx.HTTPError as error:
            retryable = isinstance(
                error,
                (
                    httpx.ConnectError,
                    httpx.ConnectTimeout,
                    httpx.ReadTimeout,
                    httpx.RemoteProtocolError,
                    httpx.NetworkError,
                ),
            )
            if attempt + 1 >= attempts or not retryable:
                raise
            time.sleep(0.5 * (attempt + 1))
            continue
        if (
            response.status_code in {429, 500, 502, 503, 504}
            and attempt + 1 < attempts
        ):
            delay = 0.5 * (attempt + 1)
            retry_after = response.headers.get("Retry-After") if hasattr(response, "headers") else None
            try:
                if retry_after is not None:
                    delay = max(delay, min(5.0, float(retry_after)))
            except (TypeError, ValueError):
                pass
            time.sleep(delay)
            continue
        return response
    raise RuntimeError("radio extract retry exhausted")


class RemoteExtractor:
    def __init__(
        self,
        settings: Settings,
        gazetteer: Any,
        source_id: str = "voh3",
        gate: TrafficGate | None = None,
        store: TranscriptStore | None = None,
    ):
        self.settings = settings
        self.gazetteer = gazetteer
        self.source_id = source_id
        self.gate = gate or TrafficGate(settings)
        self.store = store or TranscriptStore(settings)
        self.deduper = TranscriptDeduper(settings)
        self._cooldown_until = 0.0
        self._provider_stats = {
            "gemini": self._new_provider_stats(),
            "cloudflare": self._new_provider_stats(),
        }
        self._provider_latency: dict[str, deque[float]] = {
            "gemini": deque(maxlen=200),
            "cloudflare": deque(maxlen=200),
        }
        self._fallback_stats: dict[str, Any] = {
            "total": 0,
            "byReason": {},
            "lastAt": None,
            "lastReason": None,
        }
        self._resolver_stats: dict[str, Any] = {
            "engine": "spatialite",
            "lastSuccessAt": None,
            "lastError": None,
            "lastLatencyMs": None,
            "latencyMsP50": None,
            "latencyMsP95": None,
        }
        self._resolver_latency: deque[float] = deque(maxlen=200)
        self._gemini_circuit: dict[str, Any] = {}
        self._last_gemini_attempts = 0
        self._last_gemini_retries = 0

    @staticmethod
    def _new_provider_stats() -> dict[str, Any]:
        return {
            "calls": 0,
            "success": 0,
            "failures": 0,
            "lastSuccessAt": None,
            "lastError": None,
            "timeouts": 0,
            "rateLimited": 0,
            "httpErrors": 0,
            "networkErrors": 0,
            "errorsByType": {},
            "lastLatencyMs": None,
            "latencyMsP50": None,
            "latencyMsP95": None,
        }

    @staticmethod
    def _percentile(values: deque[float], fraction: float) -> float | None:
        if not values:
            return None
        ordered = sorted(values)
        index = min(
            len(ordered) - 1,
            max(0, int(round((len(ordered) - 1) * fraction))),
        )
        return round(float(ordered[index]), 1)

    def _record_provider(
        self,
        provider: str,
        success: bool,
        error: str | None = None,
        *,
        latency_ms: float | None = None,
        category: str | None = None,
    ) -> None:
        stats = self._provider_stats.setdefault(
            provider,
            self._new_provider_stats(),
        )
        stats["calls"] += 1
        if latency_ms is not None:
            samples = self._provider_latency.setdefault(
                provider,
                deque(maxlen=200),
            )
            samples.append(float(latency_ms))
            stats["lastLatencyMs"] = round(float(latency_ms), 1)
            stats["latencyMsP50"] = self._percentile(samples, 0.5)
            stats["latencyMsP95"] = self._percentile(samples, 0.95)
        if success:
            stats["success"] += 1
            stats["lastSuccessAt"] = datetime.now(timezone.utc).isoformat()
            stats["lastError"] = None
        else:
            stats["failures"] += 1
            stats["lastError"] = error
            if category:
                errors = stats.setdefault("errorsByType", {})
                errors[category] = int(errors.get(category) or 0) + 1
                if category == "timeout":
                    stats["timeouts"] += 1
                elif category == "rate_limited":
                    stats["rateLimited"] += 1
                elif category.startswith("http_"):
                    stats["httpErrors"] += 1
                elif category == "network":
                    stats["networkErrors"] += 1

    def _record_fallback(self, reason: str) -> None:
        self._fallback_stats["total"] = int(
            self._fallback_stats.get("total") or 0
        ) + 1
        reasons = self._fallback_stats.setdefault("byReason", {})
        reasons[reason] = int(reasons.get(reason) or 0) + 1
        self._fallback_stats["lastAt"] = datetime.now(
            timezone.utc
        ).isoformat()
        self._fallback_stats["lastReason"] = reason

    def health(self) -> dict[str, Any]:
        return {
            "engine": "gemini",
            "configured": bool(
                self.settings.radio_extract_url
                and self.settings.radio_extract_secret
            ),
            "cooldownSeconds": max(
                0,
                int(self._cooldown_until - time.monotonic()),
            ),
            "providers": {
                name: dict(stats)
                for name, stats in self._provider_stats.items()
            },
            "fallback": {
                "total": int(self._fallback_stats.get("total") or 0),
                "byReason": dict(self._fallback_stats.get("byReason") or {}),
                "lastAt": self._fallback_stats.get("lastAt"),
            },
            "resolver": dict(self._resolver_stats),
            "geminiCircuit": dict(self._gemini_circuit),
            "lastGeminiAttempts": self._last_gemini_attempts,
            "lastGeminiRetries": self._last_gemini_retries,
            "gate": self.gate.health(),
            "dedupe": self.deduper.health(),
            "transcripts": self.store.stats(self.source_id),
        }

    def _skipped(
        self,
        reason: str,
        transcript: str,
        candidates: list[dict[str, Any]],
        source: dict[str, Any] | None,
        shadow: bool = False,
        gate_reason: str | None = None,
    ) -> dict[str, Any]:
        decision = {
            "isTrafficIncident": False,
            "reason": reason,
        }
        request = {
            "source": source or {},
            "transcript": transcript,
            "incidents": [],
            "decision": decision,
        }
        return {
            "text": transcript,
            "incidents": [],
            "matches": [item["name"] for item in candidates],
            "engine": "gemini",
            "decision": decision,
            "request": request,
            "shadow": shadow,
            "gate": gate_reason,
            "gemini_called": False,
        }

    def _candidates(self, transcript: str) -> list[dict[str, Any]]:
        matches = usable_matches(self.gazetteer.match(transcript, 40), 20)
        result = []
        for match in matches:
            entry = match.entry
            span = entry.span_meters
            if span <= 0.0 and entry.component_count() > 1:
                span = component_span_meters(entry.components)
            span = _bounded_span(span)
            entity_ids = [
                str(value)[:160]
                for value in dict.fromkeys(
                    value for value in entry.entity_ids if value
                )
            ][:MAX_CANDIDATE_ENTITY_IDS]
            component_ids = [
                str(value)[:200]
                for value in dict.fromkeys(
                    value for value in entry.component_ids if value
                )
            ][:MAX_CANDIDATE_COMPONENT_IDS]
            component_scopes = [
                [str(code)[:40] for code in list(scope)[:MAX_SCOPE_CODES]]
                for scope in entry.component_scopes[:MAX_CANDIDATE_SCOPES]
            ]
            result.append({
                "id": entity_ids[0] if len(entity_ids) == 1 else None,
                "name": str(entry.name)[:200],
                "aliases": [str(value)[:200] for value in entry.aliases[:8]],
                "lat": entry.lat,
                "lng": entry.lng,
                "kind": str(entry.kind)[:40] if entry.kind else entry.kind,
                "points": [
                    [lat, lng]
                    for lat, lng in _sample_points(entry.points, 100)
                ],
                "components": [
                    [
                        [lat, lng]
                        for lat, lng in _sample_points(component, 100)
                    ]
                    for component in entry.components[:60]
                ],
                "entityIds": entity_ids,
                "componentIds": component_ids,
                "componentScopes": component_scopes,
                "ambiguous": entry.ambiguous,
                "generic": entry.generic,
                "inHcmc": entry.in_hcmc,
                "manual": entry.manual,
                "componentCount": entry.component_count(),
                "componentSpanMeters": round(span, 1),
                "trafficRelevant": bool(
                    getattr(entry, "traffic_relevant", True)
                ),
            })
        return result

    def _record(
        self,
        source: dict[str, Any] | None,
        transcript: str,
        candidates: list[dict[str, Any]],
        gate: dict[str, Any],
        result: dict[str, Any] | None,
        error: str | None = None,
        dedupe: dict[str, Any] | None = None,
        timing: dict[str, Any] | None = None,
    ) -> None:
        timing = timing or {}
        try:
            self.store.write(self.source_id, {
                "ts": datetime.now(timezone.utc).isoformat(),
                "source": self.source_id,
                "station": (source or {}).get("station"),
                "frequency": (source or {}).get("frequency"),
                "segment": (source or {}).get("segment"),
                "segmentStart": timing.get("segmentStart"),
                "segmentEnd": timing.get("segmentEnd"),
                "processedAt": timing.get("processedAt"),
                "durationSeconds": timing.get("durationSeconds"),
                "gapBeforeSeconds": timing.get("gapBeforeSeconds"),
                "text": transcript,
                "chars": len(transcript),
                "candidates": [
                    {
                        "name": item["name"],
                        "kind": item.get("kind"),
                    }
                    for item in candidates
                ],
                "gate": gate,
                "dedupe": dedupe or {"action": "none"},
                "gemini": (
                    None if result is None else {
                        "called": bool(result.get("gemini_called")),
                        "decision": result.get("decision"),
                        "incidents": result.get("incidents"),
                        "engine": result.get("engine"),
                        "fallbackReason": result.get("fallbackReason"),
                        "latencyMs": result.get("latencyMs"),
                        "resolverLatencyMs": result.get("resolverLatencyMs"),
                        "telemetry": result.get("telemetry"),
                    }
                ),
                "error": error,
            })
        except OSError:
            LOGGER.exception("failed to write transcript source=%s", self.source_id)

    def extract(
        self,
        transcript: str,
        source: dict[str, Any] | None = None,
        force: bool = False,
        timing: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not self.settings.radio_extract_url:
            raise RuntimeError("RADIO_EXTRACT_URL is not configured")
        if not self.settings.radio_extract_secret:
            raise RuntimeError("RADIO_EXTRACT_SECRET is not configured")
        if not transcript.strip():
            decision = {
                "isTrafficIncident": False,
                "reason": "Empty transcript",
            }
            request = {
                "source": source or {},
                "transcript": transcript,
                "incidents": [],
                "decision": decision,
            }
            result = {
                "text": transcript,
                "incidents": [],
                "matches": [],
                "engine": "gemini",
                "decision": decision,
                "request": request,
                "shadow": False,
                "gate": "empty",
                "gemini_called": False,
            }
            self.gate.record(False, False)
            self._record(
                source,
                transcript,
                [],
                {
                    "mode": self.gate.mode,
                    "action": "skip",
                    "reason": "empty",
                },
                result,
                timing=timing,
            )
            return result
        candidates = self._candidates(transcript)
        dedupe = None
        if not force:
            dedupe = self.deduper.check(transcript, candidates)
            if dedupe.action in {"duplicate", "repeat"}:
                self.gate.record(False)
                dedupe_payload = {
                    "action": dedupe.action,
                    "reason": dedupe.reason,
                    "similarity": dedupe.similarity,
                    "duplicateOf": dedupe.duplicate_of,
                }
                if dedupe.action == "repeat" and dedupe.incidents:
                    decision = {
                        "isTrafficIncident": True,
                        "reason": "Repeat of an earlier traffic incident",
                    }
                    request = {
                        "source": source or {},
                        "transcript": transcript,
                        "incidents": dedupe.incidents,
                        "decision": decision,
                    }
                    result = {
                        "text": transcript,
                        "incidents": dedupe.incidents,
                        "matches": [item["name"] for item in candidates],
                        "engine": "dedupe",
                        "decision": decision,
                        "request": request,
                        "shadow": False,
                        "gate": dedupe.reason,
                        "repeat": True,
                        "duplicate_of": dedupe.duplicate_of,
                        "gemini_called": False,
                    }
                    self.deduper.remember(
                        transcript,
                        str((source or {}).get("segment") or ""),
                        candidates,
                        dedupe.incidents,
                    )
                else:
                    result = self._skipped(
                        "duplicate transcript",
                        transcript,
                        candidates,
                        source,
                        False,
                        dedupe.reason,
                    )
                    result["duplicate_of"] = dedupe.duplicate_of
                self._record(
                    source,
                    transcript,
                    candidates,
                    {
                        "mode": self.gate.mode,
                        "action": "skip",
                        "reason": dedupe.reason,
                        "shadow": False,
                    },
                    result,
                    dedupe=dedupe_payload,
                    timing=timing,
                )
                return result
        gate = self.gate.evaluate(
            transcript,
            candidates,
            self.source_id,
            force=force or (
                dedupe is not None and dedupe.reason == "clear"
            ),
        )
        gate = self.gate.maybe_shadow(gate)
        gate_payload = {
            "mode": self.gate.mode,
            "action": gate.action,
            "reason": gate.reason,
            "shadow": gate.shadow,
            "score": gate.score,
        }
        if self.gate.mode == "enforce" and gate.action == "skip":
            self.gate.record(False, False)
            result = self._skipped(
                f"gate: {gate.reason}",
                transcript,
                candidates,
                source,
                False,
                gate.reason,
            )
            if not force:
                self.deduper.remember(
                    transcript,
                    str((source or {}).get("segment") or ""),
                    candidates,
                    [],
                )
            self._record(
                source,
                transcript,
                candidates,
                gate_payload,
                result,
                timing=timing,
            )
            return result
        if self.gate.mode not in {"off", "log_only", "enforce"}:
            gate = GateDecision(
                "call",
                "unknown_mode",
                False,
                gate.score,
            )
        body = {
            "source": source or {},
            "transcript": transcript,
            "candidates": candidates,
        }
        request_started = time.monotonic()
        try:
            response = _post_with_retry(self.settings, body)
        except httpx.HTTPError as error:
            latency_ms = (time.monotonic() - request_started) * 1000.0
            LOGGER.warning("radio extract API unreachable: %s", error)
            category = (
                "timeout"
                if isinstance(error, httpx.TimeoutException)
                else "network"
            )
            self._record_provider(
                "gemini",
                False,
                str(error),
                latency_ms=latency_ms,
                category=category,
            )
            self.gate.record(True, gate.shadow)
            result = self._skipped(
                "radio extract API unreachable",
                transcript,
                candidates,
                source,
                gate.shadow,
                gate.reason,
            )
            result["latencyMs"] = round(latency_ms, 1)
            result["errorCategory"] = category
            self._record(
                source,
                transcript,
                candidates,
                gate_payload,
                result,
                str(error),
                timing=timing,
            )
            raise ExtractionError(
                f"radio extract API unreachable: {error}",
                retryable=True,
                status_code=0,
            ) from error
        latency_ms = (time.monotonic() - request_started) * 1000.0
        if response.status_code == 429:
            LOGGER.warning("radio extract API rate limited")
            self._record_provider(
                "gemini",
                False,
                "rate limited",
                latency_ms=latency_ms,
                category="rate_limited",
            )
            self._cooldown_until = 0.0
            self.gate.record(True, gate.shadow)
            result = self._skipped(
                "Gemini rate limited",
                transcript,
                candidates,
                source,
                gate.shadow,
                gate.reason,
            )
            result["latencyMs"] = round(latency_ms, 1)
            self._record(
                source,
                transcript,
                candidates,
                gate_payload,
                result,
                "radio extract API rate limited",
                timing=timing,
            )
            raise ExtractionError(
                "radio extract API rate limited",
                retryable=True,
                status_code=429,
            )
        if response.status_code >= 400:
            status_category = (
                "http_5xx" if response.status_code >= 500 else "http_4xx"
            )
            if response.status_code >= 500:
                self._resolver_stats["lastError"] = f"HTTP {response.status_code}"
            self._record_provider(
                "gemini",
                False,
                f"HTTP {response.status_code}",
                latency_ms=latency_ms,
                category=status_category,
            )
            self.gate.record(True, gate.shadow)
            self._record(
                source,
                transcript,
                candidates,
                gate_payload,
                None,
                f"radio extract API returned {response.status_code}",
                timing=timing,
            )
            raise ExtractionError(
                f"radio extract API returned {response.status_code}: "
                f"{response.text[:300]}",
                retryable=response.status_code >= 500 or response.status_code in {408, 425},
                status_code=response.status_code,
            )
        self._cooldown_until = 0.0
        payload = response.json()
        data = payload.get("data", payload)
        if not isinstance(data, dict):
            raise RuntimeError("radio extract API returned an invalid body")
        incidents = data.get("incidents", [])
        if not isinstance(incidents, list):
            raise RuntimeError("radio extract API returned invalid incidents")
        decision = data.get("decision")
        request = {
            "source": data.get("source") or source or {},
            "transcript": str(data.get("transcript", transcript)),
            "incidents": incidents,
            "decision": decision,
        }
        circuit = data.get("geminiCircuit")
        if isinstance(circuit, dict):
            self._gemini_circuit = dict(circuit)
        attempts = data.get("geminiAttempts")
        if isinstance(attempts, (int, float)):
            self._last_gemini_attempts = int(attempts)
        retries = data.get("geminiRetries")
        if isinstance(retries, (int, float)):
            self._last_gemini_retries = int(retries)
        engine = str(data.get("provider") or "gemini")
        resolver_engine = str(data.get("resolverEngine") or "spatialite")
        self._resolver_stats["engine"] = resolver_engine
        self._resolver_stats["lastSuccessAt"] = datetime.now(timezone.utc).isoformat()
        self._resolver_stats["lastError"] = None
        resolver_latency = data.get("resolverLatencyMs")
        if isinstance(resolver_latency, (int, float)):
            self._resolver_latency.append(float(resolver_latency))
            self._resolver_stats["lastLatencyMs"] = round(
                float(resolver_latency), 1
            )
            self._resolver_stats["latencyMsP50"] = self._percentile(
                self._resolver_latency, 0.5
            )
            self._resolver_stats["latencyMsP95"] = self._percentile(
                self._resolver_latency, 0.95
            )
        fallback_reason = data.get("fallbackReason")
        if engine == "cloudflare" and isinstance(fallback_reason, str):
            self._record_provider(
                "gemini",
                False,
                fallback_reason,
                latency_ms=latency_ms,
                category=f"fallback_{fallback_reason}",
            )
            self._record_fallback(fallback_reason)
        elif isinstance(fallback_reason, str) and fallback_reason:
            self._record_fallback(fallback_reason)
        self._record_provider(engine, True, latency_ms=latency_ms)
        result = {
            "text": request["transcript"],
            "incidents": incidents,
            "matches": [item["name"] for item in candidates],
            "engine": engine,
            "decision": decision,
            "request": request,
            "shadow": gate.shadow,
            "gate": gate.reason,
            "gemini_called": True,
            "fallbackReason": fallback_reason,
            "latencyMs": round(latency_ms, 1),
            "resolverLatencyMs": resolver_latency,
            "telemetry": data.get("telemetry"),
        }
        self.gate.record(True, gate.shadow)
        if incidents or (
            isinstance(decision, dict) and
            decision.get("isTrafficIncident") is True
        ):
            self.gate.note_hit(self.source_id)
        if not force:
            self.deduper.remember(
                transcript,
                str((source or {}).get("segment") or ""),
                candidates,
                [] if gate.shadow else incidents,
            )
        self._record(
            source,
            transcript,
            candidates,
            gate_payload,
            result,
            timing=timing,
        )
        return result


def build_extractor(
    settings: Settings,
    gazetteer: Any,
    source_id: str = "voh3",
    gate: TrafficGate | None = None,
    store: TranscriptStore | None = None,
):
    if settings.radio_extractor == "gemini":
        return RemoteExtractor(
            settings,
            gazetteer,
            source_id,
            gate,
            store,
        )
    if settings.radio_extractor != "rules":
        raise RuntimeError(
            f"invalid RADIO_EXTRACTOR={settings.radio_extractor!r}"
        )
    return Extractor(settings, gazetteer)
