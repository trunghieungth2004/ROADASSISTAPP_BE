import argparse
import json
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from rich.text import Text
from textual import work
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

TOOLS = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)

for parent in Path(__file__).resolve().parents:
    if (parent / "tui_common").is_dir():
        if str(parent) not in sys.path:
            sys.path.insert(0, str(parent))
        break

import routing_common

from tui_common import (
    DialogScreen,
    HelpScreen,
    ServicePane,
    SinglePaneApp,
    append_continuation,
    append_label,
    fetch_fan_status,
    format_timestamp,
    human_bytes,
    pi_resources_text,
    relative_age,
    should_stack_resources,
)


def age_text(value) -> str:
    return relative_age(value, empty="-")


def coord_pair(value: dict) -> str:
    lat = value.get("lat")
    lng = value.get("lng")
    if isinstance(lat, (int, float)) and isinstance(lng, (int, float)):
        return f"{lat:.4f},{lng:.4f}"
    return "?"


def route_list_cells(route: dict) -> tuple[str, str, str, str, str, str, str, str]:
    primary = route.get("primary") if isinstance(route.get("primary"), dict) else {}
    origin = route.get("origin") if isinstance(route.get("origin"), dict) else {}
    destination = route.get("destination") if isinstance(route.get("destination"), dict) else {}
    distance = primary.get("distanceMeters")
    duration = primary.get("durationSeconds")
    hits = route.get("hits")
    cache = "yes" if route.get("cached") else "no"
    if isinstance(hits, int) and hits > 1:
        cache += f" x{hits}"
    flags = []
    hazards = primary.get("hazards")
    warnings = primary.get("warnings")
    stops = route.get("stops") if isinstance(route.get("stops"), list) else []
    if hazards:
        flags.append(f"H{hazards}")
    if warnings:
        flags.append(f"W{warnings}")
    if stops:
        flags.append(f"S{len(stops)}")
    return (
        age_text(route.get("lastSeenAt") or route.get("createdAt")),
        f"{coord_pair(origin)} -> {coord_pair(destination)}",
        f"{float(distance) / 1000:.2f}" if isinstance(distance, (int, float)) else "-",
        (
            f"{int(duration) // 60}m{int(duration) % 60:02d}"
            if isinstance(duration, (int, float)) else "-"
        ),
        str(primary.get("source") or "-"),
        " ".join(flags) or "-",
        cache,
        str(route.get("routeCount", "-")),
    )


def route_detail_text(route: dict, tz_offset: float = 0) -> Text:
    primary = route.get("primary") if isinstance(route.get("primary"), dict) else {}
    origin = route.get("origin") if isinstance(route.get("origin"), dict) else {}
    destination = route.get("destination") if isinstance(route.get("destination"), dict) else {}
    stops = route.get("stops") if isinstance(route.get("stops"), list) else []
    distance = primary.get("distanceMeters")
    duration = primary.get("durationSeconds")
    width = route.get("width")
    text = Text()
    text.append("calculated  ", "dim")
    text.append(
        format_timestamp(route.get("createdAt"), tz_offset)
        if tz_offset or route.get("createdAt") else "-",
        "bold",
    )
    text.append("\nlast seen   ", "dim")
    text.append(age_text(route.get("lastSeenAt")), "bold")
    text.append(" ago  hits ", "dim")
    text.append(str(route.get("hits", 1)), "bold")
    text.append("\norigin      ", "dim")
    text.append(coord_pair(origin), "bold")
    text.append("\ndestination ", "dim")
    text.append(coord_pair(destination), "bold")
    text.append("\nstops       ", "dim")
    text.append(str(len(stops)), "bold")
    for index, stop in enumerate(stops):
        if isinstance(stop, dict):
            text.append(f"\n  stop {index + 1}   ", "dim")
            text.append(coord_pair(stop), "")
    text.append("\n\ndistance    ", "dim")
    text.append(f"{float(distance) / 1000:.2f} km" if isinstance(distance, (int, float)) else "-", "bold")
    text.append("  duration ", "dim")
    text.append(
        f"{int(duration) // 60}m {int(duration) % 60:02d}s"
        if isinstance(duration, (int, float)) else "-",
        "bold",
    )
    text.append("\nsource      ", "dim")
    text.append(str(primary.get("source") or "-"), "bold")
    text.append("  cached ", "dim")
    text.append("yes" if route.get("cached") else "no", "bold yellow" if route.get("cached") else "bold green")
    text.append("  options ", "dim")
    text.append(str(route.get("routeCount", "-")), "bold")
    text.append("\nwidth       ", "dim")
    text.append(f"{float(width):.2f} m" if isinstance(width, (int, float)) else "-", "bold")
    text.append("  costing ", "dim")
    text.append(str(route.get("costing") or "-"), "bold")
    text.append("\nhazards     ", "dim")
    text.append(str(primary.get("hazards", 0)), "bold red" if primary.get("hazards") else "bold")
    text.append("  warnings ", "dim")
    text.append(str(primary.get("warnings", 0)), "bold yellow" if primary.get("warnings") else "bold")
    bounds = primary.get("bounds") if isinstance(primary.get("bounds"), dict) else None
    if bounds:
        text.append("\nbounds      ", "dim")
        text.append(
            f"{bounds.get('south')}, {bounds.get('west')} -> "
            f"{bounds.get('north')}, {bounds.get('east')}",
            "",
        )
    return text


