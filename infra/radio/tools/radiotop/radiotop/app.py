import math
import sys
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from rich.text import Text
from textual import work
from textual.content import Content
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.widgets import (
    Button,
    DataTable,
    Footer,
    Input,
    RichLog,
    Static,
    TabbedContent,
    TabPane,
)

for parent in Path(__file__).resolve().parents:
    if (parent / "tui_common").is_dir():
        if str(parent) not in sys.path:
            sys.path.insert(0, str(parent))
        break

from tui_common import (
    ConfirmScreen,
    DialogScreen,
    HelpScreen,
    ServicePane,
    SinglePaneApp,
    age_seconds,
    coral_resources_text,
    duration_text,
    fetch_fan_status,
    format_timestamp,
    human_bytes,
    pi_resources_text,
    radio_service_text,
    relative_age,
    should_stack_resources,
    sparkline,
    tz_label,
)

from .client import RadioClient, RadioError


def segment_age_seconds(value) -> int | None:
    return age_seconds(value)


def segment_age(value) -> str:
    seconds = segment_age_seconds(value)
    if seconds is None:
        return "never"
    return duration_text(seconds)


def is_fallback(record: dict) -> bool:
    value = record.get("fallback")
    if isinstance(value, bool):
        return value
    return str(record.get("engine") or "") == "cloudflare"


def gazetteer_status(health: dict) -> tuple[str, str]:
    gazetteer = health.get("gazetteer") or {}
    pipeline = str(gazetteer.get("pipeline") or "").strip().lower()
    fmt = str(gazetteer.get("format") or "").strip().lower()
    path = str(gazetteer.get("path") or "").strip().lower()
    if fmt == "json" or path.endswith(".json"):
        return "LEGACY-CONFIG", "bold red"
    if pipeline == "spatialite" or fmt == "spatialite":
        return "SPATIALITE", "bold green"
    if gazetteer.get("error"):
        return "ERROR", "bold red"
    return "UNKNOWN", "bold yellow"


def resolver_status(health: dict) -> tuple[str, str]:
    extractor = health.get("extractor") or {}
    resolver = extractor.get("resolver") or health.get("resolver") or {}
    if not isinstance(resolver, dict) or not resolver:
        return "UNKNOWN", "dim"
    if resolver.get("lastError"):
        return "ERROR", "bold red"
    engine = str(resolver.get("engine") or "").strip().lower()
    if engine == "spatialite":
        return "SPATIALITE", "bold green"
    return "UNKNOWN", "bold yellow"


def engine_label(record: dict) -> str:
    engine = str(record.get("engine") or "")
    if engine == "cloudflare":
        return "CF*" if is_fallback(record) else "CF"
    if engine == "gemini":
        return "G"
    return engine or "-"


def latency_text(value) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "-"
    return f"{float(value):.1f}ms"


def audit_strip(report: dict) -> tuple[str, bool]:
    summary = report.get("summary") or {}
    ledger = report.get("ledger") or {}
    geo = report.get("geo") or {}
    override = ledger.get("overrideAlignment") or {}

    def metric(primary, fallback):
        value = primary if primary is not None else fallback
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        return int(value)

    def number(value) -> str:
        return str(value) if value is not None else "-"

    override_failed = metric(
        override.get("failed"),
        summary.get("overrideFailed"),
    )
    quarantined = metric(
        ledger.get("quarantinedCount"),
        summary.get("ledgerQuarantined"),
    )
    outliers = metric(
        ledger.get("crossScopeOutlierCount"),
        summary.get("ledgerCrossScopeOutliers"),
    )
    missing = metric(
        ledger.get("missingEntityMetadataCount"),
        summary.get("ledgerMissingEntityMetadata"),
    )
    outside = metric(
        geo.get("outsideBoundaryCount"),
        summary.get("geoOutsideBoundary"),
    )
    conflicts = metric(
        geo.get("scopeConflictCount"),
        summary.get("geoScopeConflicts"),
    )
    legacy_errors = metric(report.get("errors"), None)
    values = [
        override_failed,
        quarantined,
        outliers,
        missing,
        outside,
        conflicts,
        legacy_errors,
    ]
    bad = any(value is not None and value > 0 for value in values)
    text = (
        f"override fail {number(override_failed)}  "
        f"quarantined {number(quarantined)}  "
        f"outliers {number(outliers)}  "
        f"missing {number(missing)}  "
        f"outside {number(outside)}  "
        f"scope {number(conflicts)}"
    )
    return text, bad


def evaluation_verdict_style(verdict: str) -> str:
    return {
        "pass": "bold green",
        "warn": "bold yellow",
        "fail": "bold red",
    }.get(str(verdict or "").lower(), "dim")


def evaluation_header_text(evaluation: dict, health: dict | None = None) -> tuple[str, str]:
    payload = evaluation if isinstance(evaluation, dict) else {}
    summary = payload.get("summary") if isinstance(payload.get("summary"), dict) else None
    if not summary or not summary.get("available"):
        health_summary = (health or {}).get("evaluation")
        if isinstance(health_summary, dict):
            summary = health_summary
    summary = summary or {}
    if not summary.get("available"):
        return "no evaluation yet — nightly at 02:30", "dim"
    verdict = str(summary.get("verdict") or "unknown").lower()
    age = summary.get("ageSeconds")
    age_text = (
        duration_text(int(age)) + " ago"
        if isinstance(age, (int, float)) and not isinstance(age, bool)
        and age >= 0 else "never"
    )
    checks = summary.get("checks") if isinstance(summary.get("checks"), dict) else {}
    stale_text = "  STALE" if summary.get("stale") else ""
    text = (
        f"{verdict.upper()}{stale_text}  {age_text}  "
        f"passed {checks.get('passed', 0)}/{checks.get('checks', 0)}  "
        f"warn {summary.get('warned', checks.get('warned', 0))}  "
        f"fail {summary.get('failed', checks.get('failed', 0))}  "
        f"skip {checks.get('skipped', 0)}"
    )
    return text, evaluation_verdict_style(verdict)


def _format_metric_value(value, unit: str = "") -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "-"
    number = float(value)
    if unit == "ratio":
        return f"{number * 100:.1f}%"
    if unit == "ms":
        return f"{number:.0f}ms"
    if float(number).is_integer():
        return str(int(number))
    return f"{number:.2f}"


def evaluation_cards_text(report: dict, history: list[dict]) -> str:
    metrics = report.get("metrics") or {}
    checks = {
        check.get("id"): check
        for check in report.get("checks") or []
        if isinstance(check, dict)
    }

    def item(label: str, check_id: str, metric_key: str, unit: str) -> str:
        value = metrics.get(metric_key)
        check = checks.get(check_id) or {}
        delta = check.get("delta")
        arrow = "─"
        delta_text = ""
        if isinstance(delta, (int, float)) and not isinstance(delta, bool):
            if delta > 0:
                arrow = "▲"
            elif delta < 0:
                arrow = "▼"
            delta_text = _format_metric_value(abs(delta), unit)
        suffix = f" {arrow}{delta_text}" if delta_text else f" {arrow}"
        return f"{label} {_format_metric_value(value, unit)}{suffix}"
    cards = [
        item("override", "overrides.alignment", "overridePassRate", "ratio"),
        item("archive", "archive.acceptance", "archiveAcceptRate", "ratio"),
        item("fuzzy", "fuzzy.retrieval", "fuzzyTop1Recall", "ratio"),
        item("resolver", "resolver.latency", "resolverLatencyP95", "ms"),
        item("coverage", "coverage.capture", "coverageMin", "ratio"),
        item("fallback", "provider.fallback", "fallbackRate", "ratio"),
        item("failures", "queue.failures", "queueNewFailed", "count"),
    ]
    rows = [
        "  ".join(cards[:4]),
        "  ".join(cards[4:]),
    ]
    trend_specs = (
        ("override", "overridePassRate"),
        ("archive", "archiveAcceptRate"),
        ("fuzzy", "fuzzyTop1Recall"),
        ("coverage", "coverageMin"),
    )
    trend_parts = []
    for label, key in trend_specs:
        values = [
            float(entry["metrics"][key])
            for entry in history
            if isinstance(entry, dict)
            and isinstance(entry.get("metrics"), dict)
            and isinstance(entry["metrics"].get(key), (int, float))
            and not isinstance(entry["metrics"].get(key), bool)
        ]
        trend_parts.append(f"{label} {sparkline(values, 10)}")
    rows.append("  ".join(trend_parts))
    return "\n".join(rows)


CHECK_METRIC_KEYS = {
    "overrides.alignment": ("overridePassRate", "ratio"),
    "archive.acceptance": ("archiveAcceptRate", "ratio"),
    "fuzzy.retrieval": ("fuzzyTop1Recall", "ratio"),
    "coverage.capture": ("coverageMin", "ratio"),
    "resolver.latency": ("resolverLatencyP95", "ms"),
    "provider.fallback": ("fallbackRate", "ratio"),
    "queue.failures": ("queueNewFailed", "count"),
    "integrity.databases": ("integrityOk", "count"),
    "integrity.gazetteer": ("gazetteerPresent", "count"),
}


def evaluation_check_body(check: dict, report: dict, history: list[dict]) -> str:
    check_id = str(check.get("id") or "")
    value = check.get("value")
    unit = str(check.get("unit") or "")
    baseline = check.get("baseline")
    delta = check.get("delta")
    lines = [
        f"CHECK {check_id}",
        f"area        {check.get('area') or '-'}",
        f"label       {check.get('label') or '-'}",
        f"status      {str(check.get('status') or '-').upper()}",
        f"current     {_format_metric_value(value, unit)}",
        f"baseline    {_format_metric_value(baseline, unit)}",
        (
            "delta       "
            f"{_format_metric_value(delta, unit) if delta is not None else '-'}"
        ),
        f"threshold   {check.get('threshold') or '-'}",
        f"detail      {check.get('detail') or '-'}",
    ]
    metric_spec = CHECK_METRIC_KEYS.get(check_id)
    values = []
    if metric_spec:
        metric_key, metric_unit = metric_spec
        for entry in history:
            if not isinstance(entry, dict):
                continue
            metrics = entry.get("metrics")
            if not isinstance(metrics, dict):
                continue
            metric_value = metrics.get(metric_key)
            if isinstance(metric_value, (int, float)) and not isinstance(
                metric_value, bool
            ):
                values.append(float(metric_value))
        lines.extend([
            "",
            "HISTORY",
            f"  runs      {len(values)}",
            f"  trend     {sparkline(values, 30)}",
        ])
        for entry in history[-7:]:
            if not isinstance(entry, dict):
                continue
            metric_value = (entry.get("metrics") or {}).get(metric_key)
            lines.append(
                f"  {str(entry.get('generatedAt') or '-')[:19]}  "
                f"{str(entry.get('verdict') or '-').upper():5}  "
                f"{_format_metric_value(metric_value, metric_unit)}"
            )
    details = report.get("details") or {}
    examples = []
    if check_id.startswith("overrides."):
        examples = (details.get("overrides") or {}).get("failures") or []
    elif check_id.startswith("archive."):
        archive = details.get("archive") or {}
        examples = archive.get("rejectedExamples") or archive.get("driftExamples") or []
    elif check_id.startswith("fuzzy."):
        examples = (details.get("fuzzy") or {}).get("failures") or []
    elif check_id.startswith("queue."):
        queue_details = details.get("queue") or {}
        examples = (
            queue_details.get("newFailedExamples")
            or queue_details.get("recentFailedExamples")
            or []
        )
    if examples:
        lines.extend(["", "EXAMPLES"])
        for example in examples[:5]:
            lines.append("  " + str(example)[:240])
    return "\n".join(lines)


