import json
import math
import os
import tempfile
import threading
from dataclasses import dataclass
from typing import Any

GIB_BYTES = 1024 ** 3
MAX_AUDIO_RETENTION_GB = 1024.0


def _json_config(path: str) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            value = json.load(handle)
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, json.JSONDecodeError):
        return {}


def _bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


def validate_audio_retention_gb(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("audioRetentionGb must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("audioRetentionGb must be finite")
    if number < 0:
        raise ValueError("audioRetentionGb must be non-negative")
    if number > MAX_AUDIO_RETENTION_GB:
        raise ValueError(
            f"audioRetentionGb must not exceed {MAX_AUDIO_RETENTION_GB:g}"
        )
    return round(number, 4)


def audio_retention_bytes(gb: float) -> int:
    return int(round(max(0.0, float(gb)) * GIB_BYTES))


class RuntimeSettings:
    def __init__(
        self,
        data_dir: str,
        default_audio_retention_gb: float = 0.0,
    ) -> None:
        self.data_dir = str(data_dir)
        self.path = os.path.join(self.data_dir, "radio-settings.json")
        self._lock = threading.RLock()
        try:
            default_gb = validate_audio_retention_gb(
                default_audio_retention_gb
            )
        except ValueError:
            default_gb = 0.0
        self._values: dict[str, Any] = {
            "audioRetentionGb": default_gb,
        }
        self._load()

    def _load(self) -> None:
        try:
            with open(self.path, encoding="utf-8") as handle:
                raw = json.load(handle)
        except (OSError, ValueError, json.JSONDecodeError):
            return
        if not isinstance(raw, dict) or "audioRetentionGb" not in raw:
            return
        try:
            value = validate_audio_retention_gb(raw["audioRetentionGb"])
        except ValueError:
            return
        self._values["audioRetentionGb"] = value

    def _write(self, values: dict[str, Any]) -> None:
        os.makedirs(self.data_dir, exist_ok=True)
        handle, temporary = tempfile.mkstemp(
            dir=self.data_dir,
            prefix=".radio-settings-",
            text=True,
        )
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as output:
                json.dump(
                    values,
                    output,
                    ensure_ascii=False,
                    indent=2,
                )
                output.write("\n")
            os.replace(temporary, self.path)
        finally:
            try:
                os.unlink(temporary)
            except OSError:
                pass

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._values)

    def audio_retention_gb(self) -> float:
        with self._lock:
            return float(self._values["audioRetentionGb"])

    def set_audio_retention_gb(self, value: Any) -> dict[str, Any]:
        validated = validate_audio_retention_gb(value)
        with self._lock:
            candidate = dict(self._values)
            candidate["audioRetentionGb"] = validated
            self._write(candidate)
            self._values = candidate
            return dict(self._values)


@dataclass(frozen=True)
class Settings:
    mode: str
    worker_enabled: bool
    stream_url: str
    stream_user_agent: str
    active_windows: str
    timezone: str
    segment_seconds: int
    segment_finalize_seconds: int
    segment_overlap_seconds: int
    segments_max_files: int
    segments_max_bytes: int
    segments_zero_grace_seconds: int
    failed_max_files: int
    failed_max_age_days: int
    retention_sweep_seconds: int
    recent_audio_dir: str
    recent_audio_minutes: int
    recent_audio_max_bytes: int
    gap_warn_seconds: int
    empty_streak_warn: int
    sources_config_path: str
    source_state_path: str
    control_secret: str
    transcript_dir: str
    gate_config_path: str
    gate_mode: str
    gate_shadow_rate: float
    gate_hot_minutes: int
    dedupe_window_seconds: int
    dedupe_similarity: float
    reminder_seconds: int
    dedupe_history: int
    queue_db: str
    data_dir: str
    segments_dir: str
    processed_dir: str
    failed_dir: str
    outbox_dir: str
    uploads_dir: str
    keep_audio: bool
    audio_retention_gb: float
    retained_audio_dir: str
    asr_backend: str
    asr_model: str
    asr_device: str
    asr_compute_type: str
    asr_beam_size: int
    asr_cpu_threads: int
    asr_vad_filter: bool
    asr_condition_on_previous_text: bool
    asr_language: str
    radio_config_file: str
    radio_api_url: str
    radio_api_secret: str
    radio_api_timeout_seconds: int
    radio_extractor: str
    radio_extract_url: str
    radio_extract_secret: str
    radio_extract_timeout_seconds: int
    radio_extract_cooldown_seconds: int
    dry_run: bool
    publish_enabled: bool
    gazetteer_path: str
    station_name: str
    station_frequency: str
    system_reporter_uid: str
    min_confidence: float
    max_publish_per_hour: int
    publish_max_age_seconds: int
    job_claim_grace_seconds: int
    ttl_minutes: dict[str, int]
    radius_meters: dict[str, int]
    port: int


def load_settings() -> Settings:
    data_dir = os.getenv("RADIO_DATA_DIR", "/data")
    radio_config_file = os.getenv(
        "RADIO_CONFIG_FILE",
        "/config/radio.json",
    ).strip()
    radio_config = _json_config(radio_config_file)
    try:
        audio_retention_gb = validate_audio_retention_gb(
            _float("RADIO_AUDIO_RETENTION_GB", 0.0)
        )
    except ValueError:
        audio_retention_gb = 0.0
    retained_audio_dir = (
        os.getenv("RADIO_RETAINED_AUDIO_DIR", "").strip()
        or os.path.join(data_dir, "retained-audio")
    )
    return Settings(
        mode=os.getenv("RADIO_MODE", "api").strip().lower(),
        worker_enabled=_bool("RADIO_WORKER_ENABLED", False),
        stream_url=os.getenv("RADIO_STREAM_URL", "").strip(),
        stream_user_agent=os.getenv(
            "RADIO_STREAM_USER_AGENT",
            "RoadAssistRadio/1.0",
        ).strip(),
        active_windows=os.getenv("RADIO_ACTIVE_WINDOWS", "").strip(),
        timezone=os.getenv("RADIO_TIMEZONE", "Asia/Ho_Chi_Minh").strip(),
        segment_seconds=_int("RADIO_SEGMENT_SECONDS", 30),
        segment_finalize_seconds=_int("RADIO_SEGMENT_FINALIZE_SECONDS", 15),
        segment_overlap_seconds=_int("RADIO_SEGMENT_OVERLAP_SECONDS", 5),
        segments_max_files=_int("RADIO_SEGMENTS_MAX_FILES", 300),
        segments_max_bytes=_int(
            "RADIO_SEGMENTS_MAX_BYTES",
            512 * 1024 * 1024,
        ),
        segments_zero_grace_seconds=_int(
            "RADIO_SEGMENTS_ZERO_GRACE_SECONDS",
            120,
        ),
        failed_max_files=_int("RADIO_FAILED_MAX_FILES", 200),
        failed_max_age_days=_int("RADIO_FAILED_MAX_AGE_DAYS", 7),
        retention_sweep_seconds=_int(
            "RADIO_RETENTION_SWEEP_SECONDS",
            60,
        ),
        recent_audio_dir=os.getenv(
            "RADIO_RECENT_AUDIO_DIR",
            os.path.join(data_dir, "recent"),
        ),
        recent_audio_minutes=_int("RADIO_RECENT_AUDIO_MINUTES", 30),
        recent_audio_max_bytes=_int(
            "RADIO_RECENT_AUDIO_MAX_BYTES",
            256 * 1024 * 1024,
        ),
        gap_warn_seconds=_int("RADIO_GAP_WARN_SECONDS", 45),
        empty_streak_warn=_int("RADIO_EMPTY_STREAK_WARN", 3),
        sources_config_path=os.getenv(
            "RADIO_SOURCES_CONFIG",
            "/config/sources.json",
        ).strip(),
        source_state_path=os.getenv(
            "RADIO_SOURCE_STATE",
            os.path.join(data_dir, "source-state.json"),
        ),
        control_secret=os.getenv("RADIO_CONTROL_SECRET", "").strip(),
        transcript_dir=os.getenv(
            "RADIO_TRANSCRIPT_DIR",
            os.path.join(data_dir, "transcripts"),
        ),
        gate_config_path=os.getenv(
            "RADIO_GATE_CONFIG",
            "/config/gate.json",
        ).strip(),
        gate_mode=os.getenv("RADIO_GATE_MODE", "log_only").strip().lower(),
        gate_shadow_rate=_float("RADIO_GATE_SHADOW_RATE", 0.02),
        gate_hot_minutes=_int("RADIO_GATE_HOT_MINUTES", 5),
        dedupe_window_seconds=_int(
            "RADIO_TRANSCRIPT_DEDUPE_SECONDS",
            180,
        ),
        dedupe_similarity=_float(
            "RADIO_TRANSCRIPT_DEDUPE_SIMILARITY",
            0.9,
        ),
        reminder_seconds=_int("RADIO_REMINDER_SECONDS", 1800),
        dedupe_history=_int("RADIO_TRANSCRIPT_DEDUPE_HISTORY", 20),
        queue_db=os.getenv(
            "RADIO_QUEUE_DB",
            os.path.join(data_dir, "queue.db"),
        ),
        data_dir=data_dir,
        segments_dir=os.getenv(
            "RADIO_SEGMENTS_DIR",
            os.path.join(data_dir, "segments"),
        ),
        processed_dir=os.getenv(
            "RADIO_PROCESSED_DIR",
            os.path.join(data_dir, "processed"),
        ),
        failed_dir=os.getenv(
            "RADIO_FAILED_DIR",
            os.path.join(data_dir, "failed"),
        ),
        outbox_dir=os.getenv(
            "RADIO_OUTBOX_DIR",
            os.path.join(data_dir, "outbox"),
        ),
        uploads_dir=os.getenv(
            "RADIO_UPLOADS_DIR",
            os.path.join(data_dir, "uploads"),
        ),
        keep_audio=_bool("RADIO_KEEP_AUDIO", False),
        audio_retention_gb=audio_retention_gb,
        retained_audio_dir=retained_audio_dir,
        asr_backend=os.getenv("ASR_BACKEND", "transformers").strip().lower(),
        asr_model=os.getenv("ASR_MODEL", "vinai/PhoWhisper-small").strip(),
        asr_device=os.getenv("ASR_DEVICE", "cpu").strip().lower(),
        asr_compute_type=os.getenv("ASR_COMPUTE_TYPE", "int8").strip().lower(),
        asr_beam_size=_int("ASR_BEAM_SIZE", 5),
        asr_cpu_threads=_int("ASR_CPU_THREADS", 8),
        asr_vad_filter=_bool("ASR_VAD_FILTER", True),
        asr_condition_on_previous_text=_bool(
            "ASR_CONDITION_ON_PREVIOUS_TEXT",
            False,
        ),
        asr_language=os.getenv("ASR_LANGUAGE", "vi").strip(),
        radio_config_file=radio_config_file,
        radio_api_url=(
            os.getenv("RADIO_API_URL")
            or str(radio_config.get("apiUrl", ""))
        ).strip(),
        radio_api_secret=(
            os.getenv("RADIO_API_SECRET")
            or str(radio_config.get("apiSecret", ""))
        ).strip(),
        radio_api_timeout_seconds=_int("RADIO_API_TIMEOUT_SECONDS", 30),
        radio_extractor=os.getenv("RADIO_EXTRACTOR", "rules").strip().lower(),
        radio_extract_url=os.getenv("RADIO_EXTRACT_URL", "").strip(),
        radio_extract_secret=(
            os.getenv("RADIO_EXTRACT_SECRET")
            or os.getenv("RADIO_API_SECRET")
            or str(radio_config.get("apiSecret", ""))
        ).strip(),
        radio_extract_timeout_seconds=_int("RADIO_EXTRACT_TIMEOUT_SECONDS", 30),
        radio_extract_cooldown_seconds=_int(
            "RADIO_EXTRACT_COOLDOWN_SECONDS",
            600,
        ),
        dry_run=_bool("RADIO_DRY_RUN", True),
        publish_enabled=_bool("RADIO_PUBLISH_ENABLED", False),
        gazetteer_path=os.getenv(
            "RADIO_GAZETTEER_PATH",
            "/data/gazetteer/current/hcmc_gazetteer.sqlite",
        ).strip(),
        station_name=os.getenv(
            "RADIO_STATION_NAME",
            "VOH3 FM 95.6 - Giao thông đô thị",
        ).strip(),
        station_frequency=os.getenv(
            "RADIO_STATION_FREQUENCY",
            "FM 95.6 MHz",
        ).strip(),
        system_reporter_uid=os.getenv(
            "RADIO_SYSTEM_REPORTER_UID",
            "system-radio",
        ).strip(),
        min_confidence=_float("RADIO_MIN_CONFIDENCE", 0.9),
        max_publish_per_hour=_int("RADIO_MAX_PUBLISH_PER_HOUR", 0),
        publish_max_age_seconds=_int(
            "RADIO_PUBLISH_MAX_AGE_SECONDS",
            1200,
        ),
        job_claim_grace_seconds=_int(
            "RADIO_JOB_CLAIM_GRACE_SECONDS",
            8,
        ),
        ttl_minutes={
            "ACCIDENT": _int("RADIO_TTL_ACCIDENT_MINUTES", 60),
            "FLOOD": _int("RADIO_TTL_FLOOD_MINUTES", 360),
            "OBSTRUCTION": _int("RADIO_TTL_OBSTRUCTION_MINUTES", 180),
        },
        radius_meters={
            "ACCIDENT": _int("RADIO_RADIUS_ACCIDENT_METERS", 100),
            "FLOOD": _int("RADIO_RADIUS_FLOOD_METERS", 200),
            "OBSTRUCTION": _int("RADIO_RADIUS_OBSTRUCTION_METERS", 100),
        },
        port=_int("PORT", 8090),
    )