def route_steps_text(route: dict) -> Text:
    primary = route.get("primary") if isinstance(route.get("primary"), dict) else {}
    steps = primary.get("steps") if isinstance(primary.get("steps"), list) else []
    text = Text()
    if not steps:
        text.append("no steps recorded", "dim")
        return text
    for step in steps:
        if not isinstance(step, dict):
            continue
        kind = str(step.get("kind") or "?")
        style = (
            "bold red" if "left" in kind or "right" in kind or kind == "uturn"
            else "bold cyan" if kind in ("start", "destination")
            else "bold"
        )
        text.append(f"{kind:<14}", style)
        street = step.get("street")
        if street:
            text.append(f" {street}", "")
        distance = step.get("distMeters")
        duration = step.get("durationSec")
        text.append(
            f"  {float(distance):.0f}m" if isinstance(distance, (int, float)) else "  -m",
            "dim",
        )
        text.append(
            f"  {int(duration)}s" if isinstance(duration, (int, float)) else "  -s",
            "dim",
        )
        text.append("\n")
    return text


def load_secret_file(path: str) -> str:
    if not path:
        return ""
    try:
        with open(path, encoding="utf-8") as handle:
            doc = json.load(handle)
        value = doc.get("secret") or doc.get("token") or ""
        return value if isinstance(value, str) else ""
    except (OSError, ValueError):
        return ""


def tiles_age(value) -> str:
    if not isinstance(value, (int, float)):
        return "-"
    moment = datetime.fromtimestamp(value, timezone.utc)
    return relative_age(moment.isoformat(), empty="-")