def evaluation_history_body(entry: dict) -> str:
    metrics = entry.get("metrics") if isinstance(entry.get("metrics"), dict) else {}
    summary = entry.get("summary") if isinstance(entry.get("summary"), dict) else {}
    lines = [
        f"RUN {entry.get('generatedAt') or '-'}",
        f"verdict     {str(entry.get('verdict') or '-').upper()}",
        f"duration    {entry.get('durationSeconds', '-')}s",
        (
            f"checks      passed {summary.get('passed', 0)}  "
            f"warn {summary.get('warned', 0)}  "
            f"fail {summary.get('failed', 0)}  "
            f"skip {summary.get('skipped', 0)}"
        ),
        "",
        "METRICS",
    ]
    for key in sorted(metrics):
        value = metrics[key]
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            suffix = "%" if key.endswith(("Rate", "Recall", "Min")) else ""
            number = value * 100 if suffix else value
            text = (
                f"{number:.1f}{suffix}"
                if isinstance(value, float) else str(value)
            )
        else:
            text = "-" if value is None else str(value)
        lines.append(f"  {key:<24} {text}")
    return "\n".join(lines)


class EvaluationScreen(DialogScreen):
    def __init__(self, title: str, body: str):
        super().__init__()
        self.title_text = title
        self.body = body

    def render_header(self):
        return Text.assemble(
            (" EVALUATION ", "bold reverse"),
            ("  ", ""),
            (self.title_text, "bold"),
        )

    def compose_body(self) -> ComposeResult:
        yield Static(self.body, classes="dialog-content")


class HeaderBar(Static):
    def update_health(
        self,
        health: dict,
        error: str | None = None,
        tz_offset: float = 0,
        updated_seconds: float | None = None,
    ) -> None:
        if not health:
            parts: list[tuple[str, str]] = [
                (" RADIOTOP ", "bold reverse"),
            ]
            if error:
                parts.extend([
                    ("  error:", "dim"),
                    (str(error)[:100], "bold red"),
                ])
            else:
                parts.append(("  waiting for health", "dim"))
            parts.extend([
                ("  tz:", "dim"),
                (tz_label(tz_offset), "bold"),
            ])
            self.update(Content.assemble(*parts))
            return
        gate = (health.get("extractor") or {}).get("gate") or {}
        queue = health.get("queue") or {}
        if health.get("publish_paused"):
            mode = "PAUSED"
            style = "bold yellow"
        elif health.get("dry_run"):
            mode = "DRY-RUN"
            style = "bold cyan"
        else:
            mode = "LIVE"
            style = "bold green"
        alerts = []
        down = False
        for source in health.get("sources") or []:
            cadence = source.get("cadence") or {}
            label = str(source.get("id") or "?")
            if source.get("enabled") and not source.get("capture_running"):
                failures = int(source.get("capture_failures", 0) or 0)
                alerts.append(
                    f"{label} DOWN" + (f" x{failures}" if failures else "")
                )
                down = True
                continue
            if source.get("last_error"):
                alerts.append(f"{label} err")
                down = True
                continue
            exits = int(source.get("capture_exits_last_hour") or 0)
            if exits > 0:
                alerts.append(f"{label} exit x{exits}")
            if cadence.get("alert") == "gap":
                alerts.append(f"{label} gap {cadence.get('lastGapSeconds'):.0f}s")
            elif cadence.get("alert") == "empty":
                alerts.append(
                    f"{label} empty x{cadence.get('emptyStreak', 0)}"
                )
            elif int(cadence.get("gapsLastHour", 0)) > 0:
                alerts.append(f"{label} {cadence.get('gapsLastHour')} gaps/h")
        evaluation_summary = health.get("evaluation") or {}
        eval_text = "-"
        eval_style = "dim"
        if isinstance(evaluation_summary, dict) and evaluation_summary.get("available"):
            verdict = str(evaluation_summary.get("verdict") or "unknown").upper()
            stale = bool(evaluation_summary.get("stale"))
            eval_text = f"{verdict}{'!' if stale else ''}"
            eval_style = (
                "bold red" if verdict == "FAIL" else
                "bold yellow" if stale or verdict == "WARN" else
                "bold green"
            )
        parts = [
            (" RADIOTOP ", "bold reverse"),
            ("  gate:", "dim"),
            (str(gate.get("mode", "?")), "bold"),
            ("  publish:", "dim"),
            (mode, style),
            ("  geo:", "dim"),
            (gazetteer_status(health)[0], gazetteer_status(health)[1]),
            ("  res:", "dim"),
            (resolver_status(health)[0], resolver_status(health)[1]),
            ("  eval:", "dim"),
            (eval_text, eval_style),
            ("  worker:", "dim"),
            ("on" if health.get("worker_running") else "off", "bold"),
            ("  queue:", "dim"),
            (
                f"{queue.get('pending', 0)}/{queue.get('running', 0)}/"
                f"{queue.get('done', 0)}/{queue.get('failed', 0)}",
                "bold",
            ),
        ]
        publish_queue = health.get("publishQueue") or {}
        publish = health.get("publish") or {}
        if publish:
            parts.extend([
                ("  pub:", "dim"),
                (
                    f"{publish.get('published', 0)} ok/"
                    f"{publish.get('apiErrors', 0)} err",
                    "bold yellow" if int(publish.get("apiErrors") or 0) else "bold",
                ),
            ])
        elif publish_queue:
            parts.extend([
                ("  pubq:", "dim"),
                (
                    f"{publish_queue.get('pending', 0)}p/"
                    f"{publish_queue.get('failed', 0)}f",
                    "bold yellow" if int(publish_queue.get("failed") or 0) else "bold",
                ),
            ])
        if alerts:
            parts.extend([
                ("  alert:", "dim"),
                (
                    ", ".join(alerts),
                    "bold red" if down else "bold yellow",
                ),
            ])
        host = health.get("host") or {}
        uptime = float(host.get("uptimeSeconds") or 0)
        today = health.get("today") or {}
        fallback = int(today.get("fallback") or 0)
        rate = today.get("fallbackRate")
        parts.extend([
            ("  up:", "dim"),
            (f"{uptime / 3600:.1f}h", "bold"),
        ])
        if today:
            rate_text = (
                f"{fallback} ({float(rate) * 100:.0f}%)"
                if isinstance(rate, (int, float)) else str(fallback)
            )
            parts.extend([
                ("  fb:", "dim"),
                (rate_text, "bold yellow" if fallback else "bold green"),
            ])
        parts.extend([
            ("  tz:", "dim"),
            (tz_label(tz_offset), "bold"),
        ])
        if updated_seconds is not None:
            freshness = "bold red" if error else (
                "bold yellow" if updated_seconds > 15 else "dim"
            )
            parts.extend([
                ("  updated:", "dim"),
                (duration_text(updated_seconds), freshness),
            ])
        if error:
            parts.extend([
                ("  error:", "dim"),
                (str(error)[:80], "bold red"),
            ])
        self.update(Content.assemble(*parts))


class ProviderBar(Static):
    def update_health(self, health: dict) -> None:
        providers = health.get("providers") or {}
        today = health.get("today") or {}
        gemini = providers.get("gemini") or {}
        cloudflare = providers.get("cloudflare") or {}

        def status(stats: dict, label: str) -> tuple[str, str]:
            cooldown = int(stats.get("cooldownSeconds") or 0)
            if cooldown > 0:
                return f"{label} cooldown {cooldown // 60 or 1}m", "bold yellow"
            last = stats.get("lastSuccessAt")
            if last:
                age = segment_age_seconds(last)
                if age is None:
                    return f"{label} idle", "dim"
                if age > 300:
                    return f"{label} stale {segment_age(last)}", "bold red"
                if age > 120:
                    return f"{label} slow {segment_age(last)}", "bold yellow"
                return f"{label} ok {segment_age(last)}", "bold green"
            if stats.get("lastError"):
                return f"{label} error", "bold red"
            return f"{label} idle", "dim"

        gemini_text, gemini_style = status(gemini, "Gemini")
        cloudflare_text, cloudflare_style = status(
            cloudflare,
            "Cloudflare",
        )
        gemini_age = segment_age_seconds(gemini.get("lastSuccessAt"))
        cloudflare_age = segment_age_seconds(
            cloudflare.get("lastSuccessAt"),
        )
        fallback_only = (
            cloudflare_age is not None
            and cloudflare_age <= 300
            and (gemini_age is None or gemini_age > 300)
        )
        if fallback_only:
            gemini_text = (
                f"Gemini stale {segment_age(gemini.get('lastSuccessAt'))}"
            )
            gemini_style = "bold red"
            cloudflare_text = (
                f"Cloudflare fallback "
                f"{segment_age(cloudflare.get('lastSuccessAt'))}"
            )
            cloudflare_style = "bold yellow"
        today_engines = today.get("engines") or {}
        if int(cloudflare.get("success") or 0) > 0 and not fallback_only:
            cloudflare_text = cloudflare_text.replace("ok ", "fallback ")
        elif int(today_engines.get("cloudflare") or 0) > 0 and not fallback_only:
            cloudflare_text = (
                f"Cloudflare fallback today "
                f"{today_engines.get('cloudflare')}"
            )
            cloudflare_style = "bold green"

        calls = int(gemini.get("calls") or 0) + int(
            cloudflare.get("calls") or 0,
        )
        incident_count = int(today.get("incidents", 0) or 0)
        fallback_rate = today.get("fallbackRate")
        fallback_reasons = today.get("fallbackReasons") or {}
        fallback_text = (
            f"{float(fallback_rate) * 100:.1f}%"
            if isinstance(fallback_rate, (int, float)) else "-"
        )
        reason_text = " ".join(
            f"{key}:{value}" for key, value in fallback_reasons.items()
        )
        fallback_style = (
            "bold yellow"
            if isinstance(fallback_rate, (int, float)) and fallback_rate > 0.25
            else "bold green"
        )
        self.update(Content.assemble(
            (" LLM ", "bold reverse"),
            ("  ", ""),
            (gemini_text, gemini_style),
            ("   ", ""),
            (cloudflare_text, cloudflare_style),
            ("   engine ", "dim"),
            (
                str((health.get("extractor") or {}).get("engine") or "-"),
                "bold",
            ),
            ("  p95 ", "dim"),
            (
                f"G {latency_text(gemini.get('latencyMsP95'))}"
                f"/CF {latency_text(cloudflare.get('latencyMsP95'))}",
                "bold",
            ),
            ("  err ", "dim"),
            (
                f"{int(gemini.get('failures') or 0)}/"
                f"{int(cloudflare.get('failures') or 0)}",
                (
                    "bold red"
                    if int(gemini.get("failures") or 0)
                    + int(cloudflare.get("failures") or 0)
                    else "dim"
                ),
            ),
            ("\n TODAY ", "bold reverse"),
            (
                f" {incident_count} "
                f"{'incident' if incident_count == 1 else 'incidents'}",
                "bold" if today.get("incidents") else "dim",
            ),
            ("  ACC ", "dim"),
            (str(today.get("accident", 0)), "bold"),
            ("  CON ", "dim"),
            (str(today.get("congestion", 0)), "bold"),
            ("  FLOOD ", "dim"),
            (str(today.get("flood", 0)), "bold"),
            ("  OBS ", "dim"),
            (str(today.get("obstruction", 0)), "bold"),
            ("  calls ", "dim"),
            (str(calls), "bold"),
            ("  fb ", "dim"),
            (fallback_text, fallback_style),
            (" ", ""),
            (reason_text, "dim"),
        ))


