import json
import urllib.error
import urllib.request


def fan_rpm_text(rpm) -> str | None:
    if not isinstance(rpm, (int, float)):
        return None
    return f"{rpm / 1000:.1f}k" if rpm >= 1000 else f"{rpm:.0f}"


def pi_fan_summary(fan: dict | None) -> str | None:
    if not isinstance(fan, dict):
        return None
    rpm = fan.get("rpm")
    pwm = fan.get("pwm")
    if not isinstance(rpm, (int, float)) and not isinstance(pwm, (int, float)):
        return None
    parts = []
    if isinstance(pwm, (int, float)):
        percent = max(0.0, min(100.0, float(pwm) / 255.0 * 100.0))
        parts.append(f"pwm {pwm:.0f} ({percent:.0f}%)")
    else:
        parts.append("pwm ?")
    rpm_text = fan_rpm_text(rpm)
    parts.append(f"{rpm_text} rpm" if rpm_text is not None else "rpm ?")
    return "  ".join(parts)


def fetch_fan_status(base_url: str, timeout: float = 1.5) -> tuple[dict | None, str | None]:
    if not base_url:
        return None, "not configured"
    target = base_url.rstrip("/")
    if not target.endswith("/status"):
        target += "/status"
    try:
        request = urllib.request.Request(target, method="GET")
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError) as error:
        return None, str(error)[:160]
    if not isinstance(payload, dict):
        return None, "invalid fan status payload"
    return payload, None
