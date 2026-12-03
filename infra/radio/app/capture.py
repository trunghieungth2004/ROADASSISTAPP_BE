import logging
import os
import re
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone

from .config import Settings
from .sources import SourceConfig


LOGGER = logging.getLogger("radio.capture")
SEGMENT_NAME = re.compile(
    r"^segment-(\d{8})-(\d{6})\.(?:mp3|wav|m4a)$",
    re.IGNORECASE,
)


def segment_start(path: str) -> datetime | None:
    match = SEGMENT_NAME.match(os.path.basename(path))
    if match is None:
        return None
    try:
        return datetime.strptime(
            match.group(1) + match.group(2),
            "%Y%m%d%H%M%S",
        ).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def segment_timing(
    path: str,
    segment_seconds: int,
    processed_at: datetime | None = None,
) -> dict[str, object]:
    start = segment_start(path)
    try:
        end = datetime.fromtimestamp(os.path.getmtime(path), timezone.utc)
    except OSError:
        end = None
    if start is None and end is not None:
        start = end - timedelta(seconds=max(1, segment_seconds))
    if start is None:
        start = datetime.now(timezone.utc)
    if end is None or end < start:
        end = start + timedelta(seconds=max(1, segment_seconds))
    duration = max(0.0, (end - start).total_seconds())
    duration = min(duration, float(max(1, segment_seconds) * 2))
    moment = processed_at or datetime.now(timezone.utc)
    return {
        "segmentStart": start.isoformat(),
        "segmentEnd": end.isoformat(),
        "processedAt": moment.isoformat(),
        "durationSeconds": round(duration, 3),
    }


def _is_hls(url: str) -> bool:
    path = url.split("?", 1)[0].lower()
    return path.endswith(".m3u8")


def _reconnect_flags(url: str) -> list[str]:
    flags = ["-reconnect", "1", "-reconnect_streamed", "1"]
    if not _is_hls(url):
        flags.extend(["-reconnect_at_eof", "1"])
    flags.extend(["-reconnect_delay_max", "5", "-rw_timeout", "15000000"])
    return flags


def _capture_command(
    settings: Settings,
    source: SourceConfig,
) -> list[str]:
    return [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "warning",
        *_reconnect_flags(source.url),
        "-user_agent",
        settings.stream_user_agent,
        "-i",
        source.url,
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "libmp3lame",
        "-b:a",
        "64k",
        "-f",
        "segment",
        "-strftime",
        "1",
        "-segment_time",
        str(settings.segment_seconds),
        "-reset_timestamps",
        "1",
        os.path.join(
            source.segments_dir,
            "segment-%Y%m%d-%H%M%S.mp3",
        ),
    ]


class Segmenter:
    def __init__(self, settings: Settings, source: SourceConfig):
        self.settings = settings
        self.source = source
        self._process: subprocess.Popen | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_error: str | None = None
        self._failures = 0
        os.makedirs(source.segments_dir, exist_ok=True)

    def start(self) -> None:
        if not self.source.url:
            return
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            command = _capture_command(self.settings, self.source)
            LOGGER.info("starting stream capture source=%s", self.source.id)
            log_path = self.source.capture_log
            try:
                if os.path.getsize(log_path) > 5 * 1024 * 1024:
                    os.replace(log_path, log_path + ".1")
            except OSError:
                pass
            try:
                with open(log_path, "ab", buffering=0) as capture_log:
                    self._process = subprocess.Popen(
                        command,
                        stdout=subprocess.DEVNULL,
                        stderr=capture_log,
                    )
                self._last_error = None
                last_progress = time.time()
                last_size = self._segment_bytes()
                while not self._stop.is_set() and self._process.poll() is None:
                    self._stop.wait(2)
                    size = self._segment_bytes()
                    if size != last_size:
                        last_size = size
                        last_progress = time.time()
                        self._failures = 0
                    elif time.time() - last_progress > (
                        self.settings.segment_seconds * 2 + 30
                    ):
                        LOGGER.warning(
                            "stream capture stalled; reconnecting source=%s",
                            self.source.id,
                        )
                        self._process.terminate()
                        break
            except OSError as error:
                self._last_error = str(error)
                LOGGER.exception(
                    "stream capture failed source=%s",
                    self.source.id,
                )
            finally:
                if self._process is not None and self._process.poll() is None:
                    self._process.terminate()
                    try:
                        self._process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        self._process.kill()
                self._process = None
            if not self._stop.is_set():
                self._failures += 1
                delay = min(
                    60,
                    5 * (2 ** min(self._failures - 1, 4)),
                )
                self._last_error = (
                    f"capture exited; retrying in {delay}s"
                )
                LOGGER.warning(
                    "stream capture exited, retrying in %ss source=%s",
                    delay,
                    self.source.id,
                )
                self._stop.wait(delay)

    def _segment_bytes(self) -> int:
        try:
            return sum(
                os.path.getsize(
                    os.path.join(self.source.segments_dir, name),
                )
                for name in os.listdir(self.source.segments_dir)
                if name.lower().endswith((".mp3", ".wav", ".m4a"))
            )
        except OSError:
            return 0

    def last_segment_at(self) -> str | None:
        latest = 0.0
        try:
            for name in os.listdir(self.source.segments_dir):
                if not name.lower().endswith((".mp3", ".wav", ".m4a")):
                    continue
                path = os.path.join(self.source.segments_dir, name)
                latest = max(latest, os.path.getmtime(path))
        except OSError:
            return None
        if latest <= 0:
            return None
        return datetime.fromtimestamp(latest, timezone.utc).isoformat()

    def last_error(self) -> str | None:
        return self._last_error

    def failures(self) -> int:
        return self._failures

    def stop(self) -> None:
        self._stop.set()
        if self._process is not None and self._process.poll() is None:
            self._process.terminate()
        if self._thread is not None:
            self._thread.join(timeout=15)

    def running(self) -> bool:
        return (
            self._process is not None
            and self._process.poll() is None
            and not self._stop.is_set()
        )