class ProviderScreen(DialogScreen):
    def __init__(self, health: dict, tz_offset: float = 0):
        super().__init__()
        self.health = health
        self.tz_offset = tz_offset

    def _body(self) -> str:
        providers = self.health.get("providers") or {}
        today = self.health.get("today") or {}
        fallback = (self.health.get("extractor") or {}).get("fallback") or {}
        fallback_rate = today.get("fallbackRate")
        fallback_rate_text = (
            f"{float(fallback_rate) * 100:.1f}%"
            if isinstance(fallback_rate, (int, float)) else "-"
        )
        lines = ["PROVIDER STATUS", ""]
        for name in ("gemini", "cloudflare"):
            stats = providers.get(name) or {}
            lines.extend([
                name.upper(),
                f"  calls       {stats.get('calls', 0)}",
                f"  success     {stats.get('success', 0)}",
                f"  failures    {stats.get('failures', 0)}",
                (
                    "  latency     "
                    f"p50 {latency_text(stats.get('latencyMsP50'))}  "
                    f"p95 {latency_text(stats.get('latencyMsP95'))}  "
                    f"last {latency_text(stats.get('lastLatencyMs'))}"
                ),
                (
                    "  errors      "
                    f"timeout {stats.get('timeouts', 0)}  "
                    f"rate {stats.get('rateLimited', 0)}  "
                    f"http {stats.get('httpErrors', 0)}  "
                    f"network {stats.get('networkErrors', 0)}"
                ),
                f"  errors type {stats.get('errorsByType') or {}}",
                f"  last success {format_timestamp(stats.get('lastSuccessAt'), self.tz_offset)}",
                f"  last error  {stats.get('lastError') or '-'}",
                "",
            ])
        extractor = self.health.get("extractor") or {}
        circuit = extractor.get("geminiCircuit") or {}
        circuit_lines = []
        if isinstance(circuit, dict) and circuit:
            circuit_lines = [
                "",
                "GEMINI RESILIENCE",
                f"  circuit     {circuit.get('state') or '-'}",
                (
                    "  failures    "
                    f"{circuit.get('failures', 0)}/{circuit.get('threshold', 0)}"
                    f"  cooldown {circuit.get('cooldownSeconds', 0)}s"
                ),
                f"  last status {circuit.get('lastStatus', '-')}",
                (
                    "  last call   "
                    f"attempts {extractor.get('lastGeminiAttempts', 0)}  "
                    f"retries {extractor.get('lastGeminiRetries', 0)}"
                ),
                f"  opened at   {format_timestamp(circuit.get('lastOpenedAt'), self.tz_offset)}",
            ]
        lines.extend([
            *circuit_lines,
            "RULES",
            "  status      ready (local fallback)",
            "",
            "FALLBACK",
            f"  total       {fallback.get('total', 0)}",
            f"  by reason   {fallback.get('byReason') or {}}",
            f"  last reason {fallback.get('lastReason') or '-'}",
            f"  last at     {format_timestamp(fallback.get('lastAt'), self.tz_offset)}",
            "",
            f"TODAY {today.get('localDate') or ''}",
            f"  incidents   {today.get('incidents', 0)}",
            f"  accident    {today.get('accident', 0)}",
            f"  congestion  {today.get('congestion', 0)}",
            f"  flood       {today.get('flood', 0)}",
            f"  obstruction {today.get('obstruction', 0)}",
            f"  engines     {today.get('engines') or {}}",
            f"  precision   {today.get('precision') or {}}",
            f"  fallback    {today.get('fallback', 0)} ({fallback_rate_text})",
            f"  fb reasons  {today.get('fallbackReasons') or {}}",
            (
                "  extraction  "
                f"p50 {latency_text(today.get('extractionLatencyMsP50'))}  "
                f"p95 {latency_text(today.get('extractionLatencyMsP95'))}"
            ),
            (
                "  resolver    "
                f"p50 {latency_text(today.get('resolverLatencyMsP50'))}  "
                f"p95 {latency_text(today.get('resolverLatencyMsP95'))}"
            ),
            "",
        ])
        return "\n".join(lines)

    def render_header(self):
        return Text.assemble(
            (" PROVIDERS ", "bold reverse"),
            ("  ", ""),
            ("Gemini / Cloudflare / rules", "dim"),
        )

    def compose_body(self) -> ComposeResult:
        yield Static(self._body(), classes="dialog-content")


class PipelineScreen(DialogScreen):
    def __init__(self, health: dict, tz_offset: float = 0):
        super().__init__()
        self.health = health
        self.tz_offset = tz_offset

    def _body(self) -> str:
        gazetteer = self.health.get("gazetteer") or {}
        extractor = self.health.get("extractor") or {}
        resolver = extractor.get("resolver") or self.health.get("resolver") or {}
        counts = gazetteer.get("counts") or {}
        pipeline_label, _ = gazetteer_status(self.health)
        resolver_label, _ = resolver_status(self.health)
        retention = self.health.get("retention") or {}
        retention_lines: list[str] = []
        if isinstance(retention, dict) and retention:
            used = retention.get("bytes")
            limit = retention.get("limitBytes")
            count = retention.get("count")
            oldest = retention.get("oldestAgeSeconds")
            newest = retention.get("newestAgeSeconds")
            age = (
                f"{duration_text(int(oldest))} / {duration_text(int(newest))}"
                if isinstance(oldest, (int, float))
                and isinstance(newest, (int, float))
                and oldest >= 0
                and newest >= 0
                and count
                else "-"
            )
            percent = (
                f"  {used / limit * 100:.0f}%"
                if isinstance(used, (int, float))
                and isinstance(limit, (int, float))
                and limit > 0
                else ""
            )
            retention_lines = [
                "",
                "RETENTION",
                (
                    "  audio        "
                    f"{human_bytes(used) if isinstance(used, (int, float)) else '-'}"
                    " / "
                    f"{human_bytes(limit) if isinstance(limit, (int, float)) and limit > 0 else 'off'}"
                    f"{percent}"
                    f"  ({int(count) if isinstance(count, (int, float)) else 0} files)"
                ),
                f"  oldest/newest {age}",
                f"  directory    {retention.get('path') or '-'}",
            ]
        worker_music = self.health.get("workerMusic") or {}
        worker_lines: list[str] = []
        if isinstance(worker_music, dict) and worker_music:
            worker_lines = [
                "",
                "WORKER MUSIC",
                f"  enabled      {'yes' if worker_music.get('enabled') else 'no'}",
                (
                    "  checked      "
                    f"{worker_music.get('checked', 0)}  "
                    f"skipped {worker_music.get('skipped', 0)}"
                ),
                (
                    "  errors       "
                    f"total {worker_music.get('errors', 0)}  "
                    f"last hour {worker_music.get('errorsLastHour', 0)}  "
                    f"consecutive {worker_music.get('consecutiveErrors', 0)}"
                ),
                (
                    "  last success "
                    f"{format_timestamp(worker_music.get('lastSuccessAt'), self.tz_offset) or '-'}"
                ),
                f"  last error   {worker_music.get('lastError') or '-'}",
                (
                    "  error at     "
                    f"{format_timestamp(worker_music.get('lastErrorAt'), self.tz_offset) or '-'}"
                ),
            ]
        sources = self.health.get("sources") or []
        ingest_lines: list[str] = []
        if sources:
            ingest_lines = ["", "INGEST"]
            for source in sources:
                if not isinstance(source, dict):
                    continue
                source_label = str(source.get("id") or "?")
                capture = "capturing" if source.get("capture_running") else "stopped"
                segment_age = age_seconds(source.get("last_segment_at"))
                segment_text = (
                    f"{duration_text(segment_age)} ago"
                    if segment_age is not None else "-"
                )
                cadence = source.get("cadence") or {}
                ingest_lines.extend([
                    f"  [{source_label}] {capture}  last segment {segment_text}",
                    (
                        "    exits/h        "
                        f"{int(source.get('capture_exits_last_hour') or 0)}  "
                        f"stalls/h {int(source.get('capture_stalls_last_hour') or 0)}  "
                        f"capture failures {source.get('capture_failures', 0)}"
                    ),
                    (
                        "    last exit      "
                        f"{format_timestamp(source.get('last_capture_exit_at'), self.tz_offset) or '-'}"
                    ),
                    f"    exit reason    {source.get('last_capture_exit_reason') or '-'}",
                    (
                        "    cadence        "
                        f"alert {cadence.get('alert') or '-'}  "
                        f"gap {cadence.get('lastGapSeconds', '-')}s  "
                        f"empty {cadence.get('emptyStreak', 0)}  "
                        f"gaps/h {cadence.get('gapsLastHour', 0)}"
                    ),
                ])
        lines = [
            "PIPELINE / GAZETTEER",
            "",
            f"  pipeline     {pipeline_label}",
            f"  format       {gazetteer.get('format') or '-'}",
            f"  path         {gazetteer.get('path') or '-'}",
            f"  schema       {gazetteer.get('schemaVersion') or '-'}",
            f"  spatialite   {gazetteer.get('spatialiteVersion') or '-'}",
            f"  built at     {gazetteer.get('builtAt') or '-'}",
            f"  admin        {gazetteer.get('adminVersion') or '-'}",
            f"  entries      {gazetteer.get('entries') or '-'}",
            f"  counts       {counts or {}}",
            f"  roads        {counts.get('roads', '-')}",
            f"  components   {counts.get('roadComponents', '-')}",
            (
                "  intersections "
                f"{counts.get('intersections', '-')}  "
                f"derived {counts.get('derivedIntersections', '-')}"
            ),
            (
                "  anchors      "
                f"{counts.get('anchors', '-')}  "
                f"poi {counts.get('poiAnchors', '-')}"
            ),
            f"  aliases      {counts.get('aliases', '-')}",
            "",
            "RESOLVER",
            f"  status       {resolver_label}",
            f"  engine       {resolver.get('engine') or '-'}",
            (
                "  latency      "
                f"p50 {latency_text(resolver.get('latencyMsP50'))}  "
                f"p95 {latency_text(resolver.get('latencyMsP95'))}  "
                f"last {latency_text(resolver.get('lastLatencyMs'))}"
            ),
            f"  last success {format_timestamp(resolver.get('lastSuccessAt'), self.tz_offset)}",
            f"  last error   {resolver.get('lastError') or '-'}",
            *worker_lines,
            *ingest_lines,
            *retention_lines,
            "",
            "Esc / q close",
        ]
        return "\n".join(lines)

    def render_header(self):
        return Text.assemble(
            (" PIPELINE ", "bold reverse"),
            ("  ", ""),
            ("SpatiaLite gazetteer and resolver", "dim"),
        )

    def compose_body(self) -> ComposeResult:
        yield Static(self._body(), classes="dialog-content")


