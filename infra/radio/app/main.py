import hmac
import json
import logging
import os
import uuid
from contextlib import asynccontextmanager
from dataclasses import replace

from fastapi import FastAPI, File, Header, HTTPException, UploadFile
from starlette.concurrency import run_in_threadpool

from .net import force_ipv4

force_ipv4()

from .asr import AsrEngine
from .config import load_settings
from .events import EventBus
from .gate import TrafficGate
from .incidents import IncidentStore
from .remote_extract import build_extractor
from .geocode import HCMC_BOUNDS, Gazetteer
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
    gazetteer = Gazetteer(settings.gazetteer_path, HCMC_BOUNDS)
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
    incidents = IncidentStore(settings)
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
        "asr": app.state.asr.health(),
        "extractor": first.health() if first is not None else {},
        "sources": sources,
        "gazetteer_entries": len(app.state.gazetteer.entries),
        "queue": app.state.worker.queue_stats(),
        "storage": app.state.worker.storage_stats(),
    }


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
    return app.state.incidents.since(max(0, after), source, view)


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