def overview_text(data: dict) -> Text:
    status = data.get("status") or {}
    body = status.get("body") if isinstance(status.get("body"), dict) else {}
    cloud = data.get("cloud") or {}
    smoke = data.get("smoke") or {}
    smoke_body = smoke.get("body") if isinstance(smoke.get("body"), dict) else {}
    trip = smoke_body.get("trip") if isinstance(smoke_body, dict) else {}
    summary = trip.get("summary") if isinstance(trip, dict) else {}
    remote = data.get("remote") if isinstance(data.get("remote"), dict) else {}
    remote_data = remote.get("data") if isinstance(remote.get("data"), dict) else {}
    remote_health = remote_data.get("health") if isinstance(remote_data.get("health"), dict) else {}
    latest = remote_health.get("latest") if isinstance(remote_health.get("latest"), dict) else {}
    tiles_stale = latest.get("tilesStale") is True
    ok = status.get("statusCode") == 200
    text = Text.assemble(
        (" ROUTING", "bold reverse"),
        ("  ", ""),
        (str(data.get("url") or "-"), "bold"),
        ("\n status   ", "dim"),
        (
            f"{status.get('statusCode')} in {status.get('latencyMs')}ms",
            "bold green" if ok else "bold red",
        ),
        ("  version ", "dim"),
        (str(body.get("version") or "-"), ""),
        ("  tiles ", "dim"),
        (
            tiles_age(body.get("tileset_last_modified")),
            "bold red" if tiles_stale else "",
        ),
    )
    if tiles_stale:
        text.append("  STALE", "bold red")
    latest_error = latest.get("error") if isinstance(latest, dict) else None
    if latest.get("ok") is False and latest_error:
        text.append(f"\n health   {str(latest_error)[:100]}", "bold yellow")
    parts: list[tuple[str, str]] = []
    if cloud.get("available"):
        parts.extend([
            ("\n revision ", "dim"),
            (str(cloud.get("revision") or "-"), ""),
            ("  url ", "dim"),
            (str(cloud.get("url") or "-"), ""),
            ("\n image    ", "dim"),
            (str(cloud.get("image") or "-")[:100], ""),
            ("\n instances", "dim"),
            (f" min {cloud.get('minInstances')} max {cloud.get('maxInstances')}", ""),
        ])
    elif cloud:
        parts.extend([
            ("\n cloud    ", "dim"),
            (str(cloud.get("error") or "unavailable"), "yellow"),
        ])
    if smoke:
        smoke_status = smoke.get("statusCode")
        trip_status = trip.get("status")
        smoke_ok = smoke_status == 200 and trip_status == 0
        parts.extend([
            ("\n\n smoke    ", "dim"),
            (
                f"{smoke_status} in {smoke.get('latencyMs')}ms",
                "bold green" if smoke_ok else "bold red",
            ),
            ("  trip ", "dim"),
            (str(trip_status), ""),
            ("  distance ", "dim"),
            (str(summary.get("length") if isinstance(summary, dict) else "-"), ""),
            ("  duration ", "dim"),
            (str(summary.get("time") if isinstance(summary, dict) else "-"), ""),
        ])
        if smoke.get("at"):
            parts.extend([
                ("  age ", "dim"),
                (age_text(datetime.fromtimestamp(smoke["at"], timezone.utc).isoformat()), ""),
            ])
    error = data.get("error") or status.get("error") or smoke.get("error")
    if error:
        parts.extend([("\n\n error    ", "dim"), (str(error), "bold red")])
    if parts:
        text.append_text(Text.assemble(*parts))
    return text


def resources_text(
    data: dict,
    fan_status: dict | None = None,
    fan_error: str | None = None,
) -> Text:
    body = data.get("body") if isinstance(data.get("body"), dict) else {}
    host = body.get("host") if isinstance(body.get("host"), dict) else {}
    res = host.get("resources") if isinstance(host.get("resources"), dict) else {}
    error = data.get("error")
    if error and not res:
        return Text.assemble(
            (" PI RESOURCES ", "bold reverse"),
            ("  ", ""),
            (str(error), "bold red"),
        )
    return pi_resources_text(res, fan_status, fan_error)


