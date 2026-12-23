import hashlib
import hmac
import json
import logging
import os
import shutil
import threading
import time
import urllib.request
import uuid
from collections import Counter
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import Body, FastAPI, File, Header, HTTPException, Request, Response, UploadFile
from starlette.concurrency import run_in_threadpool

from .net import force_ipv4

force_ipv4()

from .asr import AsrEngine
from .config import (
    GIB_BYTES,
    audio_retention_bytes,
    load_settings,
    validate_audio_retention_gb,
)
from .events import EventBus
from .gate import TrafficGate
from .incidents import IncidentStore, load_overrides
from .projection import IncidentProjection
from .remote_extract import build_extractor
from .geocode import (
    HCMC_BOUNDS,
    load_gazetteer,
    resolve_gazetteer_path,
)
from .hoststats import sample as host_resources
from .publish import Publisher
from .sources import load_sources
from .transcripts import TranscriptStore
from .worker import RadioWorker


LOGGER = logging.getLogger("radio.main")
_HEALTH_LOCK = threading.Lock()
_HEALTH_CACHE: dict[str, object] = {
    "at": 0.0,
    "body": b"",
    "payload": None,
    "etag": "",
}
_SOURCES_LOCK = threading.Lock()
_SOURCES_CACHE: dict[str, object] = {"at": 0.0, "payload": None}
_AUDIT_LOCK = threading.Lock()
_AUDIT_CACHE: dict[str, object] = {
    "mtime": None,
    "size": None,
    "payload": None,
}
_EVAL_LOCK = threading.Lock()
_EVAL_CACHE: dict[str, object] = {
    "mtime": None,
    "size": None,
    "historyMtime": None,
    "historySize": None,
    "payload": None,
}


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


def _settings_payload(worker) -> dict[str, object]:
    return {
        "audioRetentionGb": worker.audio_retention_gb(),
        "retention": worker.retention_stats(),
    }


def _apply_audio_retention(
    worker,
    payload: object,
    data_dir: str,
) -> dict[str, object]:
    if not isinstance(payload, dict):
        raise ValueError("settings payload must be an object")
    unknown = sorted(set(payload) - {"audioRetentionGb"})
    if unknown:
        raise ValueError(f"unsupported settings: {', '.join(unknown)}")
    if "audioRetentionGb" not in payload:
        raise ValueError("audioRetentionGb is required")
    value = validate_audio_retention_gb(payload["audioRetentionGb"])
    limit = audio_retention_bytes(value)
    stats = worker.retention_stats()
    retained = int(stats.get("bytes") or 0)
    disk_path = str(stats.get("path") or data_dir)
    try:
        free = int(shutil.disk_usage(disk_path).free)
    except OSError as error:
        raise ValueError("cannot determine available disk space") from error
    reserve_bytes = int(
        max(0.0, _env_float("RADIO_AUDIO_RETENTION_RESERVE_MB", 2048.0))
        * 1024
        * 1024
    )
    if limit > 0:
        available = retained + free - reserve_bytes
        if limit > retained and limit > available:
            raise ValueError(
                f"audioRetentionGb {value:g} exceeds available space "
                f"({max(0, available) / GIB_BYTES:.2f} GB)"
            )
    result = worker.set_audio_retention_gb(value)
    return {
        "audioRetentionGb": result.get(
            "audioRetentionGb",
            worker.audio_retention_gb(),
        ),
        "retention": result.get("retention", worker.retention_stats()),
        "pruned": result.get("pruned", {}),
    }


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = load_settings()
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    gazetteer_path = resolve_gazetteer_path(settings.gazetteer_path)
    gazetteer = load_gazetteer(gazetteer_path, HCMC_BOUNDS)
    asr = AsrEngine(settings)
    sources = load_sources(settings)
    store = TranscriptStore(settings)
    extractors = {}
    for source in sources:
        gate = TrafficGate(replace(
            settings,
            gate_config_path=source.gate_config_path,
        ))
        extractors[source.id] = build_extractor(
            settings,
            gazetteer,
            source.id,
            gate,
            store,
        )
    publisher = Publisher(settings)
    events = EventBus(settings)
    ward_names = gazetteer.ward_names()
    incidents = IncidentStore(
        settings,
        ward_names=ward_names,
        overrides=load_overrides(
            os.path.join(settings.data_dir, "location-overrides.json"),
        ),
    )
    projection = IncidentProjection(settings.data_dir)
    projection.sync(
        incidents.since(0, view="raw").get("incidents") or [],
        incidents.overrides,
    )
    def refresh_projection(store):
        store.reload_overrides_if_changed()
        projection.sync(
            store.since(0, view="raw").get("incidents") or [],
            store.overrides,
        )

    incidents.on_change = refresh_projection
    worker = RadioWorker(
        settings,
        asr,
        extractors,
        publisher,
        sources,
        events,
        incidents,
    )
    app.state.settings = settings
    app.state.gazetteer = gazetteer
    app.state.gazetteer_path = gazetteer_path
    app.state.asr = asr
    app.state.sources = sources
    app.state.extractors = extractors
    app.state.publisher = publisher
    app.state.events = events
    app.state.incidents = incidents
    app.state.projection = projection
    app.state.worker = worker
    worker.start()
    LOGGER.info(
        "radio pipeline ready mode=%s worker=%s dry_run=%s",
        settings.mode,
        settings.worker_enabled,
        settings.dry_run,
    )
    try:
        yield
    finally:
        worker.stop()