def parse_retention_gb(value: str) -> float:
    text = str(value or "").strip().replace(",", ".")
    if not text:
        raise ValueError("enter a retention cap in GB")
    try:
        number = float(text)
    except ValueError as error:
        raise ValueError("retention must be a number in GB") from error
    if not math.isfinite(number):
        raise ValueError("retention must be finite")
    if number < 0:
        raise ValueError("retention must be zero or greater")
    if number > 1024:
        raise ValueError("retention must not exceed 1024 GB")
    return round(number, 4)


class SettingsScreen(DialogScreen):
    def __init__(self, health: dict, tz_offset: float = 0):
        super().__init__(hint="Enter save    Esc / q cancel")
        self.health = health
        self.tz_offset = tz_offset
        settings = health.get("settings") or {}
        retention = health.get("retention") or {}
        raw_gb = settings.get("audioRetentionGb", retention.get("audioRetentionGb"))
        try:
            self.current_gb = max(0.0, float(raw_gb))
        except (TypeError, ValueError):
            self.current_gb = 0.0

    def _body(self) -> str:
        retention = self.health.get("retention") or {}
        host = self.health.get("host") or {}
        resources = host.get("resources") or {}
        disk = resources.get("dataDisk") or {}
        used = retention.get("bytes")
        limit = retention.get("limitBytes")
        count = retention.get("count")
        oldest = retention.get("oldestAgeSeconds")
        newest = retention.get("newestAgeSeconds")
        free = disk.get("freeBytes")
        lines = [
            "AUDIO RETENTION",
            "",
            f"  current cap  {self.current_gb:.2f} GB",
            f"  enabled      {'yes' if limit and int(limit) > 0 else 'no'}",
            (
                "  retained     "
                f"{human_bytes(used) if isinstance(used, (int, float)) else '-'}"
                f"  ({int(count) if isinstance(count, (int, float)) else 0} files)"
            ),
            (
                "  limit        "
                f"{human_bytes(limit) if isinstance(limit, (int, float)) and limit > 0 else 'off'}"
            ),
            (
                "  oldest       "
                f"{duration_text(int(oldest)) if isinstance(oldest, (int, float)) and oldest >= 0 and count else '-'}"
            ),
            (
                "  newest       "
                f"{duration_text(int(newest)) if isinstance(newest, (int, float)) and newest >= 0 and count else '-'}"
            ),
            (
                "  free disk    "
                f"{human_bytes(free) if isinstance(free, (int, float)) else '-'}"
            ),
            f"  directory    {retention.get('path') or '-'}",
            "",
            "Enter a cap in GB; 0 disables retention and prunes the archive.",
        ]
        return "\n".join(lines)

    def render_header(self):
        return Text.assemble(
            (" SETTINGS ", "bold reverse"),
            ("  ", ""),
            ("Audio retention", "dim"),
        )

    def compose_body(self) -> ComposeResult:
        yield Static(self._body(), classes="dialog-content")
        yield Input(
            value=f"{self.current_gb:g}",
            placeholder="GB (0 disables)",
            id="retention-input",
        )
        yield Horizontal(
            Button("Save", variant="primary", id="settings-save"),
            Button("Cancel", variant="default", id="settings-cancel"),
            classes="confirm-buttons",
        )
        yield Static("", id="settings-error", classes="dialog-content")

    def on_mount(self) -> None:
        super().on_mount()
        self.call_after_refresh(
            self.query_one("#retention-input", Input).focus
        )

    def _save(self) -> None:
        try:
            value = parse_retention_gb(
                self.query_one("#retention-input", Input).value
            )
        except ValueError as error:
            self.query_one("#settings-error", Static).update(str(error))
            return
        self.dismiss({"audioRetentionGb": value})

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self._save()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "settings-save":
            event.stop()
            self._save()
        elif event.button.id == "settings-cancel":
            event.stop()
            self.dismiss(None)


class HotspotScreen(DialogScreen):
    def __init__(self, report: dict):
        super().__init__()
        self.report = report

    def _body(self) -> str:
        totals = self.report.get("totals") or {}
        rows = self.report.get("roads") or []
        lines = [
            (
                f"HOTSPOTS  incidents {totals.get('incidents', 0)}  "
                f"segments {totals.get('segments', 0)}  "
                f"blackspots {totals.get('blackspots', 0)}  "
                f"bottlenecks {totals.get('bottlenecks', 0)}  "
                f"fallback {totals.get('fallback', 0)}"
            ),
            "",
            (
                f"{'road':26} {'inc':>4} {'acc':>4} {'con':>4} "
                f"{'cf':>3} {'peak':>7} {'seg':>3} {'flag':>10}"
            ),
        ]
        for item in rows[:40]:
            flag = ""
            if item.get("blackspot"):
                flag += "BLACKSPOT"
            if item.get("bottleneck"):
                flag += " BOTTLENECK"
            peak_hour = int(item.get("peakHour", -1) or -1)
            peak = (
                f"{peak_hour:02d}h {float(item.get('peakShare') or 0):.0%}"
                if peak_hour >= 0 else "-"
            )
            lines.append(
                f"{str(item.get('road') or '?')[:26]:26} "
                f"{int(item.get('incidents') or 0):>4} "
                f"{int(item.get('accident') or 0):>4} "
                f"{int(item.get('congestion') or 0):>4} "
                f"{int(item.get('fallback') or 0):>3} "
                f"{peak:>7} "
                f"{'Y' if item.get('segmentId') else '-':>3} "
                f"{flag:>10}"
            )
        lines.extend(["", "Esc / q close"])
        return "\n".join(lines)

    def render_header(self):
        return Text.assemble(
            (" HOTSPOTS ", "bold reverse"),
            ("  ", ""),
            ("7-day road report", "dim"),
        )

    def compose_body(self) -> ComposeResult:
        yield Static(self._body(), classes="dialog-content")


class SourcePanel(Static):
    can_focus = True

    def __init__(self, source_id: str, pane=None):
        super().__init__()
        self.source_id = source_id
        self.pane = pane
        self.source: dict = {}
        self.incident_counts: dict[str, int] = {
            "confirmed": 0,
            "candidates": 0,
            "duplicates": 0,
        }
        self.history: deque[float] = deque(maxlen=36)

    def on_focus(self) -> None:
        target = self.pane if self.pane is not None else self.app
        try:
            target.selected_id = self.source_id
        except Exception:
            pass

    def update_source(
        self,
        source: dict,
        done: int,
        incident_counts: dict[str, int] | None = None,
    ) -> None:
        previous = self.source.get("queue", {}).get("done", done)
        self.history.append(max(0, done - previous))
        self.source = source
        self.incident_counts = incident_counts or {
            "confirmed": 0,
            "candidates": 0,
            "duplicates": 0,
        }
        self.update(self._render())

    def _render(self) -> Content:
        source = self.source
        name = str(source.get("name") or self.source_id)
        frequency = str(source.get("frequency") or "")
        enabled = bool(source.get("enabled"))
        capture = bool(source.get("capture_running"))
        error = source.get("last_error")
        queue = source.get("queue") or {}
        storage = (source.get("storage") or {}).get("segments") or {}
        extractor = source.get("extractor") or {}
        gate = extractor.get("gate") or {}
        dedupe = extractor.get("dedupe") or {}
        cadence = source.get("cadence") or {}
        window_state = str(source.get("windowState") or "live")
        off_air = str(source.get("offAirState") or "live")
        alert = cadence.get("alert")
        empty_streak = int(cadence.get("emptyStreak") or 0)
        exits_hour = int(source.get("capture_exits_last_hour") or 0)
        exit_reason = source.get("last_capture_exit_reason")
        exit_at = source.get("last_capture_exit_at")
        if not enabled:
            color = "gray"
            state = "DISABLED"
            state_class = "disabled"
        elif error:
            color = "red"
            state = "ERROR"
            state_class = "error"
        elif window_state == "off-hours":
            color = "gray"
            state = "OFF-HOURS"
            state_class = "offhours"
        elif off_air == "off-air":
            color = "gray"
            state = "OFF-AIR"
            state_class = "offair"
        elif off_air == "quiet":
            color = "gray"
            state = "QUIET"
            state_class = "quiet"
        elif alert == "empty":
            color = "yellow"
            state = "DEGRADED"
            state_class = "degraded"
        elif capture:
            color = "green"
            state = "CAPTURE"
            state_class = "capture"
        else:
            color = "yellow"
            state = "STOPPED"
            state_class = "stopped"
        for class_name in (
            "disabled", "error", "capture", "stopped",
            "offhours", "offair", "quiet", "degraded",
        ):
            self.remove_class(class_name)
        self.add_class(state_class)
        failed = int(queue.get("failed", 0) or 0)
        parts: list[tuple[str, str]] = [
            (state, f"bold {color}"),
        ]
        if alert == "empty":
            parts.append((f" empty×{empty_streak}", "yellow"))
        parts.extend([
            ("\nlast ", "dim"),
            (segment_age(source.get("last_segment_at")), "bold"),
            ("  queue ", "dim"),
            (
                f"{queue.get('pending', 0)}/{queue.get('running', 0)}/"
                f"{queue.get('done', 0)}/{failed}",
                "bold red" if failed else "bold",
            ),
            ("\ngate ", "dim"),
            (f"{gate.get('calls', 0)}/{gate.get('skips', 0)}", "bold"),
        ])
        if gate.get("hot"):
            parts.append((f"  hot {len(gate['hot'])}", "bold yellow"))
        gap = cadence.get("lastGapSeconds")
        gap_text = f"{float(gap):.0f}s" if isinstance(gap, (int, float)) else "-"
        streak = int(cadence.get("emptyStreak", 0) or 0)
        cadence_style = "bold yellow" if cadence.get("alert") else ""
        parts.extend([
            ("  gap ", "dim"),
            (gap_text, cadence_style),
            ("  empty ", "dim"),
            (str(streak), cadence_style),
            ("  gaps/h ", "dim"),
            (str(cadence.get("gapsLastHour", 0)), ""),
            ("\ndedupe ", "dim"),
            (
                f"{dedupe.get('duplicates', 0)}d/"
                f"{dedupe.get('repeats', 0)}r/{dedupe.get('updates', 0)}u",
                "bold",
            ),
            ("  storage ", "dim"),
            (
                f"{human_bytes(float(storage.get('bytes', 0)))} "
                f"({storage.get('count', 0)})",
                "bold",
            ),
            ("\nincidents ", "dim"),
            (
                f"{self.incident_counts.get('confirmed', 0)}C "
                f"{self.incident_counts.get('candidates', 0)}K "
                f"{self.incident_counts.get('duplicates', 0)}D",
                "bold green",
            ),
            ("  ", ""),
            (sparkline(list(self.history)), color),
        ])
        exit_age = f"{segment_age(exit_at)} ago" if exit_at else "-"
        reason_text = str(exit_reason or "").strip()
        if len(reason_text) > 40:
            reason_text = reason_text[:39].rstrip() + "…"
        if not reason_text:
            reason_text = (
                "no capture exits"
                if not exits_hour and not exit_at else "-"
            )
        parts.extend([
            ("\nexits ", "dim"),
            (f"{exits_hour}/h", "yellow" if exits_hour else "bold"),
            (f"  {exit_age}", "dim"),
            (
                f"  {reason_text}",
                "yellow" if exits_hour and exit_reason else "dim",
            ),
        ])
        if error:
            parts.append((f"\n{str(error)[:80]}", "red"))
        self.border_title = name
        self.border_subtitle = frequency
        return Content.assemble(*parts)


