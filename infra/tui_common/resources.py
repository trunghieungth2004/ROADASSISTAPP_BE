from rich.text import Text

from .fan import fan_rpm_text, pi_fan_summary
from .format import age_seconds, duration_text, human_bytes

LABEL_WIDTH = 7


def should_stack_resources(width: int, card_count: int) -> bool:
    return card_count > 1 and width < 20 + 40 * card_count


def append_label(text: Text, label: str) -> None:
    text.append(f"\n {label:<{LABEL_WIDTH}} ", "dim")


def append_continuation(text: Text) -> None:
    text.append("\n" + " " * (LABEL_WIDTH + 2), "dim")


def _memory_summary(memory: dict) -> str:
    used = memory.get("usedBytes")
    total = memory.get("totalBytes")
    pct = memory.get("usedPercent")
    if not isinstance(used, (int, float)) or not isinstance(total, (int, float)):
        return "?"
    used_text = human_bytes(used)
    total_text = human_bytes(total)
    if " " in used_text and " " in total_text:
        used_value, used_unit = used_text.rsplit(" ", 1)
        total_value, total_unit = total_text.rsplit(" ", 1)
        if used_unit == total_unit:
            pair = f"{used_value}/{total_value} {used_unit}"
        else:
            pair = f"{used_text}/{total_text}"
    else:
        pair = f"{used_text}/{total_text}"
    if isinstance(pct, (int, float)):
        return f"{pair} ({pct:.0f}%)"
    return pair


def _compact_model(model) -> str:
    value = str(model or "").strip()
    if value.startswith("Raspberry "):
        value = value[len("Raspberry "):]
    return value


def _append_custom_fan(
    text: Text,
    fan_status: dict | None,
    fan_error: str | None,
) -> str | None:
    append_label(text, "12v fan")
    if not isinstance(fan_status, dict):
        if fan_error and fan_error != "not configured":
            text.append("unavailable", "bold yellow")
        else:
            text.append("not configured", "dim")
        return None
    duty = fan_status.get("fanDutyPercent")
    rpm = fan_status.get("rpm")
    control_mode = str(fan_status.get("controlMode") or "curve")
    ok = fan_status.get("ok") is not False
    fault = bool(
        fan_status.get("tachFault")
        or fan_status.get("tempFault")
        or fan_status.get("critical")
    )
    style = "bold"
    if not ok or fan_status.get("tachFault") or fan_status.get("tempFault"):
        style = "bold red"
    elif fan_status.get("critical"):
        style = "bold yellow"
    text.append(
        f"{duty:.0f}%" if isinstance(duty, (int, float)) else "?",
        style,
    )
    rpm_text = fan_rpm_text(rpm)
    if rpm_text is not None:
        text.append("  ", "dim")
        text.append(f"{rpm_text} rpm", style)
    text.append("  ", "dim")
    text.append(control_mode, "bold")
    if not ok or fault:
        text.append("  !", "bold red")
        error = fan_status.get("error")
        if error:
            return str(error)
    return None


