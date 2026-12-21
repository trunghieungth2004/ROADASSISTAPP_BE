import hashlib
import hmac
import json
import logging
import os
import threading
import time
import urllib.request
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse

from app.geodb import GazetteerDB
from app.geocode import HCMC_BOUNDS
from app.resolver import resolve_location

LOGGER = logging.getLogger("radio.geo_resolver")
DEFAULT_CACHE_DIR = "/tmp/radio-gazetteer"
DEFAULT_REFRESH_SECONDS = 300.0
SPATIALITE_FILENAME = "hcmc_gazetteer.sqlite"


def fetch_json(url: str, timeout: int = 30) -> dict:
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "RoadAssistGeoResolver/1.0"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = json.load(response)
    if not isinstance(payload, dict):
        raise RuntimeError("manifest is not a JSON object")
    return payload


def download(url: str, path: Path, timeout: int = 120) -> None:
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "RoadAssistGeoResolver/1.0"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        with open(path, "wb") as handle:
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                handle.write(chunk)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def manifest_spatialite(manifest: dict) -> dict[str, Any]:
    fmt = str(manifest.get("format") or "").strip().lower()
    if fmt != "spatialite":
        raise RuntimeError(f"unsupported manifest format: {fmt or 'missing'}")
    descriptor = manifest.get("spatialite") or {}
    url = str(descriptor.get("url") or manifest.get("artifactUrl") or "").strip()
    digest = str(
        descriptor.get("sha256") or manifest.get("artifactSha256") or ""
    ).strip()
    size = descriptor.get("bytes", manifest.get("artifactBytes"))
    if not url or not digest:
        raise RuntimeError("manifest does not expose a spatialite artifact")
    return {
        "url": url,
        "sha256": digest,
        "bytes": int(size) if size is not None else None,
        "version": str(manifest.get("version") or ""),
        "filename": str(descriptor.get("filename") or SPATIALITE_FILENAME),
    }


class DatabaseManager:
    def __init__(self) -> None:
        self.manifest_url = (
            os.getenv("RADIO_GAZETTEER_MANIFEST_URL")
            or os.getenv("GAZETTEER_MANIFEST_URL")
            or ""
        ).strip()
        self.db_path = os.getenv("RADIO_GAZETTEER_DB_PATH", "").strip()
        self.cache_dir = Path(
            os.getenv("RADIO_GAZETTEER_CACHE_DIR", DEFAULT_CACHE_DIR)
        )
        self.refresh_seconds = float(
            os.getenv("RADIO_RESOLVER_REFRESH_SECONDS", DEFAULT_REFRESH_SECONDS)
        )
        self._lock = threading.RLock()
        self._db: GazetteerDB | None = None
        self._version = ""
        self._sha = ""
        self._path = ""
        self._next_check = 0.0
        self._error: str | None = None

    def info(self) -> dict[str, Any]:
        with self._lock:
            if self._db is None:
                return {
                    "loaded": False,
                    "error": self._error,
                }
            return {
                "loaded": True,
                "path": self._path,
                "sha256": self._sha,
                "version": self._version,
                "refreshSeconds": self.refresh_seconds,
                **self._db.summary(),
            }

    def _open_local(self) -> GazetteerDB:
        if not self.db_path:
            raise RuntimeError("RADIO_GAZETTEER_DB_PATH is not configured")
        path = Path(self.db_path)
        if not path.exists():
            raise RuntimeError(f"gazetteer database not found: {path}")
        return GazetteerDB(str(path), HCMC_BOUNDS)

    def _acquire_artifact(self) -> tuple[Path, str, str]:
        if not self.manifest_url:
            raise RuntimeError("RADIO_GAZETTEER_MANIFEST_URL is not configured")
        manifest = fetch_json(self.manifest_url)
        artifact = manifest_spatialite(manifest)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        target = self.cache_dir / f"{artifact['sha256']}.sqlite"
        if not target.exists():
            temporary = target.with_suffix(".tmp")
            try:
                download(artifact["url"], temporary)
                actual = sha256_file(temporary)
                if actual != artifact["sha256"]:
                    raise RuntimeError(
                        f"artifact checksum mismatch: {actual} != {artifact['sha256']}"
                    )
                if (
                    artifact["bytes"] is not None
                    and temporary.stat().st_size != artifact["bytes"]
                ):
                    raise RuntimeError("artifact size mismatch")
                os.replace(temporary, target)
            finally:
                temporary.unlink(missing_ok=True)
        else:
            if (
                artifact["bytes"] is not None
                and target.stat().st_size != artifact["bytes"]
            ):
                target.unlink(missing_ok=True)
                return self._acquire_artifact()
        return target, artifact["sha256"], artifact["version"]

    def refresh(self, force: bool = False) -> GazetteerDB:
        with self._lock:
            now = time.monotonic()
            if self._db is not None and not force and now < self._next_check:
                return self._db
            previous = self._db
            try:
                if self.db_path:
                    target = Path(self.db_path)
                    digest = sha256_file(target)
                    version = ""
                else:
                    target, digest, version = self._acquire_artifact()
                if (
                    self._db is not None
                    and not force
                    and digest == self._sha
                    and self._path == str(target)
                ):
                    self._next_check = now + self.refresh_seconds
                    return self._db
                database = GazetteerDB(str(target), HCMC_BOUNDS)
                self._db = database
                self._path = str(target)
                self._sha = digest
                self._version = version
                self._error = None
                self._next_check = now + self.refresh_seconds
                if previous is not None and previous is not database:
                    previous.close()
                return database
            except Exception as error:
                self._error = str(error)
                LOGGER.exception("failed to refresh gazetteer database")
                if self._db is not None and not force:
                    self._next_check = now + self.refresh_seconds
                    return self._db
                raise

    def get(self) -> GazetteerDB:
        return self.refresh(False)


