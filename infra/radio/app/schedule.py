from datetime import datetime
from zoneinfo import ZoneInfo

from .config import Settings


def _minutes(value: str) -> int:
    hour, minute = value.strip().split(":")
    return int(hour) * 60 + int(minute)


def parse_windows(value: str) -> list[tuple[int, int]]:
    windows: list[tuple[int, int]] = []
    for part in (value or "").split(","):
        text = part.strip()
        if not text or "-" not in text:
            continue
        start, end = text.split("-", 1)
        try:
            begin = _minutes(start)
            finish = _minutes(end)
        except ValueError:
            continue
        windows.append((begin, finish))
    return windows


def in_window(
    windows: list[tuple[int, int]],
    moment: datetime,
) -> bool:
    current = moment.hour * 60 + moment.minute
    for begin, finish in windows:
        if begin <= finish:
            if begin <= current < finish:
                return True
        elif current >= begin or current < finish:
            return True
    return False


def active_windows(settings: Settings, source: object | None = None) -> str:
    if source is not None:
        value = str(getattr(source, "windows", "") or "").strip()
        if value:
            return value
    return str(getattr(settings, "active_windows", "") or "").strip()


def active_now(
    settings: Settings,
    source: object | None = None,
    moment: datetime | None = None,
) -> bool:
    value = active_windows(settings, source)
    if not value:
        return True
    windows = parse_windows(value)
    if not windows:
        return True
    now = moment or datetime.now(
        ZoneInfo(str(getattr(settings, "timezone", "UTC")))
    )
    return in_window(windows, now)


def window_state(
    settings: Settings,
    source: object | None = None,
    moment: datetime | None = None,
) -> str:
    return "live" if active_now(settings, source, moment) else "off-hours"


def off_air_state(
    settings: Settings,
    source: object | None = None,
    moment: datetime | None = None,
) -> str:
    if source is None:
        return "live"
    now = moment or datetime.now(
        ZoneInfo(str(getattr(settings, "timezone", "UTC")))
    )
    off_air = str(getattr(source, "off_air", "") or "").strip()
    if off_air and in_window(parse_windows(off_air), now):
        return "off-air"
    quiet = str(getattr(source, "quiet", "") or "").strip()
    if quiet and in_window(parse_windows(quiet), now):
        return "quiet"
    return "live"
