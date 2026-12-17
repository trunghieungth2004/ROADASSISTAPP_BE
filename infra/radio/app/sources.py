import json
import os
import re
import tempfile
from dataclasses import dataclass

from .config import Settings


SOURCE_ID = re.compile(r"^[a-z0-9-]{3,60}$")


@dataclass(frozen=True)
class SourceConfig:
    id: str
    name: str
    frequency: str
    url: str
    enabled: bool
    priority: int
    gate_config_path: str
    segments_dir: str
    failed_dir: str
    outbox_dir: str
    capture_log: str
    transcripts_dir: str
    recent_dir: str = ""
    windows: str = ""
    off_air: str = ""
    quiet: str = ""
    fallback_urls: tuple[str, ...] = ()


def _read_json(path: str) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            value = json.load(handle)
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, json.JSONDecodeError):
        return {}


def _source_dirs(settings: Settings, source_id: str) -> dict[str, str]:
    recent_dir = os.path.join(settings.recent_audio_dir, source_id)
    if source_id == "voh3":
        return {
            "segments_dir": settings.segments_dir,
            "failed_dir": settings.failed_dir,
            "outbox_dir": settings.outbox_dir,
            "capture_log": os.path.join(settings.data_dir, "capture.log"),
            "recent_dir": recent_dir,
        }
    base = os.path.join(settings.data_dir, "sources", source_id)
    return {
        "segments_dir": os.path.join(base, "segments"),
        "failed_dir": os.path.join(base, "failed"),
        "outbox_dir": os.path.join(base, "outbox"),
        "capture_log": os.path.join(settings.data_dir, f"capture-{source_id}.log"),
        "recent_dir": recent_dir,
    }


def _gate_path(settings: Settings, value: str, source_id: str) -> str:
    name = value.strip() or f"gate-{source_id}.json"
    base = os.path.dirname(settings.gate_config_path) or "/config"
    if os.path.isabs(name):
        return name
    return os.path.join(base, name)


def _state(settings: Settings) -> dict:
    data = _read_json(settings.source_state_path)
    sources = data.get("sources")
    return sources if isinstance(sources, dict) else {}


def load_sources(settings: Settings) -> list[SourceConfig]:
    config = _read_json(settings.sources_config_path)
    raw_sources = config.get("sources")
    if not isinstance(raw_sources, list):
        raw_sources = []
    if not raw_sources and settings.stream_url:
        raw_sources = [{
            "id": "voh3",
            "name": settings.station_name,
            "frequency": settings.station_frequency,
            "url": settings.stream_url,
            "enabled": True,
            "priority": 10,
            "gate": "gate.json",
        }]
    state = _state(settings)
    sources: list[SourceConfig] = []
    seen: set[str] = set()
    for raw in raw_sources:
        if not isinstance(raw, dict):
            continue
        source_id = str(raw.get("id", "")).strip().lower()
        if not SOURCE_ID.match(source_id) or source_id in seen:
            continue
        url = str(raw.get("url", "")).strip()
        if not url.startswith(("http://", "https://")):
            continue
        seen.add(source_id)
        fallback_urls: list[str] = []
        raw_fallback = raw.get("fallback_urls")
        if isinstance(raw_fallback, str):
            fallback_urls.extend(
                item.strip()
                for item in raw_fallback.split(",")
                if item.strip()
            )
        elif isinstance(raw_fallback, list):
            fallback_urls.extend(
                str(item).strip()
                for item in raw_fallback
                if str(item).strip()
            )
        single_fallback = str(raw.get("fallback_url", "")).strip()
        if single_fallback:
            fallback_urls.append(single_fallback)
        fallback_urls = [
            candidate
            for candidate in dict.fromkeys(fallback_urls)
            if candidate.startswith(("http://", "https://"))
            and candidate != url
        ]
        dirs = _source_dirs(settings, source_id)
        enabled = bool(raw.get("enabled", False))
        override = state.get(source_id)
        if isinstance(override, dict) and isinstance(
            override.get("enabled"),
            bool,
        ):
            enabled = override["enabled"]
        sources.append(SourceConfig(
            id=source_id,
            name=str(raw.get("name", source_id)).strip() or source_id,
            frequency=str(raw.get("frequency", "")).strip(),
            url=url,
            enabled=enabled,
            priority=int(raw.get("priority", 0)),
            gate_config_path=_gate_path(
                settings,
                str(raw.get("gate", "")),
                source_id,
            ),
            segments_dir=dirs["segments_dir"],
            failed_dir=dirs["failed_dir"],
            outbox_dir=dirs["outbox_dir"],
            capture_log=dirs["capture_log"],
            transcripts_dir=os.path.join(settings.transcript_dir, source_id),
            recent_dir=dirs["recent_dir"],
            windows=str(raw.get("windows", "")).strip(),
            off_air=str(raw.get("off_air", "")).strip(),
            quiet=str(raw.get("quiet", "")).strip(),
            fallback_urls=tuple(fallback_urls),
        ))
    return sources


def save_source_state(settings: Settings, states: dict[str, bool]) -> None:
    path = settings.source_state_path
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    payload = {"sources": {
        source_id: {"enabled": enabled}
        for source_id, enabled in states.items()
    }}
    handle, temporary = tempfile.mkstemp(
        dir=directory,
        prefix=".source-state-",
        text=True,
    )
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as output:
            json.dump(payload, output, ensure_ascii=False, indent=2)
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except OSError:
            pass
