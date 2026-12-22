import json
import logging
import os
import httpx
import shutil
import subprocess
import tempfile
import threading
import time
from collections import deque
from datetime import datetime, timezone

from .asr import AsrEngine
from .capture import Segmenter, segment_start, segment_timing
from .config import (
    RuntimeSettings,
    Settings,
    audio_retention_bytes,
    validate_audio_retention_gb,
)
from .events import EventBus
from .incidents import IncidentStore
from .jobs import JobQueue
from .publish import Publisher
from .retention import (
    archive_audio,
    directory_stats,
    prune_failed,
    prune_outbox,
    prune_recent,
    prune_retained_audio,
    prune_segments,
    retained_audio_stats,
)
from .schedule import active_now, off_air_state, window_state
from .sources import SourceConfig, save_source_state


LOGGER = logging.getLogger("radio.worker")


def cleanup_temp_wavs(directory: str = "/tmp", max_age_seconds: float = 0) -> int:
    removed = 0
    try:
        names = os.listdir(directory)
    except OSError:
        return 0
    now = time.time()
    for name in names:
        if not name.lower().endswith(".wav"):
            continue
        path = os.path.join(directory, name)
        try:
            if max_age_seconds > 0 and now - os.path.getmtime(path) < max_age_seconds:
                continue
            if not os.path.isfile(path):
                continue
            os.unlink(path)
            removed += 1
        except OSError:
            continue
    if removed:
        LOGGER.info("removed %d stale temp wav files from %s", removed, directory)
    return removed


