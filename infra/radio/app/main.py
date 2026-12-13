import hmac
import json
import logging
import os
import time
import urllib.request
import uuid
from collections import Counter
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from fastapi import FastAPI, File, Header, HTTPException, UploadFile
from starlette.concurrency import run_in_threadpool

from .net import force_ipv4

force_ipv4()

from .asr import AsrEngine
from .config import load_settings
from .events import EventBus
from .gate import TrafficGate
from .incidents import IncidentStore, load_overrides
from .projection import IncidentProjection
from .remote_extract import build_extractor
from .geocode import HCMC_BOUNDS, Gazetteer, normalise
from .hoststats import sample as host_resources
from .publish import Publisher
from .sources import load_sources
from .transcripts import TranscriptStore
from .worker import RadioWorker


LOGGER = logging.getLogger("radio.main")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = load_settings()
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    gazetteer_path = settings.gazetteer_path
    if not os.path.exists(gazetteer_path):
        gazetteer_path = "/app/data/hcmc_gazetteer.json"
    if not os.path.exists(gazetteer_path):
        gazetteer_path = os.path.join(
            os.path.dirname(os.path.dirname(__file__)),
            "data",
            "hcmc_gazetteer.json",
        )
    gazetteer = Gazetteer(gazetteer_path, HCMC_BOUNDS)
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
    incidents = IncidentStore(
        settings,
        ward_names={
            normalise(entry.name)
            for entry in gazetteer.entries
            if entry.kind == "ward"
        },
        overrides=load_overrides(
            os.path.join(settings.data_dir, "location-overrides.json"),
        ),
    )
    projection = IncidentProjection(settings.data_dir)
    projection.rebuild(
        incidents.since(0, view="raw").get("incidents") or [],
        incidents.overrides,
    )
    def refresh_projection(store):
        store.reload_overrides_if_changed()
        projection.rebuild(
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
            })
            for key in ("calls", "success", "failures"):
                item[key] += int(stats.get(key) or 0)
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
    today = [
        record for record in records
        if (_moment(record.get("ts")) or datetime.min.replace(
            tzinfo=timezone.utc,
        )) >= start
    ]
    types = Counter(str(record.get("type") or "?") for record in today)
    states = Counter(
        str(record.get("candidateState") or "?") for record in today
    )
    engines = Counter(str(record.get("engine") or "?") for record in today)
    precision = Counter(
        str(record.get("locationPrecision") or "none") for record in today
    )
    return {
        "incidents": len(today),
        "engines": dict(engines),
        "precision": dict(precision),
        "fallback": sum(1 for record in today if record.get("fallback")),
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


def _coral_health() -> dict | None:
    url = os.getenv("RADIO_CORAL_HEALTH_URL", "").strip()
    if not url:
        return None
    try:
        with urllib.request.urlopen(url, timeout=0.8) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except Exception as error:
        return {"status": "offline", "error": str(error)[:200]}
    return payload if isinstance(payload, dict) else {"status": "invalid"}


def _music_health() -> dict | None:
    url = os.getenv("RADIO_MUSIC_HEALTH_URL", "").strip()
    if not url:
        return None
    try:
        with urllib.request.urlopen(url, timeout=0.8) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except Exception as error:
        return {"status": "offline", "error": str(error)[:200]}
    return payload if isinstance(payload, dict) else {"status": "invalid"}


@app.get("/health")
def health():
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
        "coral": _coral_health(),
        "music": _music_health(),
        "sources": sources,
        "gazetteer_entries": len(app.state.gazetteer.entries),
        "queue": app.state.worker.queue_stats(),
        "publishQueue": app.state.publisher.queue_stats(),
        "storage": app.state.worker.storage_stats(),
    }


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
    return {"sources": app.state.worker.source_stats()}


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
        with open(path, encoding="utf-8") as handle:
            report = json.load(handle)
    except (OSError, ValueError, json.JSONDecodeError):
        return {"available": False, "report": {}}
    return {"available": True, "report": report}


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