app = FastAPI(title="RoadAssist Radio Pipeline", lifespan=lifespan)


async def _save_upload(file: UploadFile) -> str:
    settings = app.state.settings
    os.makedirs(settings.uploads_dir, exist_ok=True)
    suffix = os.path.splitext(file.filename or "audio")[1] or ".audio"
    path = os.path.join(settings.uploads_dir, f"{uuid.uuid4().hex}{suffix}")
    with open(path, "wb") as handle:
        handle.write(await file.read())
    return path


def _provider_health(extractors: dict) -> dict:
    result: dict[str, dict] = {}
    for extractor in extractors.values():
        try:
            payload = extractor.health()
        except Exception:
            continue
        cooldown = int(payload.get("cooldownSeconds") or 0)
        for name, stats in (payload.get("providers") or {}).items():
            item = result.setdefault(name, {
                "calls": 0,
                "success": 0,
                "failures": 0,
                "cooldownSeconds": 0,
                "lastSuccessAt": None,
                "lastError": None,
                "timeouts": 0,
                "rateLimited": 0,
                "httpErrors": 0,
                "networkErrors": 0,
                "lastLatencyMs": None,
                "latencyMsP50": None,
                "latencyMsP95": None,
            })
            for key in (
                "calls",
                "success",
                "failures",
                "timeouts",
                "rateLimited",
                "httpErrors",
                "networkErrors",
            ):
                item[key] += int(stats.get(key) or 0)
            for key in ("lastLatencyMs", "latencyMsP50", "latencyMsP95"):
                if stats.get(key) is not None:
                    item[key] = stats[key]
            last_success = stats.get("lastSuccessAt")
            if last_success and (
                item["lastSuccessAt"] is None or
                last_success > item["lastSuccessAt"]
            ):
                item["lastSuccessAt"] = last_success
            if stats.get("lastError"):
                item["lastError"] = stats["lastError"]
        if cooldown > 0:
            gemini = result.setdefault("gemini", {
                "calls": 0,
                "success": 0,
                "failures": 0,
                "cooldownSeconds": 0,
                "lastSuccessAt": None,
                "lastError": None,
                "timeouts": 0,
                "rateLimited": 0,
                "httpErrors": 0,
                "networkErrors": 0,
                "lastLatencyMs": None,
                "latencyMsP50": None,
                "latencyMsP95": None,
            })
            gemini["cooldownSeconds"] = max(
                gemini["cooldownSeconds"],
                cooldown,
            )
    return result


