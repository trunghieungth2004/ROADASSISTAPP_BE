import logging
import os
import time
from datetime import datetime, timezone
from typing import Any

import httpx

from .config import Settings
from .dedupe import TranscriptDeduper
from .extract import Extractor, usable_matches
from .gate import GateDecision, TrafficGate
from .geocode import Gazetteer, component_span_meters
from .transcripts import TranscriptStore


LOGGER = logging.getLogger("radio.extract")
RETRY_ATTEMPTS = 1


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
                (httpx.ConnectError, httpx.ConnectTimeout),
            )
            if attempt + 1 >= attempts or not retryable:
                raise
            time.sleep(0.5 * (attempt + 1))
            continue
        if response.status_code >= 500 and attempt + 1 < attempts:
            time.sleep(0.5 * (attempt + 1))
            continue
        return response
    raise RuntimeError("radio extract retry exhausted")


class RemoteExtractor:
    def __init__(
        self,
        settings: Settings,
        gazetteer: Gazetteer,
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
        self._fallback_stats: dict[str, Any] = {
            "total": 0,
            "byReason": {},
            "lastAt": None,
        }

    @staticmethod
    def _new_provider_stats() -> dict[str, Any]:
        return {
            "calls": 0,
            "success": 0,
            "failures": 0,
            "lastSuccessAt": None,
            "lastError": None,
        }

    def _record_provider(
        self,
        provider: str,
        success: bool,
        error: str | None = None,
    ) -> None:
        stats = self._provider_stats.setdefault(
            provider,
            self._new_provider_stats(),
        )
        stats["calls"] += 1
        if success:
            stats["success"] += 1
            stats["lastSuccessAt"] = datetime.now(timezone.utc).isoformat()
            stats["lastError"] = None
        else:
            stats["failures"] += 1
            stats["lastError"] = error

    def _record_fallback(self, reason: str) -> None:
        self._fallback_stats["total"] = int(
            self._fallback_stats.get("total") or 0
        ) + 1
        reasons = self._fallback_stats.setdefault("byReason", {})
        reasons[reason] = int(reasons.get(reason) or 0) + 1
        self._fallback_stats["lastAt"] = datetime.now(
            timezone.utc
        ).isoformat()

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
        return [
            {
                "name": match.entry.name,
                "aliases": list(match.entry.aliases[:8]),
                "lat": match.entry.lat,
                "lng": match.entry.lng,
                "kind": match.entry.kind,
                "points": [
                    [lat, lng] for lat, lng in match.entry.points[:100]
                ],
                "components": [
                    [[lat, lng] for lat, lng in component[:100]]
                    for component in match.entry.components[:60]
                ],
                "ambiguous": match.entry.ambiguous,
                "generic": match.entry.generic,
                "inHcmc": match.entry.in_hcmc,
                "manual": match.entry.manual,
                "componentCount": match.entry.component_count(),
                "componentSpanMeters": (
                    round(component_span_meters(match.entry.components), 1)
                    if match.entry.component_count() > 1
                    else 0.0
                ),
            }
            for match in matches
        ]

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
        if time.monotonic() < self._cooldown_until:
            self.gate.record(False, gate.shadow)
            cooldown_payload = {
                **gate_payload,
                "action": "skip",
                "reason": "rate_limit_cooldown",
            }
            result = self._skipped(
                "rate limit cooldown",
                transcript,
                candidates,
                source,
                gate.shadow,
                gate.reason,
            )
            self._record(
                source,
                transcript,
                candidates,
                cooldown_payload,
                result,
                timing=timing,
            )
            return result
        body = {
            "source": source or {},
            "transcript": transcript,
            "candidates": candidates,
        }
        try:
            response = _post_with_retry(self.settings, body)
        except httpx.HTTPError as error:
            LOGGER.warning("radio extract API unreachable: %s", error)
            self._record_provider("gemini", False, str(error))
            self.gate.record(True, gate.shadow)
            result = self._skipped(
                "radio extract API unreachable",
                transcript,
                candidates,
                source,
                gate.shadow,
                gate.reason,
            )
            self._record(
                source,
                transcript,
                candidates,
                gate_payload,
                result,
                str(error),
                timing=timing,
            )
            return result
        if response.status_code == 429:
            LOGGER.warning("radio extract API rate limited")
            self._record_provider("gemini", False, "rate limited")
            cooldown = int(self.settings.radio_extract_cooldown_seconds)
            if cooldown > 0:
                self._cooldown_until = time.monotonic() + cooldown
            self.gate.record(True, gate.shadow)
            result = self._skipped(
                "Gemini rate limited",
                transcript,
                candidates,
                source,
                gate.shadow,
                gate.reason,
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
        if response.status_code >= 400:
            self._record_provider(
                "gemini",
                False,
                f"HTTP {response.status_code}",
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
            raise RuntimeError(
                f"radio extract API returned {response.status_code}: "
                f"{response.text[:300]}"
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
        engine = str(data.get("provider") or "gemini")
        fallback_reason = data.get("fallbackReason")
        if engine == "cloudflare" and isinstance(fallback_reason, str):
            self._record_provider("gemini", False, fallback_reason)
            self._record_fallback(fallback_reason)
        elif isinstance(fallback_reason, str) and fallback_reason:
            self._record_fallback(fallback_reason)
        self._record_provider(engine, True)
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
    gazetteer: Gazetteer,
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