class IncidentScreen(DialogScreen):
    def __init__(self, record: dict, tz_offset: float = 0):
        super().__init__(
            hint="Esc / q close    arrows / page keys scroll evidence and transcript",
        )
        self.record = record
        self.tz_offset = tz_offset

    def _header(self) -> Content:
        record = self.record
        incident_type = str(record.get("type") or "INCIDENT")
        colors = {
            "ACCIDENT": "red",
            "FLOOD": "cyan",
            "OBSTRUCTION": "yellow",
            "CONGESTION": "orange",
        }
        color = colors.get(incident_type, "white")
        return Content.assemble(
            (f" {incident_type} ", f"bold reverse {color}"),
            ("  ", ""),
            (str(record.get("matchedLabel") or "unknown location"), "bold"),
        )

    def _summary(self) -> Content:
        record = self.record
        duration = record.get("durationSeconds")
        gap = record.get("gapBeforeSeconds")
        duration_text = (
            f"{float(duration):.1f}s"
            if isinstance(duration, (int, float)) else "-"
        )
        gap_text = f"{float(gap):.1f}s" if isinstance(gap, (int, float)) else "-"
        override_action = str(record.get("overrideAction") or "")
        override_reason = str(record.get("overrideReason") or "")
        override_style = "bold red" if override_action == "reject" else ""
        backfill_raw = record.get("backfill")
        backfill = backfill_raw if isinstance(backfill_raw, dict) else {}
        quarantine_reason = str(
            record.get("backfillQuarantineReason")
            or record.get("quarantineReason")
            or "-"
        )
        match_score = record.get("matchScore")
        match_margin = record.get("matchMargin")
        collision_count = record.get("collisionCount")
        score_text = (
            f"{float(match_score):.1f}"
            if isinstance(match_score, (int, float)) and
            not isinstance(match_score, bool) else "-"
        )
        margin_text = (
            f"{float(match_margin):.1f}"
            if isinstance(match_margin, (int, float)) and
            not isinstance(match_margin, bool) else "-"
        )
        collision_text = (
            str(collision_count)
            if collision_count is not None else "-"
        )
        backfill_text = (
            f"{backfill.get('status') or '-'} / "
            f"{backfill.get('method') or '-'}"
        )
        state = str(record.get("candidateState") or "unknown")
        state_style = (
            "bold green" if state == "confirmed"
            else "bold yellow" if state == "watch"
            else "bold red" if state == "rejected"
            else "dim"
        )
        return Content.assemble(
            ("aired      ", "dim"),
            (
                format_timestamp(
                    record.get("segmentStart") or record.get("ts"),
                    self.tz_offset,
                ),
                "bold",
            ),
            ("\nprocessed  ", "dim"),
            (
                format_timestamp(
                    record.get("processedAt") or record.get("ts"),
                    self.tz_offset,
                ),
                "",
            ),
            ("  duration ", "dim"),
            (duration_text, ""),
            ("  gap ", "dim"),
            (gap_text, ""),
            ("\nsource     ", "dim"),
            (str(record.get("source") or "-"), "bold"),
            ("  ", ""),
            (str(record.get("station") or ""), ""),
            ("\nconfidence ", "dim"),
            (str(record.get("confidence") or "-"), "bold"),
            ("  provider ", "dim"),
            (engine_label(record), "bold"),
            ("  severity ", "dim"),
            (str(record.get("severity") or "-"), ""),
            ("\nfallback   ", "dim"),
            (
                "yes" if is_fallback(record) else "no",
                "bold yellow" if is_fallback(record) else "",
            ),
            ("  raw ", "dim"),
            (str(record.get("providerConfidence") or "-"), ""),
            ("  why ", "dim"),
            (str(record.get("fallbackReason") or "-"), ""),
            ("\nmatch      ", "dim"),
            (str(record.get("matchMethod") or "-"), "bold"),
            ("  score ", "dim"),
            (score_text, ""),
            ("  margin ", "dim"),
            (margin_text, ""),
            ("  collision ", "dim"),
            (collision_text, ""),
            ("\nlatency    ", "dim"),
            (
                f"extract {latency_text(record.get('extractionLatencyMs'))}  "
                f"resolve {latency_text(record.get('resolverLatencyMs'))}",
                "",
            ),
            ("\nstate      ", "dim"),
            (state.upper(), state_style),
            ("  reason ", "dim"),
            (str(record.get("candidateReason") or "-"), ""),
            ("\nmentions   ", "dim"),
            (str(record.get("watchMentionCount") or "-"), ""),
            ("  priority ", "dim"),
            (str(record.get("watchPriority") or "-"), ""),
            ("\nquality    ", "dim"),
            (str(record.get("locationQuality") or "-"), ""),
            ("  scope ", "dim"),
            (
                "excluded" if record.get("outOfScope") else "hcmc",
                "bold red" if record.get("outOfScope") else "",
            ),
            ("  cluster ", "dim"),
            (str(record.get("clusterId") or "-"), ""),
            ("  duplicate ", "dim"),
            (str(record.get("duplicateOf") or "-"), ""),
            ("\npublish    ", "dim"),
            (
                "publishable" if record.get("publishable") else "not publishable",
                "bold green" if record.get("publishable") else "dim",
            ),
            ("  cleared ", "dim"),
            (str(record.get("cleared") or "-"), ""),
            ("\nsegment    ", "dim"),
            (str(record.get("segment") or "-"), ""),
            ("\ngate       ", "dim"),
            (str(record.get("gate") or "-"), ""),
            ("  engine ", "dim"),
            (str(record.get("engine") or "-"), ""),
            ("\nlocate     ", "dim"),
            (
                f"precision {record.get('locationPrecision') or '-'}  "
                f"entity {record.get('entityId') or '-'}  "
                f"component {record.get('componentId') or '-'}",
                "",
            ),
            ("\noverride   ", "dim"),
            (override_action or "-", override_style),
            ("  note ", "dim"),
            (override_reason or "-", ""),
            ("\nbackfill   ", "dim"),
            (backfill_text, ""),
            ("  quarantine ", "dim"),
            (
                quarantine_reason,
                "bold red" if quarantine_reason != "-" else "",
            ),
            ("\nalso       ", "dim"),
            (", ".join(record.get("alsoLabels") or []) or "-", ""),
            ("\nlat/lng    ", "dim"),
            (f"{record.get('lat')}, {record.get('lng')}", ""),
        )

    def _evidence(self) -> Content:
        quote = str(self.record.get("quote") or "")
        return Content.assemble(
            ("Evidence\n", "bold"),
            (quote or "(no evidence quote)", "italic"),
        )

    def _transcript(self) -> str:
        return str(self.record.get("transcript") or "(empty transcript)")

    def render_header(self):
        return self._header()

    def compose_body(self) -> ComposeResult:
        yield Static(self._summary(), id="detail-summary", classes="dialog-content")
        yield Static(self._evidence(), id="detail-evidence", classes="dialog-content")
        yield Static(self._transcript(), id="detail-transcript", classes="dialog-content")