def _moment(value) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def _today_health(incidents, timezone_name: str) -> dict:
    try:
        tz = ZoneInfo(timezone_name)
    except Exception:
        tz = timezone.utc
    local_now = datetime.now(tz)
    start = local_now.replace(
        hour=0,
        minute=0,
        second=0,
        microsecond=0,
    ).astimezone(timezone.utc)
    records = incidents.since(0, view="raw").get("incidents") or []
    now = datetime.now(timezone.utc)
    today = [
        record for record in records
        if (_moment(record.get("ts")) or datetime.min.replace(
            tzinfo=timezone.utc,
        )) >= start
    ]
    recent_cutoff = now - timedelta(minutes=60)
    recent = [
        record for record in records
        if (_moment(record.get("ts")) or datetime.min.replace(
            tzinfo=timezone.utc,
        )) >= recent_cutoff
    ]
    recent_fallback = sum(
        1 for record in recent if record.get("fallback")
    )
    types = Counter(str(record.get("type") or "?") for record in today)
    states = Counter(
        str(record.get("candidateState") or "?") for record in today
    )
    engines = Counter(str(record.get("engine") or "?") for record in today)
    precision = Counter(
        str(record.get("locationPrecision") or "none") for record in today
    )
    fallback = sum(1 for record in today if record.get("fallback"))
    fallback_reasons = Counter(
        str(record.get("fallbackReason") or "unspecified")
        for record in today
        if record.get("fallback")
    )
    def latency_percentile(key: str, fraction: float) -> float | None:
        values = []
        for record in today:
            value = record.get(key)
            if isinstance(value, (int, float)):
                values.append(float(value))
        if not values:
            return None
        values.sort()
        index = min(
            len(values) - 1,
            max(0, int(round((len(values) - 1) * fraction))),
        )
        return round(values[index], 1)
    return {
        "incidents": len(today),
        "engines": dict(engines),
        "precision": dict(precision),
        "extractionLatencyMsP50": latency_percentile("extractionLatencyMs", 0.5),
        "extractionLatencyMsP95": latency_percentile("extractionLatencyMs", 0.95),
        "resolverLatencyMsP50": latency_percentile("resolverLatencyMs", 0.5),
        "resolverLatencyMsP95": latency_percentile("resolverLatencyMs", 0.95),
        "fallback": fallback,
        "fallbackRate": round(fallback / len(today), 3) if today else 0.0,
        "fallbackReasons": dict(fallback_reasons),
        "recentWindowMinutes": 60,
        "recentIncidents": len(recent),
        "recentFallback": recent_fallback,
        "recentFallbackRate": (
            round(recent_fallback / len(recent), 3) if recent else 0.0
        ),
        "accident": types.get("ACCIDENT", 0),
        "congestion": types.get("CONGESTION", 0),
        "flood": types.get("FLOOD", 0),
        "obstruction": types.get("OBSTRUCTION", 0),
        "confirmed": states.get("confirmed", 0),
        "watch": states.get("watch", 0),
        "duplicate": states.get("duplicate", 0),
        "localDate": local_now.date().isoformat(),
    }


def _host_health() -> dict:
    try:
        with open("/proc/uptime", encoding="utf-8") as handle:
            uptime = float(handle.read().split()[0])
    except (OSError, ValueError):
        uptime = 0.0
    try:
        with open("/proc/sys/kernel/random/boot_id", encoding="utf-8") as handle:
            boot_id = handle.read().strip()
    except OSError:
        boot_id = None
    return {
        "bootId": boot_id,
        "bootAt": datetime.fromtimestamp(
            time.time() - uptime,
            tz=timezone.utc,
        ).isoformat(),
        "uptimeSeconds": round(uptime, 1),
    }


def _fetch_remote_health(
    url: str,
    cache: dict[str, object],
) -> dict | None:
    if not url:
        return None
    if url in cache:
        return cache[url]
    try:
        with urllib.request.urlopen(url, timeout=2.0) as response:
            payload = json.loads(response.read().decode("utf-8"))
        result = payload if isinstance(payload, dict) else {"status": "invalid"}
    except Exception as error:
        result = {"status": "offline", "error": str(error)[:200]}
    cache[url] = result
    return result


def _coral_health(cache: dict[str, object] | None = None) -> dict | None:
    url = os.getenv("RADIO_CORAL_HEALTH_URL", "").strip()
    return _fetch_remote_health(url, cache if cache is not None else {})


def _music_health(cache: dict[str, object] | None = None) -> dict | None:
    url = os.getenv("RADIO_MUSIC_HEALTH_URL", "").strip()
    return _fetch_remote_health(url, cache if cache is not None else {})


def _legacy_coral_alias(
    coral: dict | None,
    music: dict | None,
) -> dict | None:
    if isinstance(coral, dict) or not isinstance(music, dict):
        return coral
    backend = str(music.get("backend") or "").strip().lower()
    device = music.get("device")
    if backend == "coral" or (
        isinstance(device, dict) and device.get("present") is True
    ):
        return music
    return coral


