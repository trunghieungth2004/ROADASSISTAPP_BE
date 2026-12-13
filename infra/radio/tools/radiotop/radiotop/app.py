from collections import deque
from datetime import datetime, timedelta, timezone

from rich.text import Text
from textual import work
from textual.content import Content
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import (
    Button,
    DataTable,
    Footer,
    RichLog,
    Static,
    TabbedContent,
    TabPane,
)

from .client import RadioClient, RadioError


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


def sparkline(values: list[float], width: int = 24) -> str:
    if not values:
        return "·" * min(width, 8)
    recent = values[-width:]
    peak = max(recent) or 1
    return "".join(
        BLOCKS[min(len(BLOCKS) - 1, int(value / peak * (len(BLOCKS) - 1)))]
        for value in recent
    )


def human_bytes(value: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


def segment_age_seconds(value) -> int | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return max(
        0,
        int((datetime.now(timezone.utc) - moment).total_seconds()),
    )


def segment_age(value) -> str:
    seconds = segment_age_seconds(value)
    if seconds is None:
        return "never"
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    return f"{seconds // 3600}h"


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
    ) -> None:
        if error:
            self.update(Content.assemble(
                (" RADIO ", "bold reverse"),
                ("  ", ""),
                (error, "bold red"),
                ("  tz:", "dim"),
                (tz_label(tz_offset), "bold"),
            ))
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
        parts: list[tuple[str, str]] = [
            (" RADIO ", "bold reverse"),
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
        publish = health.get("publishQueue") or {}
        if publish:
            publish_text = (
                f"{publish.get('pending', 0)}p/"
                f"{publish.get('failed', 0)}f"
            )
            parts.extend([
                ("  pub:", "dim"),
                (
                    publish_text,
                    "bold yellow" if int(publish.get("failed") or 0) else "bold",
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
        fallback = int((health.get("today") or {}).get("fallback") or 0)
        parts.extend([
            ("  up:", "dim"),
            (f"{uptime / 3600:.1f}h", "bold"),
        ])
        if fallback:
            parts.extend([
                ("  fb:", "dim"),
                (str(fallback), "bold yellow"),
            ])
        parts.extend([
            ("  tz:", "dim"),
            (tz_label(tz_offset), "bold"),
        ])
        self.update(Content.assemble(*parts))


class ResourceBar(Static):
    def update_health(self, health: dict, error: str | None = None) -> None:
        if error:
            self.update(Content.assemble((" RESOURCES ", "bold reverse"), ("  ", ""), (error, "bold red")))
            return
        host = health.get("host") or {}
        res = host.get("resources") or {}
        if not res:
            self.update(Content.assemble((" RESOURCES ", "bold reverse"), ("  waiting for host metrics", "dim")))
            return
        cpu = res.get("cpuPercent")
        load = res.get("load") or {}
        memory = res.get("memory") or {}
        data = res.get("dataDisk") or {}
        temp = res.get("temperatureC")
        fan = res.get("fan") or {}
        throttled = str(res.get("throttled") or "")
        queue = health.get("queue") or {}
        oldest = segment_age_seconds(queue.get("oldestPending"))
        cpu_style = "bold red" if isinstance(cpu, (int, float)) and cpu >= 90 else "bold"
        mem_pct = memory.get("usedPercent")
        mem_style = "bold red" if isinstance(mem_pct, (int, float)) and mem_pct >= 85 else "bold"
        disk_pct = data.get("usedPercent")
        disk_style = "bold red" if isinstance(disk_pct, (int, float)) and disk_pct >= 85 else "bold"
        temp_style = "bold red" if isinstance(temp, (int, float)) and temp >= 80 else "bold yellow" if isinstance(temp, (int, float)) and temp >= 70 else "bold"
        queue_style = "bold red" if oldest is not None and oldest >= 900 else "bold yellow" if oldest is not None and oldest >= 300 else "bold"
        parts: list[tuple[str, str]] = [
            (" RESOURCES ", "bold reverse"),
            ("  cpu:", "dim"),
            (f"{cpu:.1f}%" if isinstance(cpu, (int, float)) else "?", cpu_style),
            ("  load:", "dim"),
            (f"{load.get('one', 0):.2f}/{load.get('five', 0):.2f}/{load.get('fifteen', 0):.2f}", "bold"),
            ("  ram:", "dim"),
            (f"{mem_pct:.0f}%" if isinstance(mem_pct, (int, float)) else "?", mem_style),
            ("  disk:", "dim"),
            (f"{disk_pct:.0f}%" if isinstance(disk_pct, (int, float)) else "?", disk_style),
        ]
        if temp is not None:
            parts.extend([("  temp:", "dim"), (f"{temp:.1f}C", temp_style)])
        if fan.get("rpm") is not None:
            parts.extend([("  fan:", "dim"), (f"{fan['rpm']}rpm", "bold")])
        if throttled:
            parts.extend([
                ("  throttle:", "dim"),
                (throttled, "bold red" if throttled not in ("0x0", "0") else "bold green"),
            ])
        parts.extend([
            ("  queue:", "dim"),
            (segment_age(queue.get("oldestPending")), queue_style),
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
        today_text = (
            f"{incident_count} "
            f"{'incident' if incident_count == 1 else 'incidents'}"
            f"  ACC {today.get('accident', 0)}"
            f"  CON {today.get('congestion', 0)}"
            f"  FLOOD {today.get('flood', 0)}"
            f"  OBS {today.get('obstruction', 0)}"
        )
        self.update(Content.assemble(
            (" LLM ", "bold reverse"),
            ("  ", ""),
            (gemini_text, gemini_style),
            ("   ", ""),
            (cloudflare_text, cloudflare_style),
            ("   ", ""),
            ("engine ", "dim"),
            (
                str((health.get("extractor") or {}).get("engine") or "-"),
                "bold",
            ),
            ("\n TODAY ", "bold reverse"),
            (f" {today_text}", "bold" if today.get("incidents") else "dim"),
            ("   session ", "dim"),
            (f"{calls} LLM calls", ""),
        ))


class ProviderScreen(ModalScreen[None]):
    BINDINGS = [
        Binding("escape", "close", "Close"),
        Binding("q", "close", "Close"),
    ]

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
            "Esc / q close",
        ])
        return "\n".join(lines)

    def compose(self) -> ComposeResult:
        yield Static(self._body(), id="provider-dialog")

    def action_close(self) -> None:
        self.dismiss(None)


class HotspotScreen(ModalScreen[None]):
    BINDINGS = [
        Binding("escape", "close", "Close"),
        Binding("q", "close", "Close"),
    ]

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
                f"{'road':34} {'inc':>4} {'acc':>4} {'con':>4} "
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
                f"{str(item.get('road') or '?')[:34]:34} "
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

    def compose(self) -> ComposeResult:
        yield Static(self._body(), id="hotspot-dialog")

    def action_close(self) -> None:
        self.dismiss(None)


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
        parts: list[tuple[str, str]] = [
            (state, f"bold {color}"),
        ]
        if alert == "empty":
            parts.append((f" empty×{empty_streak}", "yellow"))
        if frequency:
            parts.append((f"  {frequency}", "dim"))
        parts.extend([
            ("\nlast ", "dim"),
            (segment_age(source.get("last_segment_at")), "bold"),
            ("   segments ", "dim"),
            (
                f"{queue.get('pending', 0)}/{queue.get('running', 0)}/"
                f"{queue.get('done', 0)}/{queue.get('failed', 0)}",
                "",
            ),
            ("\ngate ", "dim"),
            (
                f"{gate.get('calls', 0)} call / {gate.get('skips', 0)} skip",
                "",
            ),
        ])
        if gate.get("hot"):
            parts.append((f"  hot {len(gate['hot'])}", "bold yellow"))
        cadence = source.get("cadence") or {}
        gap = cadence.get("lastGapSeconds")
        gap_text = f"{float(gap):.0f}s" if isinstance(gap, (int, float)) else "-"
        streak = int(cadence.get("emptyStreak", 0) or 0)
        cadence_style = "bold yellow" if cadence.get("alert") else ""
        parts.extend([
            ("\ncadence gap ", "dim"),
            (gap_text, cadence_style),
            ("  empty ", "dim"),
            (str(streak), cadence_style),
            ("  gaps/h ", "dim"),
            (str(cadence.get("gapsLastHour", 0)), ""),
            ("\ndedupe ", "dim"),
            (
                f"{dedupe.get('duplicates', 0)} dup / "
                f"{dedupe.get('repeats', 0)} repeat / "
                f"{dedupe.get('updates', 0)} update",
                "",
            ),
            ("\nstorage ", "dim"),
            (
                f"{human_bytes(float(storage.get('bytes', 0)))} "
                f"({storage.get('count', 0)} files)",
                "",
            ),
            ("\nincidents ", "dim"),
            (
                f"{self.incident_counts.get('confirmed', 0)}C "
                f"{self.incident_counts.get('candidates', 0)}K "
                f"{self.incident_counts.get('duplicates', 0)}D",
                "bold green",
            ),
            ("\n", ""),
            (sparkline(list(self.history)), color),
        ])
        if error:
            parts.append((f"\n{str(error)[:80]}", "red"))
        elif source.get("last_segment_at") is None:
            parts.append(("\nno segments", "dim"))
        self.border_title = name
        self.border_subtitle = frequency
        return Content.assemble(*parts)


class ConfirmScreen(ModalScreen[bool]):
    BINDINGS = [
        Binding("y", "confirm", "Yes"),
        Binding("n", "cancel", "No"),
        Binding("escape", "cancel", "No"),
    ]

    DEFAULT_CSS = """
    ConfirmScreen {
        align: center middle;
    }
    #dialog {
        width: 60;
        height: auto;
        border: solid $warning;
        padding: 1 2;
        background: $surface;
    }
    #buttons {
        height: auto;
        align: center middle;
        margin-top: 1;
    }
    """

    def __init__(self, message: str):
        super().__init__()
        self.message = message

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Static(self.message)
            with Horizontal(id="buttons"):
                yield Button("Yes (y)", variant="warning", id="yes")
                yield Button("No (n)", variant="default", id="no")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "yes")

    def action_confirm(self) -> None:
        self.dismiss(True)

    def action_cancel(self) -> None:
        self.dismiss(False)


class HelpScreen(ModalScreen[None]):
    BINDINGS = [
        Binding("escape", "close", "Close"),
        Binding("q", "close", "Close"),
    ]

    DEFAULT_CSS = """
    HelpScreen {
        align: center middle;
    }
    #help {
        width: 72;
        height: auto;
        border: solid $accent;
        padding: 1 2;
        background: $surface;
    }
    """

    def compose(self) -> ComposeResult:
        yield Static(
            "radiotop\n\n"
            "tab / left / right   select source\n"
            "space                enable or disable source\n"
            "p                    pause or resume publishing\n"
            "R                    restart selected source capture\n"
            "P                    provider status and today totals\n"
            "H                    hotspot report\n"
            "i                    focus incidents\n"
            "e                    focus event log\n"
            "f                    filter incidents by source\n"
            "g                    toggle grouped / raw incidents\n"
            "c                    cycle all / confirmed / watch / support / clear / reject / out / dup / stale\n"
            "w                    toggle all / warning events\n"
            "enter                open incident detail\n"
            "z / Z                increase / decrease display timezone\n"
            "r                    refresh now\n"
            "?                    this help\n"
            "q                    quit\n",
            id="help",
        )

    def action_close(self) -> None:
        self.dismiss(None)


class IncidentScreen(ModalScreen[None]):
    BINDINGS = [
        Binding("escape", "close", "Close"),
        Binding("q", "close", "Close"),
    ]

    DEFAULT_CSS = """
    IncidentScreen {
        align: center middle;
    }
    #incident-dialog {
        width: 92%;
        height: 96%;
        border: solid $accent;
        padding: 1 2;
        background: $surface;
    }
    #detail-header {
        height: 2;
    }
    #detail-summary {
        height: auto;
    }
    #detail-evidence {
        height: auto;
        border: solid $secondary;
        padding: 0 1;
        margin: 1 0;
    }
    #detail-transcript {
        height: 1fr;
        border: solid $primary;
        padding: 0 1;
    }
    #detail-hint {
        height: 1;
        color: $text-muted;
    }
    """

    def __init__(self, record: dict, tz_offset: float = 0):
        super().__init__()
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
        return Content.assemble(
            ("aired    ", "dim"),
            (
                format_timestamp(
                    record.get("segmentStart") or record.get("ts"),
                    self.tz_offset,
                ),
                "bold",
            ),
            ("\nprocessed ", "dim"),
            (
                format_timestamp(
                    record.get("processedAt") or record.get("ts"),
                    self.tz_offset,
                ),
                "",
            ),
            ("  duration ", "dim"),
            (duration_text, ""),
            ("  gap before ", "dim"),
            (gap_text, ""),
            ("\nsource   ", "dim"),
            (str(record.get("source") or "-"), "bold"),
            ("  ", ""),
            (str(record.get("station") or ""), ""),
            ("  confidence ", "dim"),
            (str(record.get("confidence") or "-"), "bold"),
            ("  provider ", "dim"),
            (engine_label(record), "bold"),
            ("  fallback ", "dim"),
            (
                "yes" if is_fallback(record) else "no",
                "bold yellow" if is_fallback(record) else "",
            ),
            ("  raw ", "dim"),
            (str(record.get("providerConfidence") or "-"), ""),
            ("  fallback why ", "dim"),
            (str(record.get("fallbackReason") or "-"), ""),
            ("  severity ", "dim"),
            (str(record.get("severity") or "-"), ""),
            ("\nstate    ", "dim"),
            (
                str(record.get("candidateState") or "unknown").upper(),
                (
                    "bold green"
                    if record.get("candidateState") == "confirmed"
                    else "bold yellow"
                    if record.get("candidateState") == "watch"
                    else "dim"
                ),
            ),
            ("  reason ", "dim"),
            (str(record.get("candidateReason") or "-"), ""),
            ("  mentions ", "dim"),
            (str(record.get("watchMentionCount") or "-"), ""),
            ("  priority ", "dim"),
            (str(record.get("watchPriority") or "-"), ""),
            ("\nquality  ", "dim"),
            (str(record.get("locationQuality") or "-"), ""),
            ("  scope ", "dim"),
            (
                "excluded" if record.get("outOfScope") else "hcmc",
                "bold red" if record.get("outOfScope") else "",
            ),
            ("  cluster ", "dim"),
            (str(record.get("clusterId") or "-"), ""),
            ("  duplicate of ", "dim"),
            (str(record.get("duplicateOf") or "-"), ""),
            ("\nsegment  ", "dim"),
            (str(record.get("segment") or "-"), ""),
            ("\ngate     ", "dim"),
            (str(record.get("gate") or "-"), ""),
            ("  engine ", "dim"),
            (str(record.get("engine") or "-"), ""),
            ("  cleared ", "dim"),
            (str(record.get("cleared") or "-"), ""),
            ("\noverride ", "dim"),
            (override_action or "-", override_style),
            ("  note ", "dim"),
            (override_reason or "-", ""),
            ("\nalso     ", "dim"),
            (", ".join(record.get("alsoLabels") or []) or "-", ""),
            ("\nlat/lng  ", "dim"),
            (
                f"{record.get('lat')}, {record.get('lng')}",
                "",
            ),
        )

    def _evidence(self) -> Content:
        quote = str(self.record.get("quote") or "")
        return Content.assemble(
            ("Evidence\n", "bold"),
            (quote or "(no evidence quote)", "italic"),
        )

    def _transcript(self) -> str:
        return str(self.record.get("transcript") or "(empty transcript)")

    def compose(self) -> ComposeResult:
        with Vertical(id="incident-dialog"):
            yield Static(self._header(), id="detail-header")
            yield Static(self._summary(), id="detail-summary")
            yield Static(self._evidence(), id="detail-evidence")
            with VerticalScroll(id="detail-transcript"):
                yield Static(self._transcript())
            yield Static(
                "Esc / q close    arrows / page keys scroll transcript",
                id="detail-hint",
            )

    def action_close(self) -> None:
        self.dismiss(None)


class RadiotopApp(App[None]):
    CSS = """
    Screen {
        layout: vertical;
        background: $surface;
    }
    #header {
        height: auto;
        min-height: 1;
        padding: 0 1;
        background: $panel;
    }
    #providers {
        height: auto;
        min-height: 2;
        padding: 0 1;
        background: $panel;
    }
    #resources {
        height: 6;
        layout: horizontal;
        margin: 1 1 0 1;
        border: solid $accent;
        background: $panel;
    }
    #host-resources, #coral-resources {
        width: 1fr;
        height: 1fr;
        padding: 0 1;
    }
    #coral-resources {
        border-left: solid $accent;
    }
    #resources.local #coral-resources {
        display: none;
    }
    ProviderScreen {
        align: center middle;
    }
    #provider-dialog {
        width: 72;
        height: auto;
        padding: 1 2;
        border: solid $accent;
        background: $surface;
    }
    #hotspot-dialog {
        width: 96;
        height: auto;
        max-height: 34;
        padding: 1 2;
        border: solid $accent;
        background: $surface;
    }
    #sources {
        height: 2fr;
        layout: horizontal;
        overflow-x: auto;
        padding: 0 1;
    }
    SourcePanel {
        width: 1fr;
        min-width: 38;
        height: 1fr;
        margin: 0 1;
        padding: 0 1;
        border: solid $panel;
    }
    SourcePanel.capture {
        border: solid green;
    }
    SourcePanel.stopped {
        border: solid yellow;
    }
    SourcePanel.error {
        border: solid red;
    }
    SourcePanel.disabled {
        border: solid gray;
    }
    SourcePanel.offhours {
        border: solid gray;
    }
    SourcePanel.offair {
        border: solid gray;
    }
    SourcePanel.quiet {
        border: solid gray;
    }
    SourcePanel.degraded {
        border: solid yellow;
    }
    #bottom {
        height: 1fr;
        min-height: 9;
        border-top: solid $accent;
    }
    TabbedContent > ContentSwitcher {
        height: 1fr;
    }
    TabPane {
        height: 1fr;
    }
    #incidents, #events {
        height: 1fr;
    }
    #incidents-header {
        height: 2;
        padding: 0 1;
        color: $text;
    }
    #incidents-table {
        height: 1fr;
    }
    #events-log {
        height: 100%;
        padding: 0 1;
    }
    Footer {
        background: $panel;
    }
    """

    BINDINGS = [
        Binding("q", "quit", "Quit"),
        Binding("r", "refresh", "Refresh"),
        Binding("space", "toggle_source", "Toggle"),
        Binding("p", "toggle_publish", "Pause"),
        Binding("R", "restart_source", "Restart"),
        Binding("P", "provider_details", "Providers"),
        Binding("H", "hotspot_details", "Hotspots"),
        Binding("i", "focus_incidents", "Incidents"),
        Binding("e", "focus_events", "Events"),
        Binding("f", "cycle_source_filter", "Filter"),
        Binding("g", "toggle_incident_view", "Grouped"),
        Binding("c", "cycle_state_filter", "State"),
        Binding("w", "cycle_event_filter", "Warn"),
        Binding("l", "focus_events", "Events"),
        Binding("z", "timezone_up", "TZ+"),
        Binding("Z", "timezone_down", "TZ-"),
        Binding("left", "prev_source", "Prev", show=False),
        Binding("right", "next_source", "Next", show=False),
        Binding("tab", "next_source", "Next", show=False),
        Binding("shift+tab", "prev_source", "Prev", show=False),
        Binding("question_mark", "help", "Help"),
    ]

    def __init__(
        self,
        client: RadioClient,
        refresh_seconds: float = 2.0,
        tz_offset_hours: float = 0.0,
    ):
        super().__init__()
        self.client = client
        self.refresh_seconds = max(0.5, refresh_seconds)
        self.tz_offset_hours = tz_offset_hours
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

    def compose(self) -> ComposeResult:
        yield HeaderBar(id="header")
        yield ProviderBar(id="providers")
        yield Horizontal(id="sources")
        with Horizontal(id="resources"):
            yield Static(id="host-resources")
            yield Static(id="coral-resources")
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
        )
        self.query_one(ProviderBar).update_health({})
        self.update_resources({})
        table = self.query_one("#incidents-table", DataTable)
        table.cursor_type = "row"
        table.add_columns(
            "Aired",
            "Source",
            "Engine",
            "Type",
            "State",
            "Reason",
            "Location",
            "Conf",
            "Gap",
        )
        self.set_interval(self.refresh_seconds, self.refresh_data)
        self.refresh_data()

    def update_resources(self, health: dict) -> None:
        host = health.get("host") or {}
        res = host.get("resources") or {}
        queue = health.get("queue") or {}
        host_box = self.query_one("#host-resources", Static)
        coral_box = self.query_one("#coral-resources", Static)
        container = self.query_one("#resources", Horizontal)
        coral = health.get("coral")
        if coral is None:
            container.add_class("local")
            coral_box.display = False
        else:
            container.remove_class("local")
            coral_box.display = True

        cpu = res.get("cpuPercent")
        load = res.get("load") or {}
        memory = res.get("memory") or {}
        data = res.get("dataDisk") or {}
        temp = res.get("temperatureC")
        fan = res.get("fan") or {}
        throttled = str(res.get("throttled") or "")
        platform = str(res.get("platform") or "host").upper()
        text = Text()
        text.append(f" {platform} RESOURCES ", "bold reverse")
        text.append("\n")
        if not res:
            text.append(" waiting for host metrics", "dim")
        else:
            cpu_style = "bold red" if isinstance(cpu, (int, float)) and cpu >= 90 else "bold"
            mem_pct = memory.get("usedPercent")
            disk_pct = data.get("usedPercent")
            queue_oldest = segment_age(queue.get("oldestPending"))
            text.append(" cpu ", "dim")
            text.append(f"{cpu:.1f}%" if isinstance(cpu, (int, float)) else "?", cpu_style)
            text.append("  load ", "dim")
            text.append(
                f"{load.get('one', 0):.2f}/{load.get('five', 0):.2f}/{load.get('fifteen', 0):.2f}",
                "bold",
            )
            text.append("\n ram ", "dim")
            text.append(
                f"{human_bytes(memory.get('usedBytes', 0))}/{human_bytes(memory.get('totalBytes', 0))}"
                f" ({mem_pct:.0f}%)" if isinstance(mem_pct, (int, float)) else "?",
                "bold red" if isinstance(mem_pct, (int, float)) and mem_pct >= 85 else "bold",
            )
            text.append("  disk ", "dim")
            text.append(
                f"{disk_pct:.0f}%" if isinstance(disk_pct, (int, float)) else "?",
                "bold red" if isinstance(disk_pct, (int, float)) and disk_pct >= 85 else "bold",
            )
            text.append("\n")
            if temp is not None:
                temp_style = "bold red" if temp >= 80 else "bold yellow" if temp >= 70 else "bold"
                text.append(" temp ", "dim")
                text.append(f"{temp:.1f}C", temp_style)
                text.append("  ", "")
            if fan.get("rpm") is not None and fan.get("rpm", 0) > 0:
                text.append("fan ", "dim")
                text.append(f"{fan['rpm']}rpm", "bold")
                text.append("  ", "")
            if throttled:
                text.append("throttle ", "dim")
                text.append(
                    throttled,
                    "bold green" if throttled in ("0x0", "0") else "bold red",
                )
                text.append("  ", "")
            text.append("\n queue ", "dim")
            text.append(f"{queue.get('pending', 0)} pending", "bold")
            text.append("  oldest ", "dim")
            text.append(
                queue_oldest,
                "bold red" if (segment_age_seconds(queue.get("oldestPending")) or 0) >= 900 else "bold yellow" if (segment_age_seconds(queue.get("oldestPending")) or 0) >= 300 else "bold",
            )
            music = health.get("music") or {}
            if music:
                text.append("\n music ", "dim")
                text.append(str(music.get("mode") or "?"), "bold")
                text.append("  scored ", "dim")
                text.append(str(music.get("scored", 0)), "bold")
                text.append("  music ", "dim")
                text.append(str(music.get("musicOnly", 0)), "bold")
                text.append("  skip ", "dim")
                text.append(str(music.get("skipped", 0)), "bold")
        host_box.update(text)

        if coral is None:
            return
        status = str(coral.get("status") or "?")
        model = str(coral.get("model") or "?")
        latency = coral.get("latencyMs")
        p95 = coral.get("p95LatencyMs")
        runs = coral.get("runs")
        device = coral.get("device") or {}
        ctext = Text()
        ctext.append(" CORAL TPU ", "bold reverse")
        ctext.append("\n")
        ctext.append(" status ", "dim")
        ctext.append(
            status,
            "bold green" if status == "online" else "bold red",
        )
        if device.get("present"):
            ctext.append("  USB ", "dim")
            ctext.append(
                f"{device.get('speed', '?')}M bus {device.get('bus', '?')}",
                "bold",
            )
        ctext.append("\n model ", "dim")
        ctext.append(model, "bold")
        ctext.append("\n latency ", "dim")
        ctext.append(
            f"{latency:.1f}ms" if isinstance(latency, (int, float)) else "?",
            "bold",
        )
        ctext.append("  p95 ", "dim")
        ctext.append(
            f"{p95:.1f}ms" if isinstance(p95, (int, float)) else "?",
            "bold",
        )
        ctext.append("  runs ", "dim")
        ctext.append(str(runs if runs is not None else "?"), "bold")
        if coral.get("error"):
            ctext.append("\n error ", "dim")
            ctext.append(str(coral["error"])[:80], "bold red")
        coral_box.update(ctext)

    @work(thread=True, exclusive=True, group="poll")
    def refresh_data(self) -> None:
        try:
            health = self.client.health()
            revision = health.get("projection_built_at")
            full = not (revision and revision == self.projection_revision)
            if full:
                incidents = self.client.incidents(
                    0,
                    view=self.incident_view,
                )
            else:
                incidents = self.client.incidents(
                    self.incident_seq,
                    view=self.incident_view,
                )
            events = self.client.events(self.event_seq)
        except RadioError as error:
            self.call_from_thread(self.show_error, str(error))
            return
        try:
            audit = self.client.audit()
        except RadioError:
            audit = {}
        self.call_from_thread(
            self.apply_snapshot,
            health,
            events,
            incidents,
            audit,
            full,
        )

    def show_error(self, message: str) -> None:
        self.error = message
        self.query_one(HeaderBar).update_health(
            {},
            message,
            self.tz_offset_hours,
        )

    def apply_snapshot(
        self,
        health: dict,
        events: dict,
        incidents_payload: dict,
        audit: dict | None = None,
        full: bool = False,
    ) -> None:
        self.error = None
        self.health = health
        self.projection_revision = (
            health.get("projection_built_at") or self.projection_revision
        )
        self.audit = audit or {}
        self.query_one(HeaderBar).update_health(
            health,
            tz_offset=self.tz_offset_hours,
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
        header = self.query_one("#incidents-header", Static)
        header.update(Content.assemble(
            ("confirmed ", "bold green"),
            (str(summary.get("confirmed", 0)), "bold"),
            ("  watch ", "dim"),
            (str(summary.get("watch", 0)), "yellow"),
            (" high ", "dim"),
            (str(summary.get("watchHigh", 0)), "bold yellow"),
            ("  support ", "dim"),
            (str(summary.get("supporting", 0)), "cyan"),
            ("  clear ", "dim"),
            (str(summary.get("cleared", 0)), "blue"),
            ("  out ", "dim"),
            (str(summary.get("outOfScope", 0)), "dim"),
            ("  reject ", "dim"),
            (str(summary.get("rejected", 0)), "dim"),
            ("  dup ", "dim"),
            (str(summary.get("duplicates", 0)), "dim"),
            ("\nraw ", "dim"),
            (str(summary.get("raw", 0)), "dim"),
            ("  src ", "dim"),
            (self.source_filter or "all", "bold"),
            ("  view ", "dim"),
            (self.incident_view, "bold"),
            ("  state ", "dim"),
            (self.state_filter, "bold"),
            ("  stale ", "dim"),
            (str(summary.get("stale", 0)), "bold red"),
            ("  | audit ", "dim"),
            (
                f"missed {report.get('missed', '-')}  "
                f"unlabeled {report.get('unlabeledSkips', '-')}  "
                f"errors {report.get('errors', '-')}",
                "dim",
            ),
            ("  | showing last 200", "dim"),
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
            reason_text = ""
            if state_key == "rejected":
                reason_text = str(
                    record.get("overrideReason") or
                    record.get("candidateReason") or ""
                )[:48]
            table.add_row(
                format_timestamp(
                    record.get("segmentStart") or record.get("ts"),
                    self.tz_offset_hours,
                ),
                str(record.get("source") or "-"),
                engine_label(record),
                str(record.get("type") or "-"),
                Text(state, style=state_style),
                Text(reason_text, style="red" if reason_text else ""),
                (
                    f"{record.get('matchedLabel') or '-'}"
                    f" +{len(record.get('alsoLabels') or [])}"
                    if record.get("alsoLabels") else
                    str(record.get("matchedLabel") or "-")
                ),
                str(record.get("confidence") or "-"),
                gap_text,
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
        self.query_one(HeaderBar).update_health(
            self.health,
            tz_offset=self.tz_offset_hours,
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
        try:
            report = self.client.hotspots(7)
        except RadioError as error:
            self.notify(f"hotspots: {error}", severity="error")
            return
        self.push_screen(HotspotScreen(report))

    def action_help(self) -> None:
        self.push_screen(HelpScreen())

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