class RadioWorker:
    def __init__(
        self,
        settings: Settings,
        asr: AsrEngine,
        extractors: dict[str, object],
        publisher: Publisher,
        sources: list[SourceConfig],
        events: EventBus,
        incidents: IncidentStore,
    ):
        self.settings = settings
        self.runtime_settings = RuntimeSettings(
            settings.data_dir,
            getattr(settings, "audio_retention_gb", 0.0),
        )
        self.asr = asr
        self.extractors = extractors
        self.publisher = publisher
        self.events = events
        self.incidents = incidents
        self.sources = {source.id: source for source in sources}
        self.segmenters = {
            source.id: Segmenter(settings, source)
            for source in sources
        }
        self._enabled = {
            source.id: source.enabled
            for source in sources
        }
        self.queue = JobQueue(settings.queue_db)
        self.queue.recover()
        self._music_url = self._resolve_music_url()
        self._music_timeout = float(
            os.getenv("RADIO_MUSIC_TIMEOUT_SECONDS", "8") or 8
        )
        self._music_errors = 0
        self._music_error_times: deque[float] = deque(maxlen=128)
        self._music_consecutive_errors = 0
        self._music_last_error: str | None = None
        self._music_last_error_at: str | None = None
        self._music_last_success_at: str | None = None
        self._music_checked = 0
        self._music_skips = 0
        self._metrics: dict[str, dict[str, object]] = {
            source.id: {} for source in sources
        }
        if settings.data_dir == "/data":
            cleanup_temp_wavs("/tmp")
        self._previous_segment: dict[str, str | None] = {
            source.id: None for source in sources
        }
        self._last_segment_start: dict[str, datetime | None] = {
            source.id: None for source in sources
        }
        self._empty_streak: dict[str, int] = {
            source.id: 0 for source in sources
        }
        self._gap_events: dict[str, deque[float]] = {
            source.id: deque(maxlen=240) for source in sources
        }
        self._cadence: dict[str, dict[str, object]] = {
            source.id: {} for source in sources
        }
        self._last_retention = 0.0
        self._last_window_check = 0.0
        self._live = {
            source.id: active_now(settings, source)
            for source in sources
        }
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        directories = [
            settings.data_dir,
            settings.segments_dir,
            settings.processed_dir,
            settings.failed_dir,
            settings.outbox_dir,
            settings.uploads_dir,
            settings.transcript_dir,
            settings.recent_audio_dir,
            self._retained_audio_dir(),
        ]
        for source in sources:
            directories.extend([
                source.segments_dir,
                source.failed_dir,
                source.outbox_dir,
                source.transcripts_dir,
                source.recent_dir,
            ])
        for path in directories:
            os.makedirs(path, exist_ok=True)

    def start(self) -> None:
        if not self.settings.worker_enabled:
            return
        with self._lock:
            for source_id, enabled in self._enabled.items():
                if enabled and self._live.get(source_id, True):
                    self.segmenters[source_id].start()
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            for segmenter in self.segmenters.values():
                segmenter.stop()
        if self._thread is not None:
            self._thread.join(timeout=15)
        for source_id, path in list(self._previous_segment.items()):
            if path and not self.settings.keep_audio:
                self._remove(path)
                self._previous_segment[source_id] = None

    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def set_source_enabled(self, source_id: str, enabled: bool) -> dict:
        with self._lock:
            source = self.sources.get(source_id)
            if source is None:
                raise KeyError(source_id)
            self._enabled[source_id] = enabled
            self._live[source_id] = active_now(self.settings, source)
            segmenter = self.segmenters[source_id]
            if enabled:
                if self._live[source_id]:
                    segmenter.start()
            else:
                segmenter.stop()
                queued = self.queue.purge_pending(source_id)
                for path in queued:
                    self._remove(path)
                for name in os.listdir(source.segments_dir):
                    if name.lower().endswith((".mp3", ".wav", ".m4a")):
                        self._remove(os.path.join(source.segments_dir, name))
                previous = self._previous_segment.get(source_id)
                if previous:
                    self._remove(previous)
                    self._previous_segment[source_id] = None
            save_source_state(self.settings, self._enabled)
            self.events.emit(
                "control",
                "source",
                f"{source.name} {'enabled' if enabled else 'disabled'}",
                "info",
                sourceId=source.id,
                enabled=enabled,
            )
            return self.source_status(source_id)

    def restart_source(self, source_id: str) -> dict:
        with self._lock:
            source = self.sources.get(source_id)
            if source is None:
                raise KeyError(source_id)
            if not self._enabled.get(source_id, False):
                raise RuntimeError("Source is disabled")
            segmenter = self.segmenters[source_id]
            segmenter.stop()
            segmenter.start()
            self.events.emit(
                "control",
                "restart",
                f"{source.name} capture restarted",
                "info",
                sourceId=source.id,
            )
            return self.source_status(source_id)

    def source_status(self, source_id: str) -> dict:
        source = self.sources[source_id]
        segmenter = self.segmenters[source_id]
        extractor = self.extractors.get(source_id)
        health = {}
        if extractor is not None and hasattr(extractor, "health"):
            health = extractor.health()
        return {
            "id": source.id,
            "name": source.name,
            "frequency": source.frequency,
            "enabled": self._enabled.get(source.id, False),
            "windowState": window_state(self.settings, source),
            "offAirState": off_air_state(self.settings, source),
            "capture_running": segmenter.running(),
            "capture_failures": segmenter.failures(),
            "capture_exits_last_hour": segmenter.exits_last_hour(),
            "capture_stalls_last_hour": segmenter.stalls_last_hour(),
            "last_capture_exit_at": segmenter.last_exit_at(),
            "last_capture_exit_reason": segmenter.last_exit_reason(),
            "stream_url_candidates": len(segmenter.urls()),
            "last_segment_at": segmenter.last_segment_at(),
            "last_error": segmenter.last_error(),
            "queue": self.queue.stats(source.id),
            "cadence": self._cadence_status(source.id),
            "metrics": dict(self._metrics.get(source.id) or {}),
            "storage": {
                "segments": directory_stats(source.segments_dir),
                "failed": directory_stats(
                    source.failed_dir,
                    suffixes=None,
                ),
                "recent": directory_stats(source.recent_dir),
            },
            "extractor": health,
        }

    def _gap_warn_seconds(self) -> int:
        segment = int(getattr(self.settings, "segment_seconds", 30))
        return max(
            int(self.settings.gap_warn_seconds),
            int(segment * 1.5),
        )

    def _cadence_status(self, source_id: str) -> dict[str, object]:
        moment = time.time()
        gaps = [
            value for value in self._gap_events.get(source_id, ())
            if moment - value <= 3600
        ]
        cadence = dict(self._cadence.get(source_id) or {})
        empty_streak = int(self._empty_streak.get(source_id, 0))
        gap = cadence.get("gapBeforeSeconds")
        source = getattr(self, "sources", {}).get(source_id)
        off_air = off_air_state(self.settings, source)
        alert = None
        if isinstance(gap, (int, float)) and gap > self._gap_warn_seconds():
            alert = "gap"
        elif empty_streak >= max(1, self.settings.empty_streak_warn):
            alert = "empty"
        if off_air != "live" and alert == "empty":
            alert = None
        cadence.update({
            "gapsLastHour": len(gaps),
            "emptyStreak": empty_streak,
            "gapWarnSeconds": self._gap_warn_seconds(),
            "emptyStreakWarn": self.settings.empty_streak_warn,
            "windowState": window_state(self.settings, source),
            "offAirState": off_air,
            "alert": alert,
        })
        return cadence

    def source_stats(self) -> list[dict]:
        return [
            self.source_status(source_id)
            for source_id in self.sources
        ]

    def queue_stats(self, source_id: str | None = None) -> dict:
        return self.queue.stats(source_id)

    def _retained_audio_dir(self) -> str:
        configured = str(
            getattr(self.settings, "retained_audio_dir", "") or ""
        ).strip()
        if configured:
            return configured
        data_dir = str(getattr(self.settings, "data_dir", "") or ".").strip()
        return os.path.join(data_dir or ".", "retained-audio")

    def audio_retention_gb(self) -> float:
        runtime = getattr(self, "runtime_settings", None)
        if runtime is not None:
            return runtime.audio_retention_gb()
        try:
            value = float(
                getattr(self.settings, "audio_retention_gb", 0.0) or 0.0
            )
        except (TypeError, ValueError):
            return 0.0
        return max(0.0, value)

    def _retention_limit_bytes(self) -> int:
        return audio_retention_bytes(self.audio_retention_gb())

    def settings_snapshot(self) -> dict[str, object]:
        runtime = getattr(self, "runtime_settings", None)
        if runtime is not None:
            return runtime.snapshot()
        return {"audioRetentionGb": round(self.audio_retention_gb(), 4)}

    def retention_stats(self) -> dict[str, object]:
        stats = retained_audio_stats(self._retained_audio_dir())
        gb = self.audio_retention_gb()
        limit = audio_retention_bytes(gb)
        return {
            **stats,
            "audioRetentionGb": round(gb, 4),
            "limitBytes": limit,
            "enabled": gb > 0,
            "path": self._retained_audio_dir(),
        }

    def _archive_audio(self, path: str, source_id: str) -> str | None:
        if self.audio_retention_gb() <= 0:
            return None
        target = archive_audio(path, self._retained_audio_dir(), source_id)
        if target is not None:
            self._prune_retained_audio()
        return target

    def _prune_retained_audio(self) -> dict[str, int]:
        return prune_retained_audio(
            self._retained_audio_dir(),
            max_bytes=self._retention_limit_bytes(),
        )

    def set_audio_retention_gb(self, value: float) -> dict[str, object]:
        validated = validate_audio_retention_gb(value)
        runtime = getattr(self, "runtime_settings", None)
        if runtime is None:
            data_dir = str(
                getattr(self.settings, "data_dir", ".") or "."
            )
            runtime = RuntimeSettings(data_dir, validated)
            self.runtime_settings = runtime
        runtime.set_audio_retention_gb(validated)
        pruned = self._prune_retained_audio()
        return {
            "audioRetentionGb": runtime.audio_retention_gb(),
            "pruned": pruned,
            "retention": self.retention_stats(),
        }

    def storage_stats(self) -> dict[str, dict[str, int]]:
        segments = {
            "count": 0,
            "bytes": 0,
            "zeroBytes": 0,
            "oldestAgeSeconds": 0,
        }
        failed = {
            "count": 0,
            "bytes": 0,
            "zeroBytes": 0,
            "oldestAgeSeconds": 0,
        }
        for source in self.sources.values():
            segment = directory_stats(source.segments_dir)
            failure = directory_stats(
                source.failed_dir,
                suffixes=None,
            )
            for key in ("count", "bytes", "zeroBytes"):
                segments[key] += segment[key]
                failed[key] += failure[key]
            segments["oldestAgeSeconds"] = max(
                segments["oldestAgeSeconds"],
                segment["oldestAgeSeconds"],
            )
            failed["oldestAgeSeconds"] = max(
                failed["oldestAgeSeconds"],
                failure["oldestAgeSeconds"],
            )
        return {"segments": segments, "failed": failed}

    @staticmethod
    def _resolve_music_url() -> str:
        enabled = os.getenv("RADIO_MUSIC_GATE", "").strip().lower()
        if enabled not in {"1", "true", "on", "yes"}:
            return ""
        url = os.getenv("RADIO_MUSIC_URL", "").strip()
        if url:
            return url
        health = os.getenv("RADIO_MUSIC_HEALTH_URL", "").strip()
        if health.endswith("/health"):
            return health[:-7] + "/score"
        return ""

    def music_health(self) -> dict:
        now = time.time()
        error_times = getattr(self, "_music_error_times", ())
        recent = sum(
            1 for moment in error_times if now - moment <= 3600
        )
        return {
            "enabled": bool(getattr(self, "_music_url", "")),
            "url": getattr(self, "_music_url", ""),
            "timeoutSeconds": getattr(self, "_music_timeout", 8.0),
            "checked": getattr(self, "_music_checked", 0),
            "skipped": getattr(self, "_music_skips", 0),
            "errors": getattr(self, "_music_errors", 0),
            "errorsLastHour": recent,
            "consecutiveErrors": getattr(
                self,
                "_music_consecutive_errors",
                0,
            ),
            "lastError": getattr(self, "_music_last_error", None),
            "lastErrorAt": getattr(self, "_music_last_error_at", None),
            "lastSuccessAt": getattr(
                self,
                "_music_last_success_at",
                None,
            ),
        }

    def _record_music_error(self, message: str) -> None:
        now = time.time()
        self._music_errors = int(getattr(self, "_music_errors", 0)) + 1
        self._music_consecutive_errors = int(
            getattr(self, "_music_consecutive_errors", 0)
        ) + 1
        error_times = getattr(self, "_music_error_times", None)
        if error_times is None:
            error_times = deque(maxlen=128)
            self._music_error_times = error_times
        error_times.append(now)
        self._music_last_error = message[:300]
        self._music_last_error_at = datetime.fromtimestamp(
            now,
            timezone.utc,
        ).isoformat()

    def _record_music_success(self) -> None:
        self._music_consecutive_errors = 0
        self._music_last_success_at = datetime.now(timezone.utc).isoformat()

    def _skip_music(self, path: str, source_id: str, job_id: int) -> bool:
        if not self._music_url:
            return False
        self._music_checked += 1
        try:
            response = httpx.post(
                self._music_url,
                json={
                    "path": path,
                    "source_id": source_id,
                },
                timeout=self._music_timeout,
            )
        except httpx.HTTPError as error:
            self._record_music_error(str(error))
            LOGGER.warning(
                "music gate unavailable source=%s error=%s",
                source_id,
                error,
            )
            return False
        if response.status_code >= 400:
            self._record_music_error(f"HTTP {response.status_code}")
            LOGGER.warning(
                "music gate rejected source=%s status=%s",
                source_id,
                response.status_code,
            )
            return False
        try:
            payload = response.json()
        except ValueError:
            self._record_music_error("invalid JSON")
            LOGGER.warning("music gate returned invalid JSON source=%s", source_id)
            return False
        if not isinstance(payload, dict):
            self._record_music_error("invalid payload")
            return False
        self._record_music_success()
        if payload.get("musicOnly") is not True or payload.get("mode") != "skip":
            return False
        timing = segment_timing(path, self.settings.segment_seconds)
        start_value = timing.get("segmentStart")
        if isinstance(start_value, str):
            try:
                start = datetime.fromisoformat(start_value)
            except ValueError:
                start = None
            if start is not None:
                previous = self._previous_start(source_id, start)
                if previous is not None:
                    gap = (start - previous).total_seconds()
                    if gap > 0:
                        timing["gapBeforeSeconds"] = round(gap, 3)
                self._last_segment_start[source_id] = start
        self._cadence[source_id] = {
            "segmentStart": timing.get("segmentStart"),
            "segmentEnd": timing.get("segmentEnd"),
            "processedAt": timing.get("processedAt"),
            "durationSeconds": timing.get("durationSeconds"),
            "gapBeforeSeconds": timing.get("gapBeforeSeconds"),
            "lastGapSeconds": timing.get("gapBeforeSeconds"),
        }
        self._music_skips += 1
        self.queue.skip(job_id)
        self._remove(path)
        self.events.emit(
            source_id,
            "decision",
            "music gate skipped",
            "muted",
            segment=os.path.basename(path),
            incidents=0,
            gate="music_skip",
        )
        LOGGER.info(
            "segment %s source=%s skipped=music",
            os.path.basename(path),
            source_id,
        )
        return True

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._retention_if_due()
                self._window_if_due()
                try:
                    self.publisher.flush_queue()
                except Exception:
                    LOGGER.exception("publish queue flush failed")
                for source_id, enabled in list(self._enabled.items()):
                    if enabled and self._live.get(source_id, True):
                        self._scan_segments(source_id)
                job = self.queue.claim(self.settings.job_claim_grace_seconds)
                if job is None:
                    for source_id in self.sources:
                        self._expire_previous(source_id)
                    self._stop.wait(2)
                    continue
                path = str(job["path"])
                source_id = str(job.get("source_id") or "voh3")
                try:
                    if not os.path.exists(path):
                        raise FileNotFoundError(path)
                    if self._skip_music(path, source_id, int(job["id"])):
                        continue
                    self.process_file(path, source_id, keep=True)
                    self.queue.complete(int(job["id"]))
                    previous = self._previous_segment.get(source_id)
                    if (
                        previous and
                        previous != path and
                        not self.settings.keep_audio
                    ):
                        self._remove(previous)
                    self._previous_segment[source_id] = path
                except Exception as error:
                    LOGGER.exception(
                        "segment processing failed source=%s",
                        source_id,
                    )
                    retryable = bool(getattr(error, "retryable", True))
                    max_attempts = 3 if retryable else 1
                    if self.queue.fail(
                        int(job["id"]),
                        str(error),
                        max_attempts=max_attempts,
                    ):
                        self._move_failed(path, source_id)
                    self._stop.wait(2)
            except Exception:
                LOGGER.exception("worker cycle failed")
                self._stop.wait(5)

    def _window_if_due(self) -> None:
        current = time.monotonic()
        if current - self._last_window_check < 30:
            return
        self._last_window_check = current
        for source_id, source in self.sources.items():
            if not self._enabled.get(source_id):
                continue
            live = active_now(self.settings, source)
            if live == self._live.get(source_id, True):
                continue
            self._live[source_id] = live
            segmenter = self.segmenters[source_id]
            if live:
                segmenter.start()
                self.events.emit(
                    source_id,
                    "window",
                    f"{source.name} capture window opened",
                    "info",
                )
            else:
                segmenter.stop()
                self._purge_source(source_id)
                self.events.emit(
                    source_id,
                    "window",
                    f"{source.name} capture window closed",
                    "info",
                )

    def _purge_source(self, source_id: str) -> None:
        keep = self.queue.active_paths(source_id)
        for path in self.queue.purge_pending(source_id):
            if path not in keep:
                self._remove(path)
        source = self.sources.get(source_id)
        if source is not None:
            for name in os.listdir(source.segments_dir):
                if not name.lower().endswith((".mp3", ".wav", ".m4a")):
                    continue
                path = os.path.join(source.segments_dir, name)
                if path not in keep:
                    self._remove(path)
        previous = self._previous_segment.get(source_id)
        if previous and previous not in keep and not self.settings.keep_audio:
            self._remove(previous)
            self._previous_segment[source_id] = None

    def _retention_if_due(self) -> None:
        interval = max(0, self.settings.retention_sweep_seconds)
        if interval <= 0:
            return
        current = time.monotonic()
        if current - self._last_retention < interval:
            return
        self._last_retention = current
        for source_id, source in self.sources.items():
            keep = self.queue.active_paths(source_id)
            previous = self._previous_segment.get(source_id)
            if previous:
                keep.add(previous)
            try:
                segments = prune_segments(
                    source.segments_dir,
                    max_files=self.settings.segments_max_files,
                    max_bytes=self.settings.segments_max_bytes,
                    zero_grace_seconds=(
                        self.settings.segments_zero_grace_seconds
                    ),
                    active_grace_seconds=(
                        self.settings.segment_seconds
                        + self.settings.segment_finalize_seconds
                    ),
                    keep_paths=keep,
                )
                failed = prune_failed(
                    source.failed_dir,
                    max_files=self.settings.failed_max_files,
                    max_age_days=self.settings.failed_max_age_days,
                )
                recent = prune_recent(
                    source.recent_dir,
                    max_age_minutes=self.settings.recent_audio_minutes,
                    max_bytes=self.settings.recent_audio_max_bytes,
                )
                outbox = prune_outbox(source.outbox_dir)
                if (
                    segments["deleted"] or
                    failed["deleted"] or
                    recent["deleted"] or
                    outbox["deleted"]
                ):
                    LOGGER.info(
                        "retention pruned source=%s segments=%d failed=%d "
                        "recent=%d outbox=%d freed=%d bytes",
                        source_id,
                        segments["deleted"],
                        failed["deleted"],
                        recent["deleted"],
                        outbox["deleted"],
                        segments["freedBytes"]
                        + failed["freedBytes"]
                        + recent["freedBytes"]
                        + outbox["freedBytes"],
                    )
            except Exception:
                LOGGER.exception(
                    "retention sweep failed source=%s",
                    source_id,
                )
        try:
            retained = self._prune_retained_audio()
            if retained["deleted"]:
                LOGGER.info(
                    "retention pruned retained_audio=%d freed=%d bytes",
                    retained["deleted"],
                    retained["freedBytes"],
                )
        except Exception:
            LOGGER.exception("retained audio retention sweep failed")

    def _scan_segments(self, source_id: str) -> None:
        source = self.sources[source_id]
        try:
            names = sorted(os.listdir(source.segments_dir))
        except OSError:
            return
        paths = [
            os.path.join(source.segments_dir, name)
            for name in names
            if name.lower().endswith((".mp3", ".wav", ".m4a"))
        ]
        if not paths:
            return
        now = time.time()
        newest = paths[-1]
        for path in paths:
            try:
                stat = os.stat(path)
            except OSError:
                continue
            if stat.st_size <= 0:
                continue
            age = now - stat.st_mtime
            if path == newest:
                if age < (
                    self.settings.segment_seconds
                    + self.settings.segment_finalize_seconds
                ):
                    continue
            elif age < 2:
                continue
            self.queue.enqueue(
                path,
                source_id=source_id,
                priority=source.priority,
            )

    def _remove(self, path: str) -> None:
        try:
            os.unlink(path)
        except OSError:
            pass

    def _previous_start(
        self,
        source_id: str,
        start: datetime,
    ) -> datetime | None:
        previous = self._last_segment_start.get(source_id)
        if previous is not None:
            return previous if previous < start else None
        source = self.sources.get(source_id)
        if source is None:
            return None
        latest = None
        for directory in (source.recent_dir, source.segments_dir):
            try:
                names = os.listdir(directory)
            except OSError:
                continue
            for name in names:
                candidate = segment_start(name)
                if candidate is None or candidate >= start:
                    continue
                if latest is None or candidate > latest:
                    latest = candidate
        return latest

    def _retain_recent(self, path: str, source_id: str) -> None:
        source = self.sources.get(source_id)
        if source is None or not source.recent_dir:
            return
        try:
            if os.path.getsize(path) <= 0:
                return
        except OSError:
            return
        os.makedirs(source.recent_dir, exist_ok=True)
        target = os.path.join(source.recent_dir, os.path.basename(path))
        if os.path.exists(target):
            return
        try:
            os.link(path, target)
            return
        except OSError:
            pass
        try:
            shutil.copy2(path, target)
        except OSError:
            LOGGER.exception(
                "recent audio retention failed source=%s",
                source_id,
            )

    def _empty_like(self, text: str, extraction: dict) -> bool:
        gate = str(extraction.get("gate") or "")
        decision = extraction.get("decision")
        reason = ""
        if isinstance(decision, dict):
            reason = str(decision.get("reason") or "")
        return (
            not text.strip() or
            gate in {"empty", "too_short"} or
            reason in {"Empty transcript", "gate: empty", "gate: too_short"}
        )

    def _note_cadence(
        self,
        source_id: str,
        timing: dict[str, object],
        text: str,
        extraction: dict,
    ) -> int:
        start_value = timing.get("segmentStart")
        start = None
        if isinstance(start_value, str):
            try:
                start = datetime.fromisoformat(start_value)
            except ValueError:
                start = None
        gap_value = timing.get("gapBeforeSeconds")
        gap = float(gap_value) if isinstance(gap_value, (int, float)) else None
        if gap is not None and gap > self._gap_warn_seconds():
            self._gap_events[source_id].append(time.time())
            self.events.emit(
                source_id,
                "gap",
                f"{gap:.0f}s gap before segment",
                "warning",
                segment=os.path.basename(str(timing.get("file") or "")),
                gapSeconds=round(gap, 3),
            )
        if self._empty_like(text, extraction):
            streak = self._empty_streak.get(source_id, 0) + 1
        else:
            streak = 0
        self._empty_streak[source_id] = streak
        warn = max(1, self.settings.empty_streak_warn)
        if streak > 0 and streak % warn == 0:
            self.events.emit(
                source_id,
                "empty_streak",
                f"{streak} consecutive empty or too-short segments",
                "warning",
                emptyStreak=streak,
            )
        if start is not None:
            previous_start = self._last_segment_start.get(source_id)
            if previous_start is None or start > previous_start:
                self._last_segment_start[source_id] = start
        cadence = {
            "segmentStart": timing.get("segmentStart"),
            "segmentEnd": timing.get("segmentEnd"),
            "processedAt": timing.get("processedAt"),
            "durationSeconds": timing.get("durationSeconds"),
            "gapBeforeSeconds": timing.get("gapBeforeSeconds"),
            "lastGapSeconds": gap,
        }
        self._cadence[source_id] = cadence
        return streak

    def _expire_previous(self, source_id: str) -> None:
        previous = self._previous_segment.get(source_id)
        if previous is None or self.settings.keep_audio:
            return
        try:
            age = time.time() - os.path.getmtime(previous)
        except OSError:
            self._previous_segment[source_id] = None
            return
        if age > self.settings.segment_seconds * 2:
            self._remove(previous)
            self._previous_segment[source_id] = None

    def _overlap_path(self, path: str, source_id: str) -> str:
        overlap = self.settings.segment_overlap_seconds
        previous = self._previous_segment.get(source_id)
        if (
            overlap <= 0
            or previous is None
            or previous == path
            or not os.path.exists(previous)
        ):
            return path
        handle, target = tempfile.mkstemp(suffix=".wav")
        os.close(handle)
        command = [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-sseof",
            f"-{overlap}",
            "-i",
            previous,
            "-i",
            path,
            "-filter_complex",
            "[0:a][1:a]concat=n=2:v=0:a=1[out]",
            "-map",
            "[out]",
            "-ar",
            "16000",
            "-ac",
            "1",
            target,
        ]
        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=120,
            )
        except (OSError, subprocess.SubprocessError):
            LOGGER.warning(
                "overlap audio concat failed source=%s",
                source_id,
                exc_info=True,
            )
            self._remove(target)
            return path
        if completed.returncode != 0:
            self._remove(target)
            return path
        return target

    def _move_failed(self, path: str, source_id: str) -> None:
        source = self.sources.get(source_id)
        if source is None:
            return
        os.makedirs(source.failed_dir, exist_ok=True)
        self._archive_audio(path, source_id)
        target = os.path.join(source.failed_dir, os.path.basename(path))
        try:
            shutil.move(path, target)
        except OSError:
            LOGGER.exception("failed segment move failed source=%s", source_id)

    def _source(self, path: str, source_id: str) -> dict[str, object]:
        source = self.sources.get(source_id)
        heard = datetime.now(timezone.utc)
        try:
            heard = datetime.fromtimestamp(
                os.stat(path).st_mtime,
                tz=timezone.utc,
            )
        except OSError:
            pass
        return {
            "station": source.name if source else "Upload",
            "frequency": source.frequency if source else "",
            "heardAt": heard.isoformat(),
            "segment": os.path.basename(path),
        }

    def _finish(self, path: str, keep: bool) -> None:
        if keep:
            return
        try:
            os.unlink(path)
        except OSError:
            pass

    def _publishable_record(self, record: dict) -> bool:
        if record.get("publishable"):
            return True
        if not record.get("cleared"):
            return False
        if str(record.get("type") or "").upper() not in {
            "ACCIDENT",
            "FLOOD",
            "OBSTRUCTION",
            "CONGESTION",
        }:
            return False
        if record.get("outOfScope") or record.get("overrideReject"):
            return False
        if record.get("outsideRegionCue"):
            return False
        if record.get("locationQuality") == "generic":
            return False
        try:
            if float(record.get("confidence") or 0) < self.settings.min_confidence:
                return False
        except (TypeError, ValueError):
            return False
        return True

    def process_file(
        self,
        path: str,
        source_id: str,
        keep: bool = False,
    ) -> dict[str, object]:
        if not active_now(self.settings, self.sources.get(source_id)):
            self._finish(path, self.settings.keep_audio or keep)
            return {"skipped": "inactive_window", "file": path}
        process_started = time.monotonic()
        try:
            queue_wait = max(0.0, time.time() - os.path.getmtime(path))
        except OSError:
            queue_wait = 0.0
        timing = segment_timing(path, self.settings.segment_seconds)
        timing["file"] = os.path.basename(path)
        start_value = timing.get("segmentStart")
        if isinstance(start_value, str):
            try:
                start = datetime.fromisoformat(start_value)
            except ValueError:
                start = None
            if start is not None:
                previous = self._previous_start(source_id, start)
                if previous is not None:
                    gap = (start - previous).total_seconds()
                    if gap > 0:
                        timing["gapBeforeSeconds"] = round(gap, 3)
        self._retain_recent(path, source_id)
        audio_path = self._overlap_path(path, source_id)
        try:
            asr_started = time.monotonic()
            asr_result = self.asr.transcribe(audio_path)
            asr_latency = time.monotonic() - asr_started
            timing["processedAt"] = datetime.now(timezone.utc).isoformat()
            source = self._source(path, source_id)
            extractor = self.extractors.get(source_id)
            if extractor is None:
                raise RuntimeError(f"no extractor for source {source_id}")
            text = str(asr_result.get("text", ""))
            extract_started = time.monotonic()
            extraction = extractor.extract(
                text,
                source=source,
                timing=timing,
            )
            extraction_latency = time.monotonic() - extract_started
            publish_latency = 0.0
            empty_streak = self._note_cadence(
                source_id,
                timing,
                text,
                extraction,
            )
            recorded = []
            if not extraction.get("shadow") and not extraction.get("repeat"):
                recorded = self.incidents.record(
                    source_id,
                    source,
                    os.path.basename(path),
                    text,
                    extraction,
                    timing=timing,
                )
                if recorded:
                    self.events.emit(
                        source_id,
                        "incident",
                        ", ".join(
                            str(item.get("type"))
                            for item in recorded
                        ),
                        "success",
                        segment=os.path.basename(path),
                        incidents=len(recorded),
                    )
            if extraction.get("shadow"):
                publish_result = {
                    "published": 0,
                    "queued": 0,
                    "cleared": 0,
                    "shadow": True,
                }
            else:
                raw_incidents = [
                    item
                    for item in extraction.get("incidents") or []
                    if isinstance(item, dict)
                ]
                if extraction.get("repeat") or not raw_incidents:
                    publish_incidents = raw_incidents if extraction.get("repeat") else []
                elif recorded:
                    publish_incidents = [
                        raw
                        for raw, record in zip(raw_incidents, recorded)
                        if self._publishable_record(record)
                    ]
                else:
                    publish_incidents = []
                filtered = dict(extraction)
                filtered["incidents"] = publish_incidents
                if publish_incidents:
                    publish_started = time.monotonic()
                    publish_result = self.publisher.publish(filtered, source)
                    publish_latency = time.monotonic() - publish_started
                else:
                    publish_result = {
                        "published": 0,
                        "queued": 0,
                        "cleared": 0,
                        "filtered": len(raw_incidents),
                    }
            decision = extraction.get("decision") or {}
            incidents = extraction.get("incidents") or []
            reason = ""
            if isinstance(decision, dict):
                reason = str(decision.get("reason") or "")
            if not reason:
                reason = str(extraction.get("gate") or "processed")
            severity = "info"
            if extraction.get("shadow"):
                severity = "warning"
            elif incidents:
                severity = "success"
            elif reason.startswith("gate:"):
                severity = "muted"
            self.events.emit(
                source_id,
                "decision",
                reason[:300],
                severity,
                segment=os.path.basename(path),
                incidents=len(incidents),
                gate=extraction.get("gate"),
                shadow=bool(extraction.get("shadow")),
                repeat=bool(extraction.get("repeat")),
                gapSeconds=timing.get("gapBeforeSeconds"),
                emptyStreak=empty_streak,
            )
            processing_lag = None
            end_value = timing.get("segmentEnd")
            if isinstance(end_value, str):
                try:
                    end_moment = datetime.fromisoformat(
                        end_value.replace("Z", "+00:00")
                    )
                    if end_moment.tzinfo is None:
                        end_moment = end_moment.replace(tzinfo=timezone.utc)
                    processing_lag = max(
                        0.0,
                        (
                            datetime.now(timezone.utc) - end_moment
                        ).total_seconds(),
                    )
                except ValueError:
                    processing_lag = None
            metrics = {
                "queueWaitSeconds": round(queue_wait, 3),
                "asrLatencySeconds": round(asr_latency, 3),
                "extractionLatencySeconds": round(extraction_latency, 3),
                "publishLatencySeconds": round(publish_latency, 3),
                "processingLagSeconds": (
                    round(processing_lag, 3)
                    if processing_lag is not None else None
                ),
                "totalProcessingSeconds": round(
                    time.monotonic() - process_started,
                    3,
                ),
            }
            self._metrics[source_id] = metrics
            result = {
                "file": os.path.basename(path),
                "asr": asr_result,
                "extraction": extraction,
                "publish": publish_result,
                "source": source,
                "timing": timing,
                "metrics": metrics,
            }
            LOGGER.info(
                "segment %s source=%s decision=%s incidents=%d",
                os.path.basename(path),
                source_id,
                extraction.get("decision"),
                len(extraction.get("incidents") or []),
            )
            self._archive_audio(path, source_id)
            self._finish(path, self.settings.keep_audio or keep)
            return result
        except Exception as error:
            self.events.emit(
                source_id,
                "error",
                str(error)[:300],
                "error",
                segment=os.path.basename(path),
            )
            self.write_json({
                "decision": "error",
                "file": os.path.basename(path),
                "source": source_id,
                "error": str(error),
                "createdAt": datetime.now(timezone.utc).isoformat(),
            })
            raise
        finally:
            if audio_path != path:
                self._remove(audio_path)

    def process_upload(self, path: str) -> dict[str, object]:
        asr_result = self.asr.transcribe(path)
        source = {
            "station": "Upload",
            "frequency": "",
            "heardAt": datetime.now(timezone.utc).isoformat(),
            "segment": os.path.basename(path),
        }
        extractor = self.extractors.get("voh3")
        if extractor is None:
            extractor = next(iter(self.extractors.values()))
        extraction = extractor.extract(
            str(asr_result.get("text", "")),
            source=source,
            force=True,
        )
        publish_result = self.publisher.publish(extraction, source)
        return {
            "file": os.path.basename(path),
            "asr": asr_result,
            "extraction": extraction,
            "publish": publish_result,
            "source": source,
        }

    def write_json(self, payload: dict[str, object]) -> str:
        path = os.path.join(
            self.settings.outbox_dir,
            f"result-{int(time.time() * 1000)}.json",
        )
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
        return path