def _gazetteer_health() -> dict:
    path = getattr(
        app.state,
        "gazetteer_path",
        app.state.settings.gazetteer_path,
    )
    try:
        stat = os.stat(path)
        modified = datetime.fromtimestamp(
            stat.st_mtime,
            tz=timezone.utc,
        )
        modified_at = modified.isoformat()
        age_seconds = round(
            max(0.0, (datetime.now(timezone.utc) - modified).total_seconds()),
            1,
        )
    except OSError:
        modified_at = None
        age_seconds = None
    summary = app.state.gazetteer.summary()
    return {
        "path": path,
        **summary,
        "modifiedAt": modified_at,
        "ageSeconds": age_seconds,
    }


def _health_payload() -> dict:
    settings = app.state.settings
    sources = app.state.worker.source_stats()
    latest = [
        source["last_segment_at"]
        for source in sources
        if source["last_segment_at"]
    ]
    first = app.state.extractors.get("voh3")
    if first is None and app.state.extractors:
        first = next(iter(app.state.extractors.values()))
    remote_cache: dict[str, object] = {}
    coral = _coral_health(remote_cache)
    music = _music_health(remote_cache)
    coral = _legacy_coral_alias(coral, music)
    return {
        "status": "ok",
        "mode": settings.mode,
        "worker_enabled": settings.worker_enabled,
        "worker_running": app.state.worker.running(),
        "capture_running": any(
            source["capture_running"] for source in sources
        ),
        "capture_last_segment_at": max(latest) if latest else None,
        "stream_configured": any(
            source["enabled"] for source in sources
        ),
        "active_windows": settings.active_windows,
        "dry_run": settings.dry_run,
        "publish_enabled": settings.publish_enabled,
        "publish_paused": os.path.exists(
            os.path.join(settings.data_dir, "pause_publish")
        ),
        "event_seq": app.state.events.latest_seq(),
        "incident_seq": app.state.incidents.latest_seq(),
        "projection_built_at": app.state.projection.meta().get("builtAt"),
        "asr": app.state.asr.health(),
        "extractor": first.health() if first is not None else {},
        "providers": _provider_health(app.state.extractors),
        "today": _today_health(
            app.state.incidents,
            settings.timezone,
        ),
        "host": {
            **_host_health(),
            "resources": host_resources(settings.data_dir, "/models"),
        },
        "coral": coral,
        "music": music,
        "workerMusic": app.state.worker.music_health(),
        "sources": sources,
        "gazetteer": _gazetteer_health(),
        "gazetteer_entries": app.state.gazetteer.entry_count(),
        "queue": app.state.worker.queue_stats(),
        "publishQueue": app.state.publisher.queue_stats(),
        "publish": app.state.publisher.publish_stats(),
        "storage": app.state.worker.storage_stats(),
        "settings": app.state.worker.settings_snapshot(),
        "retention": app.state.worker.retention_stats(),
        "evaluation": _evaluation_payload(settings.data_dir).get("summary"),
    }


def _get_health_payload() -> tuple[dict, bytes, str, bool]:
    ttl = max(0.0, _env_float("RADIO_HEALTH_CACHE_SECONDS", 5.0))
    now = time.monotonic()
    with _HEALTH_LOCK:
        payload = _HEALTH_CACHE["payload"]
        if (
            isinstance(payload, dict)
            and now - float(_HEALTH_CACHE["at"]) < ttl
        ):
            return (
                payload,
                _HEALTH_CACHE["body"],
                str(_HEALTH_CACHE["etag"]),
                False,
            )
        payload = _health_payload()
        body = json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        etag = '"' + hashlib.sha1(body).hexdigest() + '"'
        _HEALTH_CACHE.update({
            "at": time.monotonic(),
            "body": body,
            "payload": payload,
            "etag": etag,
        })
        return payload, body, etag, True


