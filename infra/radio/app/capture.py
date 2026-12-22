import json
import logging
import os
import random
import re
import subprocess
import threading
import time
from collections import deque
from dataclasses import replace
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
    url: str | None = None,
) -> list[str]:
    target_url = url or source.url
    return [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "warning",
        *_reconnect_flags(target_url),
        "-user_agent",
        settings.stream_user_agent,
        "-i",
        target_url,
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


def _capture_log_reason(log_path: str, offset: int, code: int | None) -> str:
    detail = ""
    try:
        with open(log_path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            start = max(offset, size - 8192)
            handle.seek(start)
            chunk = handle.read(8192).decode("utf-8", "ignore")
    except OSError:
        chunk = ""
    match = re.search(r"HTTP error (\d{3})", chunk)
    if match:
        detail = f": HTTP {match.group(1)}"
    else:
        match = re.search(r"Server returned (\d{3})", chunk)
        if match:
            detail = f": HTTP {match.group(1)}"
        elif "Failed to reload playlist" in chunk:
            detail = ": playlist load failed"
        elif "Connection reset" in chunk:
            detail = ": connection reset"
    return f"capture exited with code {code}{detail}"


class Segmenter:
    def __init__(self, settings: Settings, source: SourceConfig):
        self.settings = settings
        self.source = source
        self._process: subprocess.Popen | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_error: str | None = None
        self._failures = 0
        self._urls = [source.url, *source.fallback_urls]
        self._url_index = 0
        self._exit_times: deque[float] = deque(maxlen=100)
        self._stall_times: deque[float] = deque(maxlen=100)
        self._last_exit_at: str | None = None
        self._last_exit_reason: str | None = None
        os.makedirs(source.segments_dir, exist_ok=True)

    def _refresh_source_urls(self) -> None:
        path = getattr(self.settings, "sources_config_path", "")
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, ValueError, json.JSONDecodeError):
            return
        raw_sources = payload.get("sources") if isinstance(payload, dict) else None
        if not isinstance(raw_sources, list):
            return
        for raw in raw_sources:
            if not isinstance(raw, dict):
                continue
            if str(raw.get("id", "")).strip().lower() != self.source.id:
                continue
            urls: list[str] = []
            primary = str(raw.get("url", "")).strip()
            if primary.startswith(("http://", "https://")):
                urls.append(primary)
            fallback = raw.get("fallback_urls")
            if isinstance(fallback, str):
                urls.extend(
                    item.strip()
                    for item in fallback.split(",")
                    if item.strip().startswith(("http://", "https://"))
                )
            elif isinstance(fallback, list):
                urls.extend(
                    str(item).strip()
                    for item in fallback
                    if str(item).strip().startswith(("http://", "https://"))
                )
            single = str(raw.get("fallback_url", "")).strip()
            if single.startswith(("http://", "https://")):
                urls.insert(1 if urls and urls[0] == primary else 0, single)
            urls = list(dict.fromkeys(urls))
            if urls and urls != self._urls:
                self._urls = urls
                self.source = replace(
                    self.source,
                    url=urls[0],
                    fallback_urls=tuple(urls[1:]),
                )
            return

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
            self._refresh_source_urls()
            if not self._urls:
                time.sleep(5)
                continue
            url = self._urls[self._url_index % len(self._urls)]
            command = _capture_command(self.settings, self.source, url)
            LOGGER.info(
                "starting stream capture source=%s url_index=%d",
                self.source.id,
                self._url_index % len(self._urls),
            )
            stalled = False
            log_path = self.source.capture_log
            try:
                if os.path.getsize(log_path) > 5 * 1024 * 1024:
                    os.replace(log_path, log_path + ".1")
            except OSError:
                pass
            try:
                log_offset = os.path.getsize(log_path)
            except OSError:
                log_offset = 0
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
                        stalled = True
                        self._stall_times.append(time.time())
                        self._last_exit_at = datetime.now(
                            timezone.utc
                        ).isoformat()
                        self._last_exit_reason = "capture stalled; reconnecting"
                        self._process.terminate()
                        break
            except OSError as error:
                self._last_error = str(error)
                self._last_exit_reason = f"capture failed: {error}"[:300]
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
                if self._process is not None and not stalled:
                    code = self._process.poll()
                    if not self._stop.is_set():
                        self._last_exit_reason = _capture_log_reason(
                            log_path,
                            log_offset,
                            code,
                        )
                self._process = None
            if not self._stop.is_set():
                self._failures += 1
                self._url_index += 1
                self._exit_times.append(time.time())
                if not stalled:
                    self._last_exit_at = datetime.now(
                        timezone.utc
                    ).isoformat()
                    if not self._last_exit_reason:
                        self._last_exit_reason = "capture exited"
                base_delay = min(
                    15,
                    2 * (2 ** min(self._failures - 1, 3)),
                )
                jitter = random.uniform(0.0, min(2.0, base_delay * 0.2))
                delay = round(base_delay + jitter, 1)
                self._last_error = (
                    f"capture exited; retrying in {delay}s"
                )
                LOGGER.warning(
                    "stream capture exited, retrying in %.1fs source=%s",
                    delay,
                    self.source.id,
                )
                self._stop.wait(delay)

    def _process_code(self) -> int | None:
        if self._process is None:
            return None
        return self._process.poll()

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

    def exits_last_hour(self) -> int:
        cutoff = time.time() - 3600
        return sum(1 for moment in self._exit_times if moment >= cutoff)

    def stalls_last_hour(self) -> int:
        cutoff = time.time() - 3600
        return sum(1 for moment in self._stall_times if moment >= cutoff)

    def last_exit_at(self) -> str | None:
        return self._last_exit_at

    def last_exit_reason(self) -> str | None:
        return self._last_exit_reason

    def urls(self) -> tuple[str, ...]:
        return tuple(self._urls)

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