def pi_resources_text(
    res: dict,
    fan_status: dict | None = None,
    fan_error: str | None = None,
    include_uptime: bool = True,
) -> Text:
    text = Text()
    platform = str(res.get("platform") or "pi").upper()
    text.append(f" {platform} RESOURCES ", "bold reverse")
    if not res:
        text.append("\n waiting for host metrics", "dim")
        error = _append_custom_fan(text, fan_status, fan_error)
        if error:
            append_label(text, "error")
            text.append(error[:72], "bold red")
        return text
    is_pi = str(res.get("platform") or "pi").lower() == "pi"
    cpu = res.get("cpuPercent")
    load = res.get("load") or {}
    memory = res.get("memory") or {}
    data_disk = res.get("dataDisk") or {}
    temp = res.get("temperatureC")
    if temp is None and isinstance(fan_status, dict):
        temp = fan_status.get("tempC")
    throttled = str(res.get("throttled") or "")
    cpu_style = "bold red" if isinstance(cpu, (int, float)) and cpu >= 90 else "bold"
    append_label(text, "cpu")
    text.append(f"{cpu:.1f}%" if isinstance(cpu, (int, float)) else "?", cpu_style)
    text.append("  load ", "dim")
    text.append(
        f"{load.get('one', 0):.2f}/{load.get('five', 0):.2f}/{load.get('fifteen', 0):.2f}",
        "bold",
    )
    mem_pct = memory.get("usedPercent")
    mem_style = (
        "bold red"
        if isinstance(mem_pct, (int, float)) and mem_pct >= 85
        else "bold"
    )
    disk_pct = data_disk.get("usedPercent")
    disk_style = (
        "bold red"
        if isinstance(disk_pct, (int, float)) and disk_pct >= 85
        else "bold"
    )
    append_label(text, "ram")
    text.append(_memory_summary(memory), mem_style)
    text.append("  disk ", "dim")
    text.append(
        f"{disk_pct:.0f}%" if isinstance(disk_pct, (int, float)) else "?",
        disk_style,
    )
    append_label(text, "temp")
    if isinstance(temp, (int, float)):
        temp_style = (
            "bold red"
            if temp >= 80
            else "bold yellow"
            if temp >= 70
            else "bold"
        )
        text.append(f"{temp:.1f}C", temp_style)
    else:
        text.append("?", "bold")
    if throttled:
        text.append("  throttle ", "dim")
        if throttled in ("0x0", "0"):
            text.append("ok", "bold")
        else:
            text.append(throttled, "bold red")
    error = _append_custom_fan(text, fan_status, fan_error)
    if is_pi:
        pi_fan = pi_fan_summary(res.get("fan"))
        append_label(text, "pi fan")
        if pi_fan:
            text.append(pi_fan, "bold")
        else:
            text.append("n/a", "dim")
    uptime = res.get("uptimeSeconds")
    has_uptime = include_uptime and isinstance(uptime, (int, float))
    model = _compact_model(res.get("model"))
    if has_uptime:
        append_label(text, "uptime")
        text.append(f"{uptime / 3600:.1f}h", "bold")
        if model:
            text.append("  ", "dim")
            text.append(model, "bold")
    elif model:
        append_label(text, "model")
        text.append(model, "bold")
    if error:
        append_label(text, "error")
        text.append(error[:72], "bold red")
    return text