def _evaluation_summary(report: dict) -> dict:
    generated = report.get("generatedAt") if isinstance(report, dict) else None
    age_seconds = None
    if isinstance(generated, str):
        try:
            parsed = datetime.fromisoformat(generated.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            age_seconds = max(
                0,
                int((datetime.now(timezone.utc) - parsed).total_seconds()),
            )
        except ValueError:
            age_seconds = None
    summary_counts = (
        report.get("summary") if isinstance(report, dict) else {}
    )
    if not isinstance(summary_counts, dict):
        summary_counts = {}
    return {
        "available": bool(report),
        "verdict": report.get("verdict") if isinstance(report, dict) else None,
        "generatedAt": generated,
        "ageSeconds": age_seconds,
        "stale": age_seconds is None or age_seconds > 26 * 3600,
        "checks": dict(summary_counts),
        "failed": int(summary_counts.get("failed") or 0),
        "warned": int(summary_counts.get("warned") or 0),
    }


def _evaluation_payload(data_dir: str) -> dict:
    audit_dir = os.path.join(data_dir, "audit")
    latest_path = os.path.join(audit_dir, "eval-daily.json")
    history_path = os.path.join(audit_dir, "eval-history.jsonl")
    try:
        latest_stat = os.stat(latest_path)
    except OSError:
        return {
            "available": False,
            "report": {},
            "history": [],
            "summary": _evaluation_summary({}),
        }
    try:
        history_stat = os.stat(history_path)
        history_mtime = history_stat.st_mtime
        history_size = history_stat.st_size
    except OSError:
        history_mtime = None
        history_size = None
    with _EVAL_LOCK:
        cached = _EVAL_CACHE.get("payload")
        if (
            isinstance(cached, dict)
            and _EVAL_CACHE.get("mtime") == latest_stat.st_mtime
            and _EVAL_CACHE.get("size") == latest_stat.st_size
            and _EVAL_CACHE.get("historyMtime") == history_mtime
            and _EVAL_CACHE.get("historySize") == history_size
        ):
            return {
                **cached,
                "summary": _evaluation_summary(cached.get("report") or {}),
            }
    try:
        with open(latest_path, encoding="utf-8") as handle:
            report = json.load(handle)
    except (OSError, ValueError, json.JSONDecodeError):
        report = {}
    if not isinstance(report, dict):
        report = {}
    history = []
    try:
        with open(history_path, encoding="utf-8") as handle:
            for line in handle:
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(row, dict):
                    history.append(row)
    except OSError:
        history = []
    payload = {
        "available": bool(report),
        "report": report,
        "history": history[-60:],
        "summary": _evaluation_summary(report),
    }
    with _EVAL_LOCK:
        _EVAL_CACHE.update({
            "mtime": latest_stat.st_mtime,
            "size": latest_stat.st_size,
            "historyMtime": history_mtime,
            "historySize": history_size,
            "payload": payload,
        })
    return payload


def _invalidate_health_cache() -> None:
    with _HEALTH_LOCK:
        _HEALTH_CACHE.update({"at": 0.0, "payload": None})


def _summary_from_health(payload: dict) -> dict:
    sources = []
    for source in payload.get("sources") or []:
        if not isinstance(source, dict):
            continue
        sources.append({
            "id": source.get("id"),
            "name": source.get("name"),
            "frequency": source.get("frequency"),
            "enabled": source.get("enabled"),
            "windowState": source.get("windowState"),
            "offAirState": source.get("offAirState"),
            "capture_running": source.get("capture_running"),
            "capture_failures": source.get("capture_failures"),
            "capture_exits_last_hour": source.get("capture_exits_last_hour"),
            "capture_stalls_last_hour": source.get("capture_stalls_last_hour"),
            "last_capture_exit_at": source.get("last_capture_exit_at"),
            "last_capture_exit_reason": source.get("last_capture_exit_reason"),
            "last_segment_at": source.get("last_segment_at"),
            "last_error": source.get("last_error"),
            "queue": source.get("queue"),
            "cadence": source.get("cadence"),
            "metrics": source.get("metrics"),
        })
    return {
        "status": payload.get("status"),
        "mode": payload.get("mode"),
        "worker_enabled": payload.get("worker_enabled"),
        "worker_running": payload.get("worker_running"),
        "capture_running": payload.get("capture_running"),
        "capture_last_segment_at": payload.get("capture_last_segment_at"),
        "dry_run": payload.get("dry_run"),
        "publish_enabled": payload.get("publish_enabled"),
        "publish_paused": payload.get("publish_paused"),
        "event_seq": payload.get("event_seq"),
        "incident_seq": payload.get("incident_seq"),
        "projection_built_at": payload.get("projection_built_at"),
        "asr": payload.get("asr"),
        "extractor": payload.get("extractor"),
        "today": payload.get("today"),
        "host": payload.get("host"),
        "coral": payload.get("coral"),
        "music": payload.get("music"),
        "workerMusic": payload.get("workerMusic"),
        "sources": sources,
        "queue": payload.get("queue"),
        "publishQueue": payload.get("publishQueue"),
        "publish": payload.get("publish"),
        "gazetteer": payload.get("gazetteer"),
        "storage": payload.get("storage"),
        "settings": payload.get("settings"),
        "retention": payload.get("retention"),
        "evaluation": payload.get("evaluation"),
    }


@app.get("/health/live")
def health_live():
    return {
        "status": "ok",
        "time": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/health/summary")
def health_summary():
    payload, _body, _etag, _changed = _get_health_payload()
    return _summary_from_health(payload)


@app.get("/health")
def health(request: Request):
    _payload, body, etag, changed = _get_health_payload()
    if request.headers.get("if-none-match") == etag:
        return Response(
            status_code=304,
            headers={
                "ETag": etag,
                "Cache-Control": "no-store",
            },
        )
    return Response(
        content=body,
        media_type="application/json",
        headers={
            "ETag": etag,
            "Cache-Control": "no-store",
            "X-Health-Cache": "miss" if changed else "hit",
        },
    )


@app.get("/analytics/hotspots")
def analytics_hotspots(days: int = 7):
    from tools import hotspots as hotspot_report

    settings = app.state.settings
    window = max(1, min(int(days), 90))
    records = app.state.projection.records(0, view="raw").get(
        "incidents"
    ) or []
    return hotspot_report.build(
        settings.data_dir,
        window,
        settings.timezone,
        records,
    )


def _check_control(secret: str | None) -> None:
    expected = app.state.settings.control_secret
    if not expected:
        raise HTTPException(status_code=503, detail="Control API disabled")
    if not secret or not hmac.compare_digest(secret, expected):
        raise HTTPException(status_code=401, detail="Invalid control secret")


@app.get("/sources")
def source_list(
    x_radio_control: str | None = Header(default=None),
):
    _check_control(x_radio_control)
    now = time.monotonic()
    with _SOURCES_LOCK:
        payload = _SOURCES_CACHE["payload"]
        if isinstance(payload, dict) and now - float(_SOURCES_CACHE["at"]) < 2.0:
            return payload
    payload = {"sources": app.state.worker.source_stats()}
    with _SOURCES_LOCK:
        _SOURCES_CACHE.update({"at": time.monotonic(), "payload": payload})
    return payload


def _invalidate_sources_cache() -> None:
    with _SOURCES_LOCK:
        _SOURCES_CACHE.update({"at": 0.0, "payload": None})


@app.patch("/sources/{source_id}")
def source_update(
    source_id: str,
    payload: dict,
    x_radio_control: str | None = Header(default=None),
):
    _check_control(x_radio_control)
    enabled = payload.get("enabled")
    if not isinstance(enabled, bool):
        raise HTTPException(status_code=400, detail="enabled must be boolean")
    try:
        source = app.state.worker.set_source_enabled(source_id, enabled)
    except KeyError as error:
        raise HTTPException(status_code=404, detail="Unknown source") from error
    _invalidate_sources_cache()
    return {"source": source}


@app.post("/sources/{source_id}/restart")
def source_restart(
    source_id: str,
    x_radio_control: str | None = Header(default=None),
):
    _check_control(x_radio_control)
    try:
        source = app.state.worker.restart_source(source_id)
    except KeyError as error:
        raise HTTPException(status_code=404, detail="Unknown source") from error
    except RuntimeError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    _invalidate_sources_cache()
    return {"source": source}


@app.get("/events")
def event_list(
    after: int = 0,
    x_radio_control: str | None = Header(default=None),
):
    _check_control(x_radio_control)
    return app.state.events.since(max(0, after))


@app.get("/incidents")
def incident_list(
    after: int = 0,
    source: str | None = None,
    view: str = "grouped",
    x_radio_control: str | None = Header(default=None),
):
    _check_control(x_radio_control)
    if view not in {"grouped", "raw"}:
        raise HTTPException(status_code=400, detail="Invalid incident view")
    return app.state.projection.records(max(0, after), source, view)


@app.get("/audit")
def audit_report(
    x_radio_control: str | None = Header(default=None),
):
    _check_control(x_radio_control)
    path = os.path.join(
        app.state.settings.data_dir,
        "audit",
        "latest.json",
    )
    try:
        stat = os.stat(path)
    except OSError:
        return {"available": False, "report": {}}
    with _AUDIT_LOCK:
        if (
            _AUDIT_CACHE["mtime"] == stat.st_mtime
            and _AUDIT_CACHE["size"] == stat.st_size
            and isinstance(_AUDIT_CACHE["payload"], dict)
        ):
            return _AUDIT_CACHE["payload"]
    try:
        with open(path, encoding="utf-8") as handle:
            report = json.load(handle)
    except (OSError, ValueError, json.JSONDecodeError):
        return {"available": False, "report": {}}
    payload = {"available": True, "report": report}
    with _AUDIT_LOCK:
        _AUDIT_CACHE.update({
            "mtime": stat.st_mtime,
            "size": stat.st_size,
            "payload": payload,
        })
    return payload


@app.get("/audit/evaluation")
def evaluation_report(
    x_radio_control: str | None = Header(default=None),
):
    _check_control(x_radio_control)
    return _evaluation_payload(app.state.settings.data_dir)


@app.post("/publish/pause")
def publish_pause(
    x_radio_control: str | None = Header(default=None),
):
    _check_control(x_radio_control)
    path = os.path.join(app.state.settings.data_dir, "pause_publish")
    with open(path, "w", encoding="utf-8"):
        pass
    app.state.events.emit(
        "control",
        "publish",
        "Publishing paused",
        "warning",
    )
    return {"paused": True}


@app.post("/publish/resume")
def publish_resume(
    x_radio_control: str | None = Header(default=None),
):
    _check_control(x_radio_control)
    path = os.path.join(app.state.settings.data_dir, "pause_publish")
    try:
        os.unlink(path)
    except OSError:
        pass
    app.state.events.emit(
        "control",
        "publish",
        "Publishing resumed",
        "info",
    )
    return {"paused": False}


@app.get("/settings")
def settings_get(
    x_radio_control: str | None = Header(default=None),
):
    _check_control(x_radio_control)
    return {"ok": True, **_settings_payload(app.state.worker)}


@app.patch("/settings")
def settings_patch(
    payload: dict = Body(...),
    x_radio_control: str | None = Header(default=None),
):
    _check_control(x_radio_control)
    try:
        result = _apply_audio_retention(
            app.state.worker,
            payload,
            app.state.settings.data_dir,
        )
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    _invalidate_health_cache()
    app.state.events.emit(
        "control",
        "settings",
        f"Audio retention set to {float(result['audioRetentionGb']):g} GB",
        "info",
        audioRetentionGb=result["audioRetentionGb"],
    )
    return {"ok": True, **result}


@app.post("/transcribe")
async def transcribe(file: UploadFile = File(...)):
    path = await _save_upload(file)
    try:
        result = await run_in_threadpool(app.state.asr.transcribe, path)
        return result
    except Exception as error:
        LOGGER.exception("transcription failed")
        raise HTTPException(status_code=500, detail=str(error)) from error
    finally:
        if os.path.exists(path):
            os.unlink(path)


@app.post("/process")
async def process(file: UploadFile = File(...)):
    path = await _save_upload(file)
    try:
        result = await run_in_threadpool(app.state.worker.process_upload, path)
        return result
    except Exception as error:
        LOGGER.exception("processing failed")
        raise HTTPException(status_code=500, detail=str(error)) from error
    finally:
        if os.path.exists(path):
            os.unlink(path)


@app.get("/config")
def config():
    settings = app.state.settings
    return {
        "mode": settings.mode,
        "asr_backend": settings.asr_backend,
        "asr_model": settings.asr_model,
        "asr_device": settings.asr_device,
        "asr_compute_type": settings.asr_compute_type,
        "radio_api_configured": bool(
            settings.radio_api_url and settings.radio_api_secret
        ),
        "radio_config_file": settings.radio_config_file,
        "dry_run": settings.dry_run,
        "publish_enabled": settings.publish_enabled,
        "min_confidence": settings.min_confidence,
        "ttl_minutes": settings.ttl_minutes,
        "radius_meters": settings.radius_meters,
        "station": settings.station_name,
        "frequency": settings.station_frequency,
        "active_windows": settings.active_windows,
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        app,
        host="0.0.0.0",
        port=load_settings().port,
    )