def routing_resources_text(data: dict) -> Text:
    payload = data.get("data") if isinstance(data.get("data"), dict) else {}
    error = data.get("error")
    text = Text()
    text.append(" ROUTING SERVICE ", "bold reverse")
    if error and not payload:
        append_label(text, "error")
        text.append(str(error), "bold red")
        return text
    if not payload:
        text.append("\n waiting for Pi routing telemetry", "dim")
        return text
    containers = payload.get("containers") or {}
    for key, label in (("valhalla", "valhalla"), ("caddy", "caddy")):
        entry = containers.get(key) or {}
        if not entry:
            continue
        status = str(entry.get("status") or "?")
        health = entry.get("health")
        status_style = (
            "bold green"
            if status == "running" and health in (None, "healthy")
            else "bold yellow"
            if status == "running"
            else "bold red"
        )
        append_label(text, label)
        text.append(status, status_style)
        if health:
            text.append(
                f"/{health}",
                "bold green" if health == "healthy" else "bold yellow",
            )
        usage = entry.get("memoryUsage")
        limit = entry.get("memoryLimitBytes")
        if usage:
            text.append("  mem ", "dim")
            text.append(str(usage), "bold")
            if isinstance(limit, (int, float)) and "/" not in str(usage):
                text.append("  limit ", "dim")
                text.append(human_bytes(limit), "bold")
        elif isinstance(limit, (int, float)):
            text.append("  mem limit ", "dim")
            text.append(human_bytes(limit), "bold")
        cpu = entry.get("cpuPercent")
        if cpu:
            text.append("  cpu ", "dim")
            text.append(str(cpu), "bold")
        restarts = entry.get("restartCount")
        if isinstance(restarts, int):
            text.append("  restart ", "dim")
            text.append(
                str(restarts),
                "bold red" if restarts else "bold",
            )
    tiles = payload.get("tiles") or {}
    if tiles:
        append_label(text, "tiles")
        text.append(str(tiles.get("version") or "?"), "bold")
        synced = tiles.get("syncedAt")
        if synced:
            text.append("  synced ", "dim")
            text.append(relative_age(synced, empty="-"), "bold")
        text.append("  manifest ", "dim")
        text.append(
            "ok" if tiles.get("manifestPresent") else "missing",
            "bold green" if tiles.get("manifestPresent") else "bold red",
        )
        versions = tiles.get("versions") or []
        total = sum(
            int(item.get("bytes") or 0)
            for item in versions if isinstance(item, dict)
        )
        current = tiles.get("current")
        if current or versions:
            append_continuation(text)
            if current:
                text.append("current ", "dim")
                text.append(str(current), "")
            if versions:
                if current:
                    text.append("  ", "dim")
                text.append("versions ", "dim")
                text.append(
                    f"{len(versions)} ({human_bytes(total)})",
                    "bold",
                )
    health = payload.get("health") or {}
    if health:
        probes = health.get("probes24h", 0)
        ok = health.get("ok24h", 0)
        availability = (ok / probes * 100) if probes else 0
        latest = health.get("latest") or {}
        append_label(text, "health")
        text.append("24h ", "dim")
        text.append(
            f"{ok}/{probes}",
            "bold green" if probes and ok == probes else "bold yellow",
        )
        text.append(f" {availability:.0f}%", "bold")
        if isinstance(health.get("p95SmokeLatencyMs"), (int, float)):
            text.append("  smoke p95 ", "dim")
            text.append(f"{health['p95SmokeLatencyMs']:.0f}ms", "bold")
        last_ts = latest.get("ts") if isinstance(latest, dict) else None
        if last_ts:
            text.append("  last ", "dim")
            text.append(relative_age(last_ts, empty="-"), "bold")
        if (
            isinstance(health.get("maxGapSeconds"), (int, float))
            and health["maxGapSeconds"] > 600
        ):
            text.append("  gap ", "dim")
            text.append(f"{int(health['maxGapSeconds'])}s", "bold yellow")
        if isinstance(latest, dict) and latest:
            if latest.get("tilesStale") is True:
                text.append("  tiles ", "dim")
                text.append("STALE", "bold red")
            if latest.get("ok") is False:
                text.append("  latest ", "dim")
                text.append("FAILED", "bold red")
            latest_error = latest.get("error")
            if latest_error:
                append_continuation(text)
                text.append("last error ", "dim")
                text.append(str(latest_error)[:100], "bold red")
    if error:
        append_label(text, "error")
        text.append(str(error), "bold red")
    return text


class TopHeader(Static):
    def update_state(
        self,
        status: dict,
        *,
        error: str | None = None,
        updated_seconds: float | None = None,
    ) -> None:
        code = status.get("statusCode") if isinstance(status, dict) else None
        if code == 200:
            label = "ONLINE"
            style = "bold green"
        elif status:
            label = "OFFLINE"
            style = "bold red"
        else:
            label = "STARTING"
            style = "dim"
        parts: list[tuple[str, str]] = [
            (" ROUTETOP ", "bold reverse"),
            ("  ", ""),
            (label, style),
            ("  engine ", "dim"),
            (str(code if code is not None else "-"), "bold"),
        ]
        if updated_seconds is not None:
            freshness = "bold red" if error else (
                "bold yellow" if updated_seconds > 60 else "dim"
            )
            parts.extend([
                ("  updated ", "dim"),
                (relative_age(
                    datetime.fromtimestamp(
                        time.time() - updated_seconds,
                        timezone.utc,
                    ).isoformat(),
                    empty="-",
                ), freshness),
            ])
        if error:
            parts.extend([
                ("  error ", "dim"),
                (str(error)[:90], "bold red"),
            ])
        self.update(Text.assemble(*parts))


class RouteScreen(DialogScreen):
    def __init__(self, route: dict, tz_offset: float = 0):
        super().__init__(hint="Esc / q close    arrows / page keys scroll route detail")
        self.route = route
        self.tz_offset = tz_offset

    def render_header(self):
        primary = self.route.get("primary") if isinstance(self.route.get("primary"), dict) else {}
        source = str(primary.get("source") or "route")
        cached = bool(self.route.get("cached"))
        return Text.assemble(
            (" ROUTE ", "bold reverse"),
            ("  ", ""),
            (source, "bold"),
            ("  ", ""),
            ("cached" if cached else "live", "bold yellow" if cached else "bold green"),
            ("  ", ""),
            (f"{self.route.get('routeCount', '-')} options", "dim"),
        )

    def compose_body(self) -> ComposeResult:
        yield Static(
            route_detail_text(self.route, self.tz_offset),
            id="route-summary",
            classes="dialog-content",
        )
        yield Static(
            route_steps_text(self.route),
            id="route-steps",
            classes="dialog-content",
        )