def radio_service_text(health: dict) -> Text:
    host = health.get("host") or {}
    res = host.get("resources") or {}
    process = res.get("process") or {}
    queue = health.get("queue") or {}
    publish_queue = health.get("publishQueue") or {}
    publish = health.get("publish") or {}
    music = health.get("music") or {}
    text = Text()
    text.append(" RADIO SERVICE ", "bold reverse")
    rss = process.get("rssBytes")
    threads = process.get("threads")
    append_label(text, "rss")
    text.append(human_bytes(rss) if isinstance(rss, (int, float)) else "-", "bold")
    text.append("  threads ", "dim")
    text.append(str(int(threads)) if isinstance(threads, (int, float)) else "-", "bold")
    oldest = queue.get("oldestPending")
    oldest_age = age_seconds(oldest)
    queue_failed = int(queue.get("failed") or 0)
    append_label(text, "worker")
    text.append(
        f"{queue.get('pending', 0)}p "
        f"{queue.get('running', 0)}r "
        f"{queue.get('done', 0)}d "
        f"{queue.get('failed', 0)}f "
        f"{queue.get('skipped', 0)}s",
        "bold red" if queue_failed else "bold",
    )
    text.append("  oldest ", "dim")
    text.append(
        duration_text(oldest_age) if oldest_age is not None else "-",
        "bold red" if oldest_age is not None and oldest_age >= 900 else "bold",
    )
    publish_failed = int(publish_queue.get("failed") or 0)
    append_label(text, "publish")
    text.append(
        f"{publish_queue.get('pending', 0)}p "
        f"{publish_queue.get('failed', 0)}f",
        "bold red" if publish_failed else "bold",
    )
    text.append("  published ", "dim")
    text.append(str(publish.get("published", 0)), "bold")
    text.append("  apiErr ", "dim")
    api_errors = int(publish.get("apiErrors") or 0)
    text.append(
        str(publish.get("apiErrors", 0)),
        "bold red" if api_errors else "bold",
    )
    if music:
        missed = int(music.get("missed") or 0)
        append_label(text, "music")
        text.append(str(music.get("mode") or "?"), "bold")
        status = str(music.get("status") or "")
        if status:
            text.append(" ")
            text.append(
                status,
                "bold green" if status == "online" else "bold red",
            )
        text.append("  scored ", "dim")
        text.append(str(music.get("scored", 0)), "bold")
        append_continuation(text)
        text.append("music only ", "dim")
        text.append(str(music.get("musicOnly", 0)), "bold")
        text.append("  skipped ", "dim")
        text.append(str(music.get("skipped", 0)), "bold")
        text.append("  missed ", "dim")
        text.append(str(missed), "bold red" if missed else "bold")
        if music.get("scoring"):
            text.append("  scoring", "bold yellow")
        if music.get("stale"):
            text.append("  stale", "bold yellow")
        music_error = music.get("lastError") or music.get("error")
        if music_error:
            append_label(text, "error")
            text.append(str(music_error)[:72], "bold red")
    worker_music = health.get("workerMusic") or {}
    if isinstance(worker_music, dict) and worker_music:
        append_label(text, "wmusic")
        if not worker_music.get("enabled"):
            text.append("off", "dim")
        else:
            errors_hour = int(worker_music.get("errorsLastHour") or 0)
            consecutive = int(worker_music.get("consecutiveErrors") or 0)
            consecutive_style = "bold red" if consecutive > 0 else "bold"
            hour_style = (
                "bold red" if consecutive > 0
                else "bold yellow" if errors_hour > 0
                else "bold"
            )
            text.append(f"{errors_hour}/h", hour_style)
            text.append("  consec ", "dim")
            text.append(str(consecutive), consecutive_style)
            last_success = age_seconds(worker_music.get("lastSuccessAt"))
            text.append("  ok ", "dim")
            if last_success is not None:
                text.append(duration_text(last_success), "bold")
            else:
                text.append("-", "dim")
            if consecutive > 0:
                error_age = age_seconds(worker_music.get("lastErrorAt"))
                text.append("  err ", "dim")
                if error_age is not None:
                    text.append(f"{duration_text(error_age)} ago", "bold red")
                else:
                    text.append("active", "bold red")
    retention = health.get("retention") or {}
    if isinstance(retention, dict) and retention:
        used = retention.get("bytes")
        limit = retention.get("limitBytes")
        count = retention.get("count")
        ratio = (
            used / limit
            if isinstance(used, (int, float))
            and isinstance(limit, (int, float))
            and limit > 0
            else None
        )
        append_label(text, "audio")
        style = (
            "bold red"
            if ratio is not None and ratio > 1
            else "bold yellow"
            if ratio is not None and ratio >= 0.8
            else "bold"
        )
        text.append(
            human_bytes(used) if isinstance(used, (int, float)) else "-",
            style,
        )
        text.append(" / ", "dim")
        if isinstance(limit, (int, float)) and limit > 0:
            text.append(human_bytes(limit), "bold")
        else:
            text.append("off", "dim")
        if ratio is not None:
            text.append(
                f" {ratio * 100:.0f}%",
                (
                    "bold red"
                    if ratio > 1
                    else "bold yellow"
                    if ratio >= 0.8
                    else "dim"
                ),
            )
        if isinstance(count, (int, float)):
            text.append(f"  {int(count)} files", "dim")
    return text


def coral_resources_text(coral: dict | None) -> Text:
    text = Text()
    text.append(" CORAL TPU ", "bold reverse")
    if not isinstance(coral, dict):
        text.append("\n not detected", "dim")
        return text
    status = str(coral.get("status") or "?")
    device = coral.get("device") or {}
    model = str(coral.get("model") or "?")
    status_style = (
        "bold green" if status == "online"
        else "bold yellow" if status in ("starting", "retrying")
        else "bold red"
    )
    append_label(text, "status")
    text.append(status, status_style)
    if device.get("present"):
        text.append("  USB ", "dim")
        text.append(
            f"{device.get('speed', '?')}M bus {device.get('bus', '?')}",
            "bold",
        )
    else:
        text.append("  no device", "bold red")
    append_label(text, "model")
    text.append(model, "bold")
    latency = coral.get("latencyMs")
    p95 = coral.get("p95LatencyMs")
    runs = coral.get("runs")
    append_label(text, "latency")
    text.append(f"{latency:.1f}ms" if isinstance(latency, (int, float)) else "?", "bold")
    text.append("  p95 ", "dim")
    text.append(f"{p95:.1f}ms" if isinstance(p95, (int, float)) else "?", "bold")
    text.append("  runs ", "dim")
    text.append(str(runs if runs is not None else "?"), "bold")
    attempts = coral.get("attempts")
    last_attempt = coral.get("lastAttemptAt")
    if attempts or last_attempt:
        append_label(text, "retry")
        text.append(str(attempts) if attempts else "-", "bold yellow")
        if last_attempt:
            text.append("  last ", "dim")
            text.append(str(last_attempt)[11:19], "dim")
    error = coral.get("error") or coral.get("lastError")
    if error:
        append_label(text, "error")
        text.append(str(error)[:72], "bold red")
    return text