class RadiotopPane(ServicePane):
    tab_id = "radio"
    tab_title = "Radio"
    hints = "r refresh  p pause  E evaluation  h history  f source  g view  c state  ? help"
    DEFAULT_CSS = """
    #sources {
        height: auto;
        min-height: 8;
        layout: horizontal;
        overflow-x: auto;
        padding: 0 1;
        margin: 0 1;
    }
    SourcePanel {
        width: 1fr;
        min-width: 38;
        height: auto;
        min-height: 9;
        margin: 0 1;
        padding: 0 1;
        border: round $panel;
    }
    SourcePanel.capture {
        border: round green;
    }
    SourcePanel.stopped {
        border: round yellow;
    }
    SourcePanel.error {
        border: round red;
    }
    SourcePanel.disabled {
        border: round gray;
    }
    SourcePanel.offhours {
        border: round gray;
    }
    SourcePanel.offair {
        border: round gray;
    }
    SourcePanel.quiet {
        border: round gray;
    }
    SourcePanel.degraded {
        border: round yellow;
    }
    #bottom {
        height: 1fr;
        min-height: 12;
        border-top: solid $panel;
    }
    #incidents, #events, #evaluation {
        height: 1fr;
    }
    #incidents-header, #evaluation-header {
        height: auto;
        padding: 0 1;
        color: $text;
        background: $panel;
    }
    #evaluation-cards {
        height: auto;
        min-height: 3;
        padding: 0 1;
        color: $text;
    }
    #incidents-table, #evaluation-table {
        height: 1fr;
    }
    #events-log {
        height: 1fr;
        padding: 0 1;
    }
    .dialog-content {
        height: auto;
    }
    """

    BINDINGS = [
        Binding("r", "refresh", "Refresh"),
        Binding("space", "toggle_source", "Toggle", show=False),
        Binding("p", "toggle_publish", "Pause"),
        Binding("R", "restart_source", "Restart", show=False),
        Binding("P", "provider_details", "Providers", show=False),
        Binding("I", "pipeline_details", "Pipeline", show=False),
        Binding("S", "settings", "Settings", show=False),
        Binding("H", "hotspot_details", "Hotspots", show=False),
        Binding("E", "focus_evaluation", "Evaluation", show=False),
        Binding("h", "toggle_eval_history", "Eval history", show=False),
        Binding("i", "focus_incidents", "Incidents", show=False),
        Binding("e", "focus_events", "Events", show=False),
        Binding("f", "cycle_source_filter", "Filter"),
        Binding("g", "toggle_incident_view", "Grouped", show=False),
        Binding("c", "cycle_state_filter", "State"),
        Binding("w", "cycle_event_filter", "Warn", show=False),
        Binding("l", "focus_events", "Events", show=False),
        Binding("z", "timezone_up", "TZ+", show=False),
        Binding("Z", "timezone_down", "TZ-", show=False),
        Binding("left", "prev_source", "Prev", show=False),
        Binding("right", "next_source", "Next", show=False),
        Binding("tab", "next_source", "Next", show=False),
        Binding("shift+tab", "prev_source", "Prev", show=False),
        Binding("question_mark", "help", "Help"),
    ]

    def __init__(
        self,
        client: RadioClient,
        refresh_seconds: float = 5.0,
        tz_offset_hours: float = 0.0,
        fan_url: str = "",
    ):
        super().__init__()
        self.client = client
        self.refresh_seconds = max(0.5, refresh_seconds)
        self.tz_offset_hours = tz_offset_hours
        self.fan_url = fan_url
        self.fan_status: dict | None = None
        self.fan_error: str | None = None
        self.health: dict = {}
        self.panels: dict[str, SourcePanel] = {}
        self.selected_id: str | None = None
        self.event_seq = 0
        self.event_records: list[dict] = []
        self.event_filter = "all"
        self.incident_seq = 0
        self.incident_records: list[dict] = []
        self.incident_summary: dict = {}
        self.projection_revision = None
        self.incident_view = "grouped"
        self.state_filter = "all"
        self.audit: dict = {}
        self.evaluation: dict = {}
        self.evaluation_history: list[dict] = []
        self.evaluation_view = "checks"
        self.visible_evaluation_checks: list[dict] = []
        self.visible_evaluation_history: list[dict] = []
        self.visible_incidents: list[dict] = []
        self.source_filter: str | None = None
        self._table_key = None
        self._eval_table_key = None
        self.error: str | None = None
        self._audit_polled_at = 0.0
        self._evaluation_polled_at = 0.0
        self._last_success_at: float | None = None
        self._refresh_lock = threading.Lock()

    def compose(self) -> ComposeResult:
        yield HeaderBar(id="header")
        yield ProviderBar(id="providers")
        yield Horizontal(id="sources")
        with Horizontal(id="resources", classes="resource-grid"):
            yield Static(id="host-resources", classes="resource-card")
            yield Static(id="radio-resources", classes="resource-card")
            yield Static(id="coral-resources", classes="resource-card")
        with TabbedContent(initial="incidents", id="bottom"):
            with TabPane("Incidents", id="incidents"):
                yield Static(id="incidents-header")
                yield DataTable(id="incidents-table")
            with TabPane("Events", id="events"):
                yield RichLog(id="events-log", highlight=False, markup=False)
            with TabPane("Evaluation", id="evaluation"):
                yield Static(id="evaluation-header")
                yield Static(id="evaluation-cards")
                yield DataTable(id="evaluation-table")

    def on_mount(self) -> None:
        self.query_one(HeaderBar).update_health(
            {},
            tz_offset=self.tz_offset_hours,
            updated_seconds=0,
        )
        self.query_one(ProviderBar).update_health({})
        self.update_resources({})
        table = self.query_one("#incidents-table", DataTable)
        table.cursor_type = "row"
        table.zebra_stripes = True
        table.add_column("Aired", width=24)
        table.add_column("Src", width=6)
        table.add_column("Type", width=11)
        table.add_column("State", width=10)
        table.add_column("Location", width=44)
        table.add_column("Conf", width=5)
        table.add_column("Info", width=20)
        eval_table = self.query_one("#evaluation-table", DataTable)
        eval_table.cursor_type = "row"
        eval_table.zebra_stripes = True
        self.set_interval(self.refresh_seconds, self.refresh_data)
        self.refresh_data()

    def update_resource_layout(self) -> None:
        container = self.query_one("#resources", Horizontal)
        coral_box = self.query_one("#coral-resources", Static)
        visible = 3 if coral_box.display else 2
        if (
            should_stack_resources(self.size.width, visible)
            and self.size.height >= 55
        ):
            container.add_class("stacked")
        else:
            container.remove_class("stacked")

    def on_resize(self, event) -> None:
        self.update_resource_layout()

    def update_resources(self, health: dict) -> None:
        host = health.get("host") or {}
        res = host.get("resources") or {}
        host_box = self.query_one("#host-resources", Static)
        radio_box = self.query_one("#radio-resources", Static)
        coral_box = self.query_one("#coral-resources", Static)
        container = self.query_one("#resources", Horizontal)
        coral = health.get("coral") or health.get("music")
        host_box.update(
            pi_resources_text(
                res,
                self.fan_status,
                self.fan_error,
                include_uptime=False,
            )
        )
        radio_box.update(radio_service_text(health))
        if coral is None:
            container.add_class("local")
            coral_box.display = False
        else:
            container.remove_class("local")
            coral_box.display = True
            coral_box.update(coral_resources_text(coral))
        self.update_resource_layout()

    @work(thread=True, exclusive=True, group="poll")
    def refresh_data(self) -> None:
        if not self._refresh_lock.acquire(blocking=False):
            return
        try:
            try:
                health = self.client.health()
                revision = health.get("projection_built_at")
                full = not (revision and revision == self.projection_revision)
                now = time.monotonic()
                audit_due = full or now - self._audit_polled_at >= 60.0
                evaluation_due = (
                    full or now - self._evaluation_polled_at >= 60.0
                )
                with ThreadPoolExecutor(max_workers=5) as pool:
                    incidents_future = pool.submit(
                        self.client.incidents,
                        0 if full else self.incident_seq,
                        view=self.incident_view,
                    )
                    events_future = pool.submit(
                        self.client.events,
                        self.event_seq,
                    )
                    audit_future = (
                        pool.submit(self.client.audit) if audit_due else None
                    )
                    evaluation_future = (
                        pool.submit(self.client.evaluation)
                        if evaluation_due and hasattr(self.client, "evaluation")
                        else None
                    )
                    fan_future = pool.submit(fetch_fan_status, self.fan_url)
                    incidents = incidents_future.result()
                    events = events_future.result()
                    audit = None
                    if audit_future is not None:
                        try:
                            audit = audit_future.result()
                            self._audit_polled_at = now
                        except RadioError:
                            audit = None
                    evaluation = None
                    if evaluation_future is not None:
                        try:
                            evaluation = evaluation_future.result()
                            self._evaluation_polled_at = now
                        except RadioError:
                            evaluation = None
                    fan_status, fan_error = fan_future.result()
            except RadioError as error:
                self.call_from_thread(self.show_error, str(error))
                return
            self.call_from_thread(
                self.apply_snapshot,
                health,
                events,
                incidents,
                audit,
                full,
                fan_status,
                fan_error,
                evaluation,
            )
        finally:
            self._refresh_lock.release()

    def show_error(self, message: str) -> None:
        self.error = message
        self.report_status("ERR")
        updated = (
            time.monotonic() - self._last_success_at
            if self._last_success_at is not None else None
        )
        self.query_one(HeaderBar).update_health(
            self.health,
            message,
            self.tz_offset_hours,
            updated_seconds=updated,
        )

    def apply_snapshot(
        self,
        health: dict,
        events: dict,
        incidents_payload: dict,
        audit: dict | None = None,
        full: bool = False,
        fan_status: dict | None = None,
        fan_error: str | None = None,
        evaluation: dict | None = None,
    ) -> None:
        self.error = None
        self.health = health
        self.fan_status = fan_status
        self.fan_error = fan_error
        self._last_success_at = time.monotonic()
        self.projection_revision = (
            health.get("projection_built_at") or self.projection_revision
        )
        if audit is not None:
            self.audit = audit
        if isinstance(evaluation, dict):
            self.evaluation = evaluation
            self.evaluation_history = list(evaluation.get("history") or [])
            self._eval_table_key = None
        self.query_one(HeaderBar).update_health(
            health,
            tz_offset=self.tz_offset_hours,
            updated_seconds=0,
        )
        self.query_one(ProviderBar).update_health(health)
        self.update_resources(health)
        self._merge_incidents(incidents_payload, full=full)
        counts: dict[str, dict[str, int]] = {}
        for record in self.incident_records:
            source_id = str(record.get("source") or "")
            source_counts = counts.setdefault(source_id, {
                "confirmed": 0,
                "candidates": 0,
                "duplicates": 0,
            })
            if record.get("duplicateOf") is not None:
                source_counts["duplicates"] += 1
            elif record.get("publishable"):
                source_counts["confirmed"] += 1
            else:
                source_counts["candidates"] += 1
        sources = health.get("sources") or []
        ids = [str(source.get("id")) for source in sources]
        for source_id in list(self.panels):
            if source_id not in ids:
                self.panels.pop(source_id).remove()
        box = self.query_one("#sources", Horizontal)
        for source in sources:
            source_id = str(source.get("id"))
            panel = self.panels.get(source_id)
            if panel is None:
                panel = SourcePanel(source_id, self)
                self.panels[source_id] = panel
                box.mount(panel)
            done = int((source.get("queue") or {}).get("done", 0))
            panel.update_source(
                source,
                done,
                counts.get(source_id),
            )
        if self.selected_id not in ids and ids:
            self.selected_id = ids[0]
        self.append_events(events.get("events") or [])
        if isinstance(events.get("seq"), int):
            self.event_seq = max(self.event_seq, int(events["seq"]))
        self.rebuild_incident_table()
        gaz_label, _ = gazetteer_status(health)
        res_label, _ = resolver_status(health)
        source_error = False
        source_warn = False
        for source in sources:
            if not isinstance(source, dict):
                continue
            window_state = str(source.get("windowState") or "live")
            off_air = str(source.get("offAirState") or "live")
            if (
                source.get("enabled")
                and not source.get("capture_running")
                and window_state == "live"
                and off_air == "live"
            ):
                source_error = True
            if source.get("last_error"):
                source_error = True
            if (
                int(source.get("capture_exits_last_hour") or 0) > 0
                or int(source.get("capture_stalls_last_hour") or 0) > 0
            ):
                source_warn = True
        worker_music = health.get("workerMusic") or {}
        worker_errors = (
            int(worker_music.get("consecutiveErrors") or 0)
            if isinstance(worker_music, dict) else 0
        )
        evaluation_summary = health.get("evaluation") or {}
        evaluation_bad = bool(
            isinstance(evaluation_summary, dict)
            and evaluation_summary.get("available")
            and (
                evaluation_summary.get("stale")
                or str(evaluation_summary.get("verdict") or "").lower()
                in {"warn", "fail"}
            )
        )
        if (
            gaz_label in {"ERROR", "LEGACY-CONFIG"}
            or res_label == "ERROR"
            or source_error
        ):
            badge = "ERR"
        elif (
            gaz_label != "SPATIALITE"
            or res_label != "SPATIALITE"
            or source_warn
            or worker_errors > 0
            or evaluation_bad
        ):
            badge = "WARN"
        else:
            badge = "OK"
        self.rebuild_evaluation_table()
        self.report_status(badge)

    def _write_event(self, log: RichLog, event: dict) -> None:
        severity = str(event.get("severity") or "info")
        styles = {
            "success": "green",
            "warning": "yellow",
            "error": "bold red",
            "muted": "grey50",
        }
        style = styles.get(severity, "cyan")
        timestamp = format_timestamp(
            event.get("ts"),
            self.tz_offset_hours,
        )
        source = str(event.get("source") or "-")
        kind = str(event.get("kind") or "-")
        message = str(event.get("message") or "")
        if (
            self.event_filter == "important" and
            severity not in {"warning", "error"} and
            kind not in {"gap", "empty_streak", "error"}
        ):
            return
        line = Text()
        line.append(f"{timestamp} ", style="dim")
        line.append(f"{source:<6} ", style="bold magenta")
        line.append(f"{kind:<8} ", style=style)
        line.append(message[:180], style=style)
        log.write(line)

    def append_events(self, events: list[dict]) -> None:
        if not events:
            return
        self.event_records.extend(events)
        self.event_records = self.event_records[-500:]
        log = self.query_one("#events-log", RichLog)
        for event in events:
            self._write_event(log, event)

    def render_event_log(self) -> None:
        log = self.query_one("#events-log", RichLog)
        log.clear()
        for event in self.event_records:
            self._write_event(log, event)

    def _merge_incidents(self, payload: dict, full: bool = False) -> None:
        self.incident_summary = payload.get("summary") or {}
        if full:
            records = list(payload.get("incidents") or [])
        else:
            existing = {
                int(record.get("seq", 0)): record
                for record in self.incident_records
            }
            for record in payload.get("incidents") or []:
                existing[int(record.get("seq", 0))] = record
            records = list(existing.values())
        self.incident_records = sorted(
            records,
            key=lambda record: int(record.get("seq", 0)),
        )[-500:]
        if isinstance(payload.get("seq"), int):
            self.incident_seq = max(
                self.incident_seq,
                int(payload["seq"]),
            )

    def rebuild_incident_table(self) -> None:
        key = (
            self.projection_revision,
            self.incident_seq,
            self.source_filter,
            self.state_filter,
            self.incident_view,
            self.tz_offset_hours,
            (self.audit.get("report") or {}).get("generatedAt"),
        )
        if key == self._table_key:
            return
        self._table_key = key
        table = self.query_one("#incidents-table", DataTable)
        filtered = [
            record for record in self.incident_records
            if self.source_filter is None or
            record.get("source") == self.source_filter
        ]
        if self.state_filter != "all":
            filtered = [
                record for record in filtered
                if str(record.get("candidateState") or "") == (
                    self.state_filter
                )
            ]
        if self.incident_view != "raw":
            seqs = {int(record.get("seq", 0)) for record in filtered}
            filtered = [
                record for record in filtered
                if not (
                    record.get("eventRootSeq") and
                    int(record["eventRootSeq"]) in seqs and
                    int(record["eventRootSeq"]) != int(record.get("seq", 0))
                )
            ]
        self.visible_incidents = list(reversed(filtered[-200:]))
        summary = self.incident_summary
        report = self.audit.get("report") or {}
        audit_text, audit_bad = audit_strip(report)
        header = self.query_one("#incidents-header", Static)
        header_parts = [
            (" INCIDENTS ", "bold reverse"),
            ("  confirmed ", "dim"),
            (str(summary.get("confirmed", 0)), "bold green"),
            ("  watch ", "dim"),
            (str(summary.get("watch", 0)), "yellow"),
            (" high ", "dim"),
            (str(summary.get("watchHigh", 0)), "bold yellow"),
            ("  support ", "dim"),
            (str(summary.get("supporting", 0)), "cyan"),
            ("  cleared ", "dim"),
            (str(summary.get("cleared", 0)), "blue"),
            ("  rejected ", "dim"),
            (str(summary.get("rejected", 0)), "dim red"),
            ("  out ", "dim"),
            (str(summary.get("outOfScope", 0)), "dim"),
            ("  duplicate ", "dim"),
            (str(summary.get("duplicates", 0)), "dim"),
            ("  stale ", "dim"),
            (str(summary.get("stale", 0)), "bold red"),
            ("\nshowing ", "dim"),
            (
                f"{len(self.visible_incidents)}/{summary.get('raw', 0)}",
                "bold",
            ),
            ("  source ", "dim"),
            (self.source_filter or "all", "bold"),
            ("  state ", "dim"),
            (self.state_filter, "bold"),
            ("  view ", "dim"),
            (self.incident_view, "bold"),
            ("  |  audit ", "dim"),
            (
                audit_text,
                "bold red" if audit_bad else "dim",
            ),
        ]
        if not self.visible_incidents:
            if self.error:
                message = f"no incidents — {self.error[:100]}"
            else:
                message = "no incidents match filters — f source · c state · g view · r refresh"
            header_parts.append((f"\n {message}", "bold yellow"))
        header.update(Content.assemble(*header_parts))
        table.clear()
        for record in self.visible_incidents:
            gap = record.get("gapBeforeSeconds")
            gap_text = (
                f"+{float(gap):.0f}s"
                if isinstance(gap, (int, float)) and gap > 45
                else ""
            )
            state_key = str(
                record.get("candidateState") or "unknown"
            )
            state_labels = {
                "confirmed": "CONFIRMED",
                "watch": "WATCH",
                "supporting": "SUPPORT",
                "cleared": "CLEARED",
                "out_of_scope": "OUT",
                "rejected": "REJECT",
                "duplicate": "DUPLICATE",
                "stale": "STALE",
            }
            state_styles = {
                "confirmed": "bold green",
                "watch": "yellow",
                "supporting": "cyan",
                "cleared": "blue",
                "out_of_scope": "dim",
                "rejected": "dim red",
                "duplicate": "dim",
                "stale": "dim",
            }
            state = state_labels.get(state_key, state_key.upper())
            if (
                state_key == "watch" and
                record.get("watchPriority") == "high"
            ):
                state = "WATCH!"
                state_style = "bold red"
            else:
                state_style = state_styles.get(state_key, "")
            label = str(record.get("matchedLabel") or "-")
            also = len(record.get("alsoLabels") or [])
            if also:
                label = f"{label} +{also}"
            if state_key == "rejected":
                info_text = str(
                    record.get("overrideReason") or
                    record.get("candidateReason") or ""
                )[:48]
                info_style = "red"
            else:
                bits = [engine_label(record)]
                if also:
                    bits.append(f"+{also}")
                if gap_text:
                    bits.append(gap_text)
                info_text = " ".join(bits)
                info_style = "dim"
            table.add_row(
                format_timestamp(
                    record.get("segmentStart") or record.get("ts"),
                    self.tz_offset_hours,
                ),
                str(record.get("source") or "-"),
                str(record.get("type") or "-"),
                Text(state, style=state_style),
                label,
                str(record.get("confidence") or "-"),
                Text(info_text, style=info_style),
                key=str(record.get("seq")),
            )

    def rebuild_evaluation_table(self) -> None:
        report = self.evaluation.get("report") or {}
        history = self.evaluation_history
        summary = (
            self.evaluation.get("summary")
            if isinstance(self.evaluation.get("summary"), dict)
            else self.health.get("evaluation")
        )
        summary = summary if isinstance(summary, dict) else {}
        header = self.query_one("#evaluation-header", Static)
        header_text, header_style = evaluation_header_text(
            self.evaluation,
            self.health,
        )
        header.update(Content.assemble(
            (" EVALUATION ", "bold reverse"),
            ("  ", ""),
            (header_text, header_style),
        ))
        key = (
            report.get("generatedAt"),
            len(history),
            self.evaluation_view,
            summary.get("verdict"),
            summary.get("stale"),
        )
        if key == self._eval_table_key:
            return
        self._eval_table_key = key
        cards = self.query_one("#evaluation-cards", Static)
        if report:
            cards.update(evaluation_cards_text(report, history))
        else:
            cards.update("No evaluation report yet — nightly run at 02:30")
        table = self.query_one("#evaluation-table", DataTable)
        table.clear(columns=True)
        if self.evaluation_view == "history":
            table.add_column("Generated", width=22)
            table.add_column("Verdict", width=8)
            table.add_column("Checks", width=8)
            table.add_column("Pass", width=5)
            table.add_column("Warn", width=5)
            table.add_column("Fail", width=5)
            table.add_column("Skip", width=5)
            table.add_column("Duration", width=9)
            entries = list(reversed(history))[-100:]
            self.visible_evaluation_history = entries
            self.visible_evaluation_checks = []
            for index, entry in enumerate(entries):
                counts = entry.get("summary") or {}
                verdict = str(entry.get("verdict") or "unknown").lower()
                table.add_row(
                    format_timestamp(
                        entry.get("generatedAt"),
                        self.tz_offset_hours,
                    ),
                    Text(verdict.upper(), style=evaluation_verdict_style(verdict)),
                    str(counts.get("checks", "-")),
                    str(counts.get("passed", "-")),
                    str(counts.get("warned", "-")),
                    str(counts.get("failed", "-")),
                    str(counts.get("skipped", "-")),
                    f"{entry.get('durationSeconds', '-')}s",
                    key=str(index),
                )
            return
        table.add_column("Area", width=11)
        table.add_column("Check", width=27)
        table.add_column("Current", width=10)
        table.add_column("Baseline", width=10)
        table.add_column("Delta", width=10)
        table.add_column("Threshold", width=24)
        table.add_column("Status", width=8)
        checks = [
            check for check in report.get("checks") or []
            if isinstance(check, dict)
        ]
        self.visible_evaluation_checks = checks
        self.visible_evaluation_history = []
        for index, check in enumerate(checks):
            status = str(check.get("status") or "").lower()
            styles = {
                "pass": "bold green",
                "warn": "bold yellow",
                "fail": "bold red",
                "skip": "dim",
            }
            unit = str(check.get("unit") or "")
            value = check.get("value")
            baseline = check.get("baseline")
            delta = check.get("delta")
            delta_text = (
                _format_metric_value(delta, unit)
                if isinstance(delta, (int, float)) and not isinstance(delta, bool)
                else "-"
            )
            if isinstance(delta, (int, float)) and not isinstance(delta, bool):
                if delta > 0:
                    delta_text = "+" + delta_text
            table.add_row(
                str(check.get("area") or "-"),
                str(check.get("label") or check.get("id") or "-"),
                _format_metric_value(value, unit),
                _format_metric_value(baseline, unit),
                delta_text,
                str(check.get("threshold") or "-")[:24],
                Text(status.upper(), style=styles.get(status, "")),
                key=str(index),
            )

    def on_data_table_row_selected(
        self,
        event: DataTable.RowSelected,
    ) -> None:
        if event.data_table.id == "evaluation-table":
            index = event.cursor_row
            if self.evaluation_view == "history":
                if 0 <= index < len(self.visible_evaluation_history):
                    entry = self.visible_evaluation_history[index]
                    self.push_screen(EvaluationScreen(
                        f"RUN {str(entry.get('generatedAt') or '-')[:19]}",
                        evaluation_history_body(entry),
                    ))
                return
            if 0 <= index < len(self.visible_evaluation_checks):
                check = self.visible_evaluation_checks[index]
                self.push_screen(EvaluationScreen(
                    f"CHECK {check.get('id') or '-'}",
                    evaluation_check_body(
                        check,
                        self.evaluation.get("report") or {},
                        self.evaluation_history,
                    ),
                ))
            return
        if event.data_table.id != "incidents-table":
            return
        index = event.cursor_row
        if 0 <= index < len(self.visible_incidents):
            self.push_screen(IncidentScreen(
                self.visible_incidents[index],
                self.tz_offset_hours,
            ))

    def selected_panel(self) -> SourcePanel | None:
        if self.selected_id is None:
            return None
        return self.panels.get(self.selected_id)

    def focus_default(self) -> None:
        try:
            self.query_one(TabbedContent).active = "incidents"
        except Exception:
            pass
        try:
            self.query_one("#incidents-table", DataTable).focus()
        except Exception:
            super().focus_default()

    def action_next_source(self) -> None:
        ids = list(self.panels)
        if not ids:
            return
        index = ids.index(self.selected_id) if self.selected_id in ids else -1
        self.selected_id = ids[(index + 1) % len(ids)]
        self.panels[self.selected_id].focus()

    def action_prev_source(self) -> None:
        ids = list(self.panels)
        if not ids:
            return
        index = ids.index(self.selected_id) if self.selected_id in ids else 0
        self.selected_id = ids[(index - 1) % len(ids)]
        self.panels[self.selected_id].focus()

    def refresh_active(self) -> None:
        self.refresh_data()

    def action_refresh(self) -> None:
        self.refresh_data()

    def action_focus_events(self) -> None:
        self.query_one(TabbedContent).active = "events"
        self.call_after_refresh(self.render_event_log)
        self.query_one("#events-log", RichLog).focus()

    def action_focus_incidents(self) -> None:
        self.query_one(TabbedContent).active = "incidents"
        self.query_one("#incidents-table", DataTable).focus()

    def action_focus_evaluation(self) -> None:
        self.query_one(TabbedContent).active = "evaluation"
        self.rebuild_evaluation_table()
        self.query_one("#evaluation-table", DataTable).focus()

    def action_toggle_eval_history(self) -> None:
        self.evaluation_view = (
            "history" if self.evaluation_view == "checks" else "checks"
        )
        self._eval_table_key = None
        self.query_one(TabbedContent).active = "evaluation"
        self.rebuild_evaluation_table()
        self.query_one("#evaluation-table", DataTable).focus()
        self.notify(
            f"Evaluation view: {self.evaluation_view}",
            severity="information",
        )

    def action_cycle_source_filter(self) -> None:
        ids = [str(source.get("id")) for source in self.health.get("sources") or []]
        choices = [None, *ids]
        try:
            index = choices.index(self.source_filter)
        except ValueError:
            index = 0
        self.source_filter = choices[(index + 1) % len(choices)]
        self.rebuild_incident_table()
        self.notify(
            f"Incident filter: {self.source_filter or 'all'}",
            severity="information",
        )

    def action_cycle_event_filter(self) -> None:
        self.event_filter = (
            "important" if self.event_filter == "all" else "all"
        )
        self.render_event_log()
        self.notify(
            f"Event filter: {self.event_filter}",
            severity="information",
        )

    def action_toggle_incident_view(self) -> None:
        self.incident_view = (
            "raw" if self.incident_view == "grouped" else "grouped"
        )
        self.incident_seq = 0
        self.incident_records = []
        self.visible_incidents = []
        self._table_key = None
        self.refresh_data()
        self.notify(
            f"Incident view: {self.incident_view}",
            severity="information",
        )

    def action_cycle_state_filter(self) -> None:
        choices = [
            "all",
            "confirmed",
            "watch",
            "supporting",
            "cleared",
            "rejected",
            "out_of_scope",
            "duplicate",
            "stale",
        ]
        try:
            index = choices.index(self.state_filter)
        except ValueError:
            index = 0
        self.state_filter = choices[(index + 1) % len(choices)]
        self._table_key = None
        self.rebuild_incident_table()
        self.notify(
            f"Incident state: {self.state_filter}",
            severity="information",
        )

    def action_timezone_up(self) -> None:
        self.tz_offset_hours += 1
        self.apply_timezone()

    def action_timezone_down(self) -> None:
        self.tz_offset_hours -= 1
        self.apply_timezone()

    def apply_timezone(self) -> None:
        updated = (
            time.monotonic() - self._last_success_at
            if self._last_success_at is not None else None
        )
        self.query_one(HeaderBar).update_health(
            self.health,
            tz_offset=self.tz_offset_hours,
            updated_seconds=updated,
        )
        self.render_event_log()
        self.rebuild_incident_table()
        self._eval_table_key = None
        self.rebuild_evaluation_table()
        self.notify(
            f"Display timezone: {tz_label(self.tz_offset_hours)}",
            severity="information",
        )

    def action_provider_details(self) -> None:
        self.push_screen(ProviderScreen(
            self.health,
            self.tz_offset_hours,
        ))

    def action_pipeline_details(self) -> None:
        self.push_screen(PipelineScreen(
            self.health,
            self.tz_offset_hours,
        ))

    def action_settings(self) -> None:
        self.push_screen(
            SettingsScreen(self.health, self.tz_offset_hours),
            self._apply_settings,
        )

    def _apply_settings(self, payload: dict | None) -> None:
        if not isinstance(payload, dict):
            return
        gb = payload.get("audioRetentionGb")
        if not isinstance(gb, (int, float)):
            return
        self.run_control(
            f"set audio retention {float(gb):g} GB",
            lambda: self.client.update_settings(payload),
        )

    def action_hotspot_details(self) -> None:
        self.notify("Loading hotspot report", timeout=1)
        self.load_hotspots()

    @work(thread=True, exclusive=True, group="hotspots")
    def load_hotspots(self) -> None:
        try:
            report = self.client.hotspots(7)
        except RadioError as error:
            self.call_from_thread(
                self.notify,
                f"hotspots: {error}",
                severity="error",
            )
            return
        self.call_from_thread(self.push_screen, HotspotScreen(report))

    def action_help(self) -> None:
        self.push_screen(HelpScreen(
            "radiotop",
            "tab / left / right   select source\n"
            "space                enable or disable source\n"
            "p                    pause or resume publishing\n"
            "R                    restart selected source capture\n"
            "P                    provider status and today totals\n"
            "I                    pipeline, ingest, worker, gazetteer and resolver status\n"
            "S                    audio retention settings\n"
            "H                    hotspot report\n"
            "E                    focus nightly evaluation report\n"
            "h                    toggle evaluation checks / history\n"
            "i                    focus incidents\n"
            "e / l                focus event log\n"
            "f                    filter incidents by source\n"
            "g                    toggle grouped / raw incidents\n"
            "c                    cycle incident state filter\n"
            "w                    toggle all / warning events\n"
            "enter                open incident detail\n"
            "z / Z                increase / decrease display timezone\n"
            "r                    refresh now\n"
            "?                    this help\n"
            "q                    quit\n",
        ))

    def action_toggle_source(self) -> None:
        panel = self.selected_panel()
        if panel is None:
            return
        source = panel.source
        name = source.get("name") or panel.source_id
        enabled = bool(source.get("enabled"))
        action = "Disable" if enabled else "Enable"
        self.push_screen(
            ConfirmScreen(f"{action} source {name}?"),
            lambda confirmed: self._toggle_source(panel.source_id, enabled)
            if confirmed else None,
        )

    def _toggle_source(self, source_id: str, enabled: bool) -> None:
        self.run_control(
            f"{'disable' if enabled else 'enable'} {source_id}",
            lambda: self.client.set_source(source_id, not enabled),
        )

    def action_toggle_publish(self) -> None:
        paused = bool(self.health.get("publish_paused"))
        action = "Resume" if paused else "Pause"
        self.push_screen(
            ConfirmScreen(f"{action} publishing?"),
            lambda confirmed: self._toggle_publish(paused)
            if confirmed else None,
        )

    def _toggle_publish(self, paused: bool) -> None:
        self.run_control(
            "resume publishing" if paused else "pause publishing",
            self.client.resume_publish if paused else self.client.pause_publish,
        )

    def action_restart_source(self) -> None:
        panel = self.selected_panel()
        if panel is None:
            return
        name = panel.source.get("name") or panel.source_id
        self.push_screen(
            ConfirmScreen(f"Restart capture for {name}?"),
            lambda confirmed: self._restart_source(panel.source_id)
            if confirmed else None,
        )

    def _restart_source(self, source_id: str) -> None:
        self.run_control(
            f"restart {source_id}",
            lambda: self.client.restart_source(source_id),
        )

    @work(thread=True, exclusive=True, group="control")
    def run_control(self, label: str, action) -> None:
        try:
            action()
        except Exception as error:
            self.call_from_thread(
                self.notify,
                f"{label}: {error}",
                severity="error",
            )
            return
        self.call_from_thread(
            self.notify,
            f"{label}: done",
            severity="information",
        )
        self.call_from_thread(self.refresh_data)


class RadiotopApp(SinglePaneApp):
    TITLE = "radiotop"

    def __init__(
        self,
        client: RadioClient,
        refresh_seconds: float = 5.0,
        tz_offset_hours: float = 0.0,
        fan_url: str = "",
    ):
        super().__init__(
            RadiotopPane(
                client,
                refresh_seconds=refresh_seconds,
                tz_offset_hours=tz_offset_hours,
                fan_url=fan_url,
            ),
            title="radiotop",
        )
