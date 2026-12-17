from datetime import datetime, timedelta, timezone

BLOCKS = "▁▂▃▄▅▆▇█"


def tz_label(offset_hours: float) -> str:
    if offset_hours == 0:
        return "UTC"
    sign = "+" if offset_hours > 0 else "-"
    value = abs(offset_hours)
    text = f"{value:g}"
    return f"UTC{sign}{text}"


def format_timestamp(value, offset_hours: float) -> str:
    if not isinstance(value, str) or not value:
        return ""
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    moment = moment + timedelta(hours=offset_hours)
    return f"{moment.strftime('%Y-%m-%d %H:%M:%S')} {tz_label(offset_hours)}"


def parse_iso(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def age_seconds(value) -> int | None:
    moment = parse_iso(value)
    if moment is None:
        return None
    return max(0, int((datetime.now(timezone.utc) - moment).total_seconds()))


def duration_text(seconds: int | float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    if seconds < 86400:
        return f"{seconds // 3600}h"
    return f"{seconds // 86400}d"


def relative_age(value, empty: str = "-") -> str:
    seconds = age_seconds(value)
    if seconds is None:
        return empty
    return duration_text(seconds)


def human_bytes(value: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


def sparkline(values: list[float], width: int = 24) -> str:
    if not values:
        return "·" * min(width, 8)
    recent = values[-width:]
    peak = max(recent) or 1
    return "".join(
        BLOCKS[min(len(BLOCKS) - 1, int(value / peak * (len(BLOCKS) - 1)))]
        for value in recent
    )