class RoutetopPane(ServicePane):
    tab_id = "routing"
    tab_title = "Routing"
    hints = "r refresh  s smoke  l logs  v svc  f filter  1/2 routes/logs  ? help"
    DEFAULT_CSS = """
    #routes {
        height: 1fr;
    }
    #routes-header {
        height: 2;
        padding: 0 1;
        color: $text;
    }
    #routes-table {
        height: 1fr;
    }
    #logs-header {
        height: 2;
        padding: 0 1;
        color: $text;
    }
    #logs-log {
        height: 1fr;
        padding: 0 1;
    }
    """
    BINDINGS = [
        Binding("r", "refresh", "Refresh"),
        Binding("s", "smoke", "Smoke"),
        Binding("l", "logs", "Logs"),
        Binding("v", "cycle_log_service", "Log svc"),
        Binding("f", "cycle_log_filter", "Log filter"),
        Binding("1", "show_routes", "Routes", show=False),
        Binding("2", "show_logs", "Logs", show=False),
        Binding("question_mark", "help", "Help"),
    ]

    def __init__(
        self,
        url: str = "",
        refresh_seconds: int = 30,
        cloud: bool = False,
        host_url: str = "",
        ssh_host: str = "",
        ssh_key: str = "",
        api_url: str = "",
        api_secret: str = "",
        tz_offset: float = 0,
        fan_url: str = "",
    ):
        super().__init__()
        self.url = url
        self.refresh_seconds = refresh_seconds
        self.cloud = cloud
        self.host_url = host_url
        self.ssh_host = ssh_host
        self.ssh_key = ssh_key
        self.api_url = api_url
        self.api_secret = api_secret
        self.tz_offset = tz_offset
        self.fan_url = fan_url
        self.fan_status: dict | None = None
        self.fan_error: str | None = None
        self.status: dict = {}
        self.status_error: str | None = None
        self.cloud_info: dict = {}
        self.host_info: dict = {}
        self.host_error: str | None = None
        self.routes_info: dict = {}
        self.routes_error: str | None = None
        self.remote_info: dict = {}
        self.remote_error: str | None = None
        self.visible_routes: list[dict] = []
        self.smoke: dict = {}
        self.smoke_loading = False
        self.logs_service = "valhalla"
        self.log_filter = "all"
        self.logs_header = "LOGS"
        self._last_updated_at: float | None = None
        self._refresh_lock = threading.Lock()
        self._logs_lock = threading.Lock()

    def compose(self) -> ComposeResult:
        yield TopHeader(id="header")
        yield Static(id="overview")
        with Horizontal(id="resources", classes="resource-grid"):
            yield Static(id="host-resources", classes="resource-card")
            yield Static(id="route-resources", classes="resource-card")
        with TabbedContent(initial="routes", id="bottom"):
            with TabPane("Routes", id="routes"):
                yield Static(id="routes-header")
                yield DataTable(id="routes-table")
            with TabPane("Logs", id="logs"):
                yield Static(id="logs-header")
                yield RichLog(id="logs-log", highlight=False, markup=False)

    def update_resource_layout(self) -> None:
        container = self.query_one("#resources", Horizontal)
        if should_stack_resources(self.size.width, 2):
            container.add_class("stacked")
        else:
            container.remove_class("stacked")

    def on_resize(self, event) -> None:
        self.update_resource_layout()

    def on_mount(self) -> None:
        table = self.query_one("#routes-table", DataTable)
        table.add_columns("AGE", "ROUTE", "KM", "DUR", "SRC", "FLAGS", "CACHE", "OPTS")
        table.cursor_type = "row"
        table.zebra_stripes = True
        self.update_resource_layout()
        self.query_one("#logs-header", Static).update(self._logs_title())
        self.query_one(TopHeader).update_state({}, updated_seconds=0)
        self.refresh_data()
        self.set_interval(self.refresh_seconds, self.refresh_data)
        self.set_interval(15, self.auto_refresh_logs)

    def _updated_seconds(self) -> float | None:
        if self._last_updated_at is None:
            return None
        return max(0.0, time.monotonic() - self._last_updated_at)

    def _logs_title(self) -> Text:
        return Text.assemble(
            (" LOGS ", "bold reverse"),
            ("  ", ""),
            (self.logs_service, "bold"),
            ("  filter ", "dim"),
            (self.log_filter, "bold"),
            ("  l reload  v service  f filter", "dim"),
        )

    def apply_snapshot(self, results: dict) -> None:
        status_result = results.get("status")
        if isinstance(status_result, dict):
            if status_result.get("statusCode") == 200 or not self.status:
                self.status = status_result
            self.status_error = None if status_result.get("statusCode") == 200 else status_result.get("error")
        host_result = results.get("host")
        if isinstance(host_result, dict):
            if host_result.get("body") or not self.host_info:
                self.host_info = host_result
            self.host_error = host_result.get("error")
        routes_result = results.get("routes")
        if isinstance(routes_result, dict):
            if routes_result.get("error") and self.routes_info.get("routes"):
                self.routes_error = str(routes_result.get("error"))
            else:
                self.routes_info = routes_result
                self.routes_error = routes_result.get("error")
        remote_result = results.get("remote")
        if isinstance(remote_result, dict):
            if remote_result.get("data") or not self.remote_info:
                self.remote_info = remote_result
            self.remote_error = remote_result.get("error")
        fan_result = results.get("fan")
        if isinstance(fan_result, tuple) and len(fan_result) == 2:
            self.fan_status, self.fan_error = fan_result
        cloud_result = results.get("cloud")
        if isinstance(cloud_result, dict):
            self.cloud_info = cloud_result
        self._last_updated_at = time.monotonic()
        self.update_view()
        code = self.status.get("statusCode")
        remote_data = (
            self.remote_info.get("data")
            if isinstance(self.remote_info, dict)
            and isinstance(self.remote_info.get("data"), dict)
            else {}
        )
        remote_health = (
            remote_data.get("health")
            if isinstance(remote_data.get("health"), dict)
            else {}
        )
        latest = (
            remote_health.get("latest")
            if isinstance(remote_health.get("latest"), dict)
            else {}
        )
        probe_warn = (
            latest.get("tilesStale") is True
            or latest.get("ok") is False
            or bool(remote_health.get("error"))
        )
        if self.status_error or (code is not None and code != 200):
            badge = "ERR" if code != 200 else "WARN"
        elif self.routes_error:
            badge = "WARN"
        elif code == 200 and probe_warn:
            badge = "WARN"
        elif code == 200:
            badge = "OK"
        else:
            badge = "?"
        self.report_status(badge)

    def update_view(self) -> None:
        error = self.status_error or self.routes_error
        self.query_one(TopHeader).update_state(
            self.status,
            error=error,
            updated_seconds=self._updated_seconds(),
        )
        overview = overview_text({
            "url": self.url or routing_common.valhalla_url(),
            "status": self.status,
            "cloud": self.cloud_info,
            "smoke": self.smoke,
            "remote": self.remote_info,
            "error": self.status_error,
        })
        if self.smoke_loading:
            overview.append("\n smoke    running...", style="dim")
        self.query_one("#overview", Static).update(overview)
        self.query_one("#host-resources", Static).update(
            resources_text(self.host_info, self.fan_status, self.fan_error)
        )
        self.query_one("#route-resources", Static).update(
            routing_resources_text(self.remote_info)
        )
        self.rebuild_routes()

    def rebuild_routes(self) -> None:
        routes = (
            self.routes_info.get("routes")
            if isinstance(self.routes_info.get("routes"), list)
            else []
        )
        self.visible_routes = [route for route in routes if isinstance(route, dict)]
        header = self.query_one("#routes-header", Static)
        if self.routes_error and not self.visible_routes:
            header.update(Text.assemble(
                (" ROUTES ", "bold reverse"),
                ("  ", ""),
                (f"no routes — {str(self.routes_error)[:120]}", "bold red"),
                ("  check routing API URL/secret or press r", "dim"),
            ))
        else:
            parts: list[tuple[str, str]] = [
                (" ROUTES ", "bold reverse"),
                ("  ", ""),
                (f"{len(self.visible_routes)} recent", "bold"),
                ("  newest first  enter opens detail", "dim"),
            ]
            if self.routes_error:
                parts.extend([
                    ("  ", ""),
                    (str(self.routes_error), "bold yellow"),
                ])
            elif not self.visible_routes:
                if not (self.api_url and self.api_secret):
                    hint = "no routes — configure routing API secret or wait for traffic"
                else:
                    hint = "no recent route requests yet — press s to smoke test"
                parts.extend([
                    ("  ", ""),
                    (hint, "bold yellow"),
                ])
            header.update(Text.assemble(*parts))
        table = self.query_one("#routes-table", DataTable)
        table.clear()
        for index, route in enumerate(self.visible_routes):
            table.add_row(
                *route_list_cells(route),
                key=str(route.get("id") or index),
            )

    @work(thread=True, exclusive=True, group="status")
    def refresh_data(self) -> None:
        if not self._refresh_lock.acquire(blocking=False):
            return
        try:
            futures = {
                "status": None,
                "host": None,
                "routes": None,
                "remote": None,
                "fan": None,
                "cloud": None,
            }
            with ThreadPoolExecutor(max_workers=6) as pool:
                futures["status"] = pool.submit(routing_common.status, self.url)
                if self.host_url:
                    futures["host"] = pool.submit(routing_common.host_health, self.host_url)
                if self.api_url and self.api_secret:
                    futures["routes"] = pool.submit(
                        routing_common.recent_routes,
                        self.api_url,
                        self.api_secret,
                    )
                if self.ssh_host:
                    futures["remote"] = pool.submit(
                        routing_common.remote_probe,
                        self.ssh_host,
                        self.ssh_key,
                    )
                if self.fan_url:
                    futures["fan"] = pool.submit(
                        fetch_fan_status,
                        self.fan_url,
                    )
                if self.cloud:
                    futures["cloud"] = pool.submit(routing_common.cloud_run)
                results: dict = {}
                for name, future in futures.items():
                    if future is None:
                        continue
                    try:
                        results[name] = future.result()
                    except Exception as error:
                        results[name] = {"error": str(error)}
            self.call_from_thread(self.apply_snapshot, results)
        finally:
            self._refresh_lock.release()

    @work(thread=True, exclusive=True, group="smoke")
    def run_smoke(self) -> None:
        self.call_from_thread(self.set_smoke_loading, True)
        result = routing_common.smoke(self.url)
        result = dict(result)
        result["at"] = time.time()
        self.call_from_thread(self.set_smoke_result, result)

    def set_smoke_loading(self, loading: bool) -> None:
        self.smoke_loading = loading
        self.update_view()

    def set_smoke_result(self, result: dict) -> None:
        self.smoke_loading = False
        self.smoke = result
        self.update_view()
        status = result.get("statusCode")
        self.notify(
            f"Smoke route: HTTP {status}",
            severity="information" if status == 200 else "error",
        )

    @work(thread=True, exclusive=True, group="logs")
    def load_logs(self) -> None:
        if not self._logs_lock.acquire(blocking=False):
            return
        try:
            result = routing_common.container_logs(
                self.logs_service,
                80,
                self.ssh_host,
                self.ssh_key,
            )
            text = result.get("text") or result.get("error") or "no logs"
            lines = text.splitlines()
            if self.log_filter == "warn":
                pattern = re.compile(r"error|warn|fatal|fail", re.IGNORECASE)
                lines = [line for line in lines if pattern.search(line)]
            filtered = "\n".join(lines) if lines else "no matching log lines"
            self.call_from_thread(self.apply_logs, filtered)
        finally:
            self._logs_lock.release()

    def apply_logs(self, text: str) -> None:
        log = self.query_one("#logs-log", RichLog)
        log.clear()
        log.write(text)
        self.query_one("#logs-header", Static).update(self._logs_title())

    def auto_refresh_logs(self) -> None:
        try:
            active = self.query_one(TabbedContent).active
        except Exception:
            return
        if active == "logs":
            self.load_logs()

    def on_tabbed_content_tab_activated(
        self,
        event: TabbedContent.TabActivated,
    ) -> None:
        if event.pane is not None and event.pane.id == "logs":
            self.query_one("#logs-log", RichLog).focus()
            self.load_logs()

    def on_data_table_row_selected(
        self,
        event: DataTable.RowSelected,
    ) -> None:
        if event.data_table.id != "routes-table":
            return
        index = event.cursor_row
        if 0 <= index < len(self.visible_routes):
            self.push_screen(RouteScreen(self.visible_routes[index], self.tz_offset))

    def focus_default(self) -> None:
        try:
            self.query_one(TabbedContent).active = "routes"
        except Exception:
            pass
        try:
            self.query_one("#routes-table", DataTable).focus()
        except Exception:
            super().focus_default()

    def refresh_active(self) -> None:
        self.refresh_data()

    def action_refresh(self) -> None:
        self.refresh_data()

    def action_smoke(self) -> None:
        self.run_smoke()

    def action_logs(self) -> None:
        self.query_one(TabbedContent).active = "logs"
        self.query_one("#logs-log", RichLog).focus()
        self.load_logs()

    def action_show_routes(self) -> None:
        self.query_one(TabbedContent).active = "routes"
        self.query_one("#routes-table", DataTable).focus()

    def action_show_logs(self) -> None:
        self.action_logs()

    def action_cycle_log_service(self) -> None:
        self.logs_service = "caddy" if self.logs_service == "valhalla" else "valhalla"
        self.query_one("#logs-header", Static).update(self._logs_title())
        if self.query_one(TabbedContent).active == "logs":
            self.load_logs()

    def action_cycle_log_filter(self) -> None:
        self.log_filter = "warn" if self.log_filter == "all" else "all"
        self.query_one("#logs-header", Static).update(self._logs_title())
        if self.query_one(TabbedContent).active == "logs":
            self.load_logs()

    def action_help(self) -> None:
        self.push_screen(HelpScreen(
            "routetop",
            "r                    refresh status, hardware, routes and telemetry\n"
            "s                    run route smoke test\n"
            "l / 2                open Logs and load recent Pi logs\n"
            "v                    cycle log service (valhalla / caddy)\n"
            "f                    cycle log filter (all / warn+error)\n"
            "1                    open Routes\n"
            "enter                open route detail\n"
            "question mark        this help\n"
            "q                    quit\n",
        ))


