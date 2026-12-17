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
    DataTable,
    Footer,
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
    APP_THEME,
    BASE_CSS,
    ConfirmScreen,
    DialogScreen,
    HelpScreen,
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


def engine_label(record: dict) -> str:
    engine = str(record.get("engine") or "")
    if engine == "cloudflare":
        return "CF*" if is_fallback(record) else "CF"
    if engine == "gemini":
        return "G"
    return engine or "-"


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
            if cadence.get("alert") == "gap":
                alerts.append(f"{label} gap {cadence.get('lastGapSeconds'):.0f}s")
            elif cadence.get("alert") == "empty":
                alerts.append(
                    f"{label} empty x{cadence.get('emptyStreak', 0)}"
                )
            elif int(cadence.get("gapsLastHour", 0)) > 0:
                alerts.append(f"{label} {cadence.get('gapsLastHour')} gaps/h")
        parts = [
            (" RADIOTOP ", "bold reverse"),
            ("  gate:", "dim"),
            (str(gate.get("mode", "?")), "bold"),
            ("  publish:", "dim"),
            (mode, style),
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
        lines = ["PROVIDER STATUS", ""]
        for name in ("gemini", "cloudflare"):
            stats = providers.get(name) or {}
            lines.extend([
                name.upper(),
                f"  calls       {stats.get('calls', 0)}",
                f"  success     {stats.get('success', 0)}",
                f"  failures    {stats.get('failures', 0)}",
                f"  last success {format_timestamp(stats.get('lastSuccessAt'), self.tz_offset)}",
                f"  last error  {stats.get('lastError') or '-'}",
                "",
            ])
        lines.extend([
            "RULES",
            "  status      ready (local fallback)",
            "",
            f"TODAY {today.get('localDate') or ''}",
            f"  incidents   {today.get('incidents', 0)}",
            f"  accident    {today.get('accident', 0)}",
            f"  congestion  {today.get('congestion', 0)}",
            f"  flood       {today.get('flood', 0)}",
            f"  obstruction {today.get('obstruction', 0)}",
            f"  engines     {today.get('engines') or {}}",
            f"  precision   {today.get('precision') or {}}",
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

    def __init__(self, source_id: str):
        super().__init__()
        self.source_id = source_id
        self.source: dict = {}
        self.incident_counts: dict[str, int] = {
            "confirmed": 0,
            "candidates": 0,
            "duplicates": 0,
        }
        self.history: deque[float] = deque(maxlen=36)

    def on_focus(self) -> None:
        self.app.selected_id = self.source_id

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
            ("\noverride   ", "dim"),
            (override_action or "-", override_style),
            ("  note ", "dim"),
            (override_reason or "-", ""),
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


class RadiotopApp(App[None]):
    CSS = BASE_CSS + """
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
    #incidents, #events {
        height: 1fr;
    }
    #incidents-header {
        height: auto;
        padding: 0 1;
        color: $text;
        background: $panel;
    }
    #incidents-table {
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
        Binding("q", "quit", "Quit"),
        Binding("r", "refresh", "Refresh"),
        Binding("space", "toggle_source", "Toggle", show=False),
        Binding("p", "toggle_publish", "Pause"),
        Binding("R", "restart_source", "Restart", show=False),
        Binding("P", "provider_details", "Providers", show=False),
        Binding("H", "hotspot_details", "Hotspots", show=False),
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
        self.register_theme(APP_THEME)
        self.theme = APP_THEME.name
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
        self.visible_incidents: list[dict] = []
        self.source_filter: str | None = None
        self._table_key = None
        self.error: str | None = None
        self._audit_polled_at = 0.0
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
        yield Footer()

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
                with ThreadPoolExecutor(max_workers=4) as pool:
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
            )
        finally:
            self._refresh_lock.release()

    def show_error(self, message: str) -> None:
        self.error = message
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
                panel = SourcePanel(source_id)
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
            self.panels[self.selected_id].focus()
        self.append_events(events.get("events") or [])
        if isinstance(events.get("seq"), int):
            self.event_seq = max(self.event_seq, int(events["seq"]))
        self.rebuild_incident_table()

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
        missed = report.get("missed", "-")
        unlabeled = report.get("unlabeledSkips", "-")
        errors = report.get("errors", "-")
        audit_bad = bool(
            isinstance(errors, (int, float)) and int(errors) > 0
        ) or bool(isinstance(missed, (int, float)) and int(missed) > 0)
        header = self.query_one("#incidents-header", Static)
        header.update(Content.assemble(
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
                f"missed {missed}  unlabeled {unlabeled}  errors {errors}",
                "bold red" if audit_bad else "dim",
            ),
        ))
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

    def on_data_table_row_selected(
        self,
        event: DataTable.RowSelected,
    ) -> None:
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

    def action_refresh(self) -> None:
        self.refresh_data()

    def action_focus_events(self) -> None:
        self.query_one(TabbedContent).active = "events"
        self.call_after_refresh(self.render_event_log)
        self.query_one("#events-log", RichLog).focus()

    def action_focus_incidents(self) -> None:
        self.query_one(TabbedContent).active = "incidents"
        self.query_one("#incidents-table", DataTable).focus()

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
        self.notify(
            f"Display timezone: {tz_label(self.tz_offset_hours)}",
            severity="information",
        )

    def action_provider_details(self) -> None:
        self.push_screen(ProviderScreen(
            self.health,
            self.tz_offset_hours,
        ))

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
            "H                    hotspot report\n"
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