def create_app(manager: DatabaseManager | None = None) -> FastAPI:
    db_manager = manager or DatabaseManager()

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        application.state.manager = db_manager
        try:
            db_manager.refresh(True)
        except Exception as error:
            LOGGER.error("initial gazetteer load failed: %s", error)
        yield
        with db_manager._lock:
            if db_manager._db is not None:
                db_manager._db.close()
                db_manager._db = None

    application = FastAPI(
        title="RoadAssist Radio Geo Resolver",
        lifespan=lifespan,
    )

    def check_secret(provided: str | None) -> None:
        expected = (os.getenv("RADIO_RESOLVER_SECRET") or "").strip()
        if not expected:
            return
        if not provided or not hmac.compare_digest(provided, expected):
            raise HTTPException(status_code=401, detail="unauthorized")

    @application.get("/health")
    def health() -> JSONResponse:
        database = db_manager.info()
        ok = bool(database.get("loaded"))
        return JSONResponse(
            status_code=200 if ok else 503,
            content={
                "status": "ok" if ok else "degraded",
                "service": "radio-geo-resolver",
                "database": database,
            },
        )

    @application.post("/resolve")
    def resolve(
        request: Request,
        payload: dict[str, Any] = Body(...),
        x_radio_resolver_secret: str | None = Header(default=None),
    ) -> dict[str, Any]:
        check_secret(x_radio_resolver_secret)
        transcript = payload.get("transcript")
        if not isinstance(transcript, str):
            raise HTTPException(status_code=422, detail="transcript is required")
        incident = payload.get("incident")
        if incident is None:
            incident = {
                key: value
                for key, value in payload.items()
                if key not in {"transcript", "source"}
            }
        if not isinstance(incident, dict):
            raise HTTPException(status_code=422, detail="incident must be an object")
        try:
            database = db_manager.get()
            result = resolve_location(database, transcript, incident)
        except Exception as error:
            LOGGER.exception("resolve failed")
            raise HTTPException(status_code=503, detail=str(error))
        return {
            "ok": True,
            "resolver": "spatialite",
            "version": db_manager._version,
            "result": result,
        }

    @application.post("/candidates")
    def candidates(
        payload: dict[str, Any] = Body(...),
        x_radio_resolver_secret: str | None = Header(default=None),
    ) -> dict[str, Any]:
        check_secret(x_radio_resolver_secret)
        transcript = payload.get("transcript")
        if not isinstance(transcript, str) or not transcript.strip():
            raise HTTPException(status_code=422, detail="transcript is required")
        try:
            limit = max(1, min(50, int(payload.get("limit") or 20)))
        except (TypeError, ValueError):
            limit = 20
        try:
            database = db_manager.get()
            matches = database.match(transcript, limit)
        except Exception as error:
            LOGGER.exception("candidate lookup failed")
            raise HTTPException(status_code=503, detail=str(error))
        results = []
        for match in matches:
            entry = match.entry
            entity_ids = list(dict.fromkeys(
                value for value in entry.entity_ids if value
            ))
            component_ids = list(dict.fromkeys(
                value for value in entry.component_ids if value
            ))
            results.append({
                "id": entity_ids[0] if len(entity_ids) == 1 else None,
                "name": entry.name,
                "kind": entry.kind,
                "lat": entry.lat,
                "lng": entry.lng,
                "aliases": list(entry.aliases[:8]),
                "entityIds": entity_ids,
                "componentIds": component_ids,
                "componentScopes": [
                    list(scope)
                    for scope in entry.component_scopes[:60]
                ],
                "ambiguous": entry.ambiguous,
                "generic": entry.generic,
                "inHcmc": entry.in_hcmc,
                "manual": entry.manual,
                "componentCount": entry.component_count(),
                "componentSpanMeters": round(entry.span_meters, 1),
                "trafficRelevant": bool(
                    getattr(entry, "traffic_relevant", True)
                ),
                "collisionCount": match.collision_count,
                "idfWeight": match.idf_weight,
                "matchMethod": match.match_method,
                "matchScore": round(match.match_score or match.score, 3),
                "matchMargin": round(match.match_margin, 3),
                "points": [
                    [lat, lng]
                    for lat, lng in _sample(entry.points, 100)
                ],
                "components": [
                    [[lat, lng] for lat, lng in _sample(component, 100)]
                    for component in entry.components[:60]
                ],
            })
        return {
            "ok": True,
            "resolver": "spatialite",
            "version": db_manager._version,
            "candidates": results,
        }

    return application


def _sample(points, limit: int = 100):
    if len(points) <= limit:
        return list(points)
    if limit <= 1:
        return [points[0]]
    step = (len(points) - 1) / (limit - 1)
    return [points[round(index * step)] for index in range(limit)]


app = create_app()