class RoutetopApp(SinglePaneApp):
    TITLE = "routetop"

    def __init__(
        self,
        url: str = "",
        refresh_seconds: int = 30,
        cloud: bool = False,
        host_url: str = "",
        ssh_host: str = "",
        ssh_key: str = "",
        api_url: str = "",
        api_secret: str = "",
        tz_offset: float = 0,
        fan_url: str = "",
    ):
        super().__init__(
            RoutetopPane(
                url=url,
                refresh_seconds=refresh_seconds,
                cloud=cloud,
                host_url=host_url,
                ssh_host=ssh_host,
                ssh_key=ssh_key,
                api_url=api_url,
                api_secret=api_secret,
                tz_offset=tz_offset,
                fan_url=fan_url,
            ),
            title="routetop",
        )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="")
    parser.add_argument("--refresh", type=int, default=30)
    parser.add_argument("--cloud", action="store_true")
    parser.add_argument("--host-url", default="")
    parser.add_argument("--ssh-host", default="")
    parser.add_argument("--ssh-key", default="")
    parser.add_argument("--api-url", default="")
    parser.add_argument("--api-secret", default="")
    parser.add_argument("--api-secret-file", default="")
    parser.add_argument("--tz-offset", type=float, default=0.0)
    parser.add_argument("--fan-url", default="")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    secret = args.api_secret or load_secret_file(args.api_secret_file)
    if args.once:
        data = {
            "url": args.url or routing_common.valhalla_url(),
            "status": routing_common.status(args.url),
            "host": (
                routing_common.host_health(args.host_url)
                if args.host_url else {}
            ),
            "routes": (
                routing_common.recent_routes(args.api_url, secret)
                if args.api_url and secret else {}
            ),
            "remote": (
                routing_common.remote_probe(args.ssh_host, args.ssh_key)
                if args.ssh_host else {}
            ),
            "cloud": routing_common.cloud_run() if args.cloud else {},
        }
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    RoutetopApp(
        url=args.url,
        refresh_seconds=max(5, args.refresh),
        cloud=args.cloud,
        host_url=args.host_url,
        ssh_host=args.ssh_host,
        ssh_key=args.ssh_key,
        api_url=args.api_url,
        api_secret=secret,
        tz_offset=args.tz_offset,
        fan_url=args.fan_url,
    ).run()


if __name__ == "__main__":
    main()
