import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.widgets import RichLog, Static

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
    duration_text,
    format_timestamp,
    pi_resources_text,
    relative_age,
)

from .preview import TilePreviewScreen, size_text
from .status import (
    attach_fan_status,
    collect_status,
    fetch_logs,
    remote_status,
    run_sync,
    verify_payload,
)

BADGE_STYLES = {
    "OK": "bold green",
    "WARN": "bold yellow",
    "STALE": "bold yellow",
    "ERROR": "bold red",
    "ERR": "bold red",
}


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _timestamp(value, tz_offset):
    formatted = format_timestamp(value, tz_offset)
    return formatted or "-"


def _age(value):
    age = relative_age(value, empty="")
    return f"{age} ago" if age else "-"


def _append_section(text, title):
    text.append("\n\n")
    text.append(f" {title} ", "bold reverse")
    text.append("\n")


def _append_field(text, label, value, style="bold", first=False):
    if not first:
        text.append("\n")
    text.append(f"  {label:<12}", "dim")
    text.append(str(value), style)


def _check_symbol(value):
    if value is True:
        return "yes", "bold green"
    if value is False:
        return "no", "bold red"
    return "unavailable", "dim"


def status_text(payload, action_state=None, tz_offset=7.0):
    payload = payload if isinstance(payload, dict) else {}
    action_state = action_state if isinstance(action_state, dict) else {}
    text = Text()
    if not payload:
        text.append(" WATCH TILES ", "bold reverse")
        text.append("  ", "")
        text.append("…", "bold cyan")
        text.append("  collecting status", "dim")
        busy = str(action_state.get("busy") or "")
        if busy:
            text.append("  ·  ", "dim")
            text.append(
                {
                    "refreshing": "refreshing status…",
                    "syncing": "syncing latest manifest…",
                    "verifying": "verifying bundle and tiles…",
                }.get(busy, busy),
                "bold cyan",
            )
        return text

    badge = str(payload.get("badge") or "ERROR")
    manifest = payload.get("manifest") if isinstance(payload.get("manifest"), dict) else {}
    state = payload.get("state") if isinstance(payload.get("state"), dict) else {}
    counts = payload.get("tileCounts") if isinstance(payload.get("tileCounts"), dict) else {}
    checks = payload.get("manifestChecks") if isinstance(payload.get("manifestChecks"), dict) else {}
    bundle = payload.get("bundle") if isinstance(payload.get("bundle"), dict) else {}
    last_pull = payload.get("lastPull") if isinstance(payload.get("lastPull"), dict) else {}
    timer_info = payload.get("timerInfo") if isinstance(payload.get("timerInfo"), dict) else {}
    gateway = payload.get("gateway")
    current_version = payload.get("current") or payload.get("version") or "-"
    age_seconds = _number(payload.get("ageSeconds"))
    heartbeat_age = _number(payload.get("heartbeatAgeSeconds"))
    stale_seconds = _number(payload.get("staleSeconds"))
    last_check_at = payload.get("lastCheckAt") or state.get("lastCheckAt")
    last_check_status = payload.get("lastCheckStatus") or state.get("lastCheckStatus") or "-"
    last_check_error = payload.get("lastError") or state.get("lastError")
    health_timer_info = payload.get("healthTimerInfo") if isinstance(payload.get("healthTimerInfo"), dict) else {}
    health_timer_state = str(payload.get("healthTimer") or health_timer_info.get("state") or "unknown")
    audit = payload.get("audit") if isinstance(payload.get("audit"), dict) else {}

    text.append(" WATCH TILES ", "bold reverse")
    text.append("  status ", "dim")
    text.append(badge, BADGE_STYLES.get(badge, "bold red"))
    text.append("  current ", "dim")
    text.append(str(current_version), "bold")
    text.append("  synced ", "dim")
    text.append(
        f"{duration_text(age_seconds)} ago" if age_seconds is not None else "-",
        "bold",
    )
    heartbeat_style = (
        "bold red"
        if heartbeat_age is not None
        and stale_seconds is not None
        and heartbeat_age > stale_seconds
        else "bold"
    )
    text.append("  checked ", "dim")
    text.append(
        f"{duration_text(heartbeat_age)} ago" if heartbeat_age is not None else "-",
        heartbeat_style,
    )
    timer_state = str(payload.get("timer") or timer_info.get("state") or "unknown")
    text.append("  timer ", "dim")
    text.append(timer_state, "bold green" if timer_state == "active" else "bold yellow")

    _append_section(text, "LAST PULL")
    result = str(payload.get("stateStatus") or state.get("status") or "-")
    result_style = "bold green" if result == "updated" else "bold yellow"
    _append_field(
        text,
        "result",
        f"{result} at {_timestamp(state.get('at'), tz_offset)} ({_age(state.get('at'))})",
        result_style,
        first=True,
    )
    pulled_version = last_pull.get("version") or state.get("version") or current_version
    _append_field(text, "pulled", f"versions/{pulled_version}", "bold")
    _append_field(text, "previous", state.get("previous") or last_pull.get("previous") or "-", "bold")
    manifest_url = manifest.get("url") or last_pull.get("manifestUrl") or "-"
    _append_field(text, "manifest", manifest_url, "dim")
    check_style = "bold red" if last_check_status == "failed" else "bold"
    _append_field(
        text,
        "last check",
        f"{last_check_status} at {_timestamp(last_check_at, tz_offset)} ({_age(last_check_at)})",
        check_style,
    )
    if last_check_error:
        _append_field(text, "error", str(last_check_error)[:180], "bold red")

    _append_section(text, "HEALTH AUDIT")
    if audit.get("available"):
        audit_ok = audit.get("ok")
        audit_value = (
            "ok" if audit_ok is True
            else "failed" if audit_ok is False
            else "-"
        )
        audit_style = (
            "bold green" if audit_ok is True
            else "bold red" if audit_ok is False
            else "bold yellow"
        )
        _append_field(text, "result", audit_value, audit_style, first=True)
        _append_field(
            text,
            "checked",
            f"{_timestamp(audit.get('ts'), tz_offset)} ({_age(audit.get('ts'))})",
            "bold",
        )
        audit_checks = audit.get("checks") if isinstance(audit.get("checks"), dict) else {}
        if audit_checks:
            passed = sum(
                1 for item in audit_checks.values()
                if isinstance(item, dict) and item.get("ok") is True
            )
            failed = [
                str(name) for name, item in audit_checks.items()
                if isinstance(item, dict) and item.get("ok") is False
            ]
            check_value = f"{passed} ok, {len(failed)} failed"
            if failed:
                check_value += f" ({', '.join(failed[:4])})"
            _append_field(
                text,
                "checks",
                check_value,
                "bold red" if failed else "bold green",
            )
        problems = audit.get("problems") if isinstance(audit.get("problems"), list) else []
        if problems:
            _append_field(
                text,
                "problems",
                "; ".join(str(item) for item in problems[:3])[:180],
                "bold red",
            )
        elif audit.get("error"):
            _append_field(text, "error", str(audit.get("error"))[:180], "bold red")
        failures_24h = _number(audit.get("failures24h")) or 0
        if failures_24h:
            _append_field(
                text,
                "24h failures",
                f"{int(failures_24h)}  last {_age(audit.get('lastFailureAt'))}",
                "bold yellow",
            )
    else:
        _append_field(text, "result", "unavailable", "dim", first=True)

    _append_section(text, "LATEST MANIFEST / BUNDLE")
    if manifest.get("fetched"):
        latest = manifest.get("version") or "-"
        matches = bool(manifest.get("matches"))
        _append_field(text, "latest GCS", latest, "bold", first=True)
        _append_field(text, "matches", "yes" if matches else "no", "bold green" if matches else "bold red")
        _append_field(
            text,
            "generated",
            _timestamp(manifest.get("generatedAt"), tz_offset),
            "bold",
        )
        bundle_bytes = _number(bundle.get("bytes"))
        bundle_bits = [
            str(bundle.get("name") or "-"),
            size_text(bundle_bytes) if bundle_bytes is not None else "-",
        ]
        digest = str(bundle.get("sha256") or "")
        bundle_bits.append(f"sha256 {digest[:16]}…" if digest else "sha256 -")
        _append_field(text, "bundle", "  ".join(bundle_bits), "bold")
        check_bits = []
        for key, label in (
            ("version", "version"),
            ("sha256", "sha256"),
            ("bytes", "bytes"),
            ("tileCounts", "tile counts"),
            ("totalTiles", "total tiles"),
        ):
            symbol, style = _check_symbol(checks.get(key))
            check_bits.append((f"{label} {symbol}", style))
        text.append("\n  checks      ", "dim")
        for index, (part, style) in enumerate(check_bits):
            if index:
                text.append(" · ", "dim")
            text.append(part, style)
    elif manifest.get("url"):
        _append_field(
            text,
            "latest GCS",
            f"unavailable: {manifest.get('error') or 'fetch failed'}",
            "bold red",
            first=True,
        )
    else:
        _append_field(text, "latest GCS", "no manifest URL configured", "bold yellow", first=True)

    _append_section(text, "TILES")
    _append_field(
        text,
        "count",
        f"{int(payload.get('totalTiles') or 0):,} total  "
        f"light {int(counts.get('light') or 0):,}  "
        f"dark {int(counts.get('dark') or 0):,}",
        "bold",
        first=True,
    )
    expected_total = _number(payload.get("expectedTotalTiles"))
    expected_counts = payload.get("tileCountsExpected") if isinstance(payload.get("tileCountsExpected"), dict) else {}
    if expected_total is not None:
        total_matches = int(expected_total) == int(payload.get("totalTiles") or 0)
        counts_match = bool(checks.get("tileCounts")) if checks.get("tileCounts") is not None else total_matches
        _append_field(
            text,
            "expected",
            f"{int(expected_total):,} total  {expected_counts or {}}  "
            f"matches: {'yes' if total_matches and counts_match else 'no'}",
            "bold green" if total_matches and counts_match else "bold yellow",
        )
    else:
        _append_field(text, "expected", "not available (manifest not fetched)", "dim")
    zoom = manifest.get("zoom") if isinstance(manifest.get("zoom"), dict) else {}
    zoom_text = f"z{zoom.get('min', '-')}-z{zoom.get('max', '-')}" if zoom else "-"
    themes = manifest.get("themes") if isinstance(manifest.get("themes"), list) else []
    tile_size = manifest.get("tileSize")
    coverage = [zoom_text]
    if tile_size:
        coverage.append(f"{tile_size}px WebP")
    if themes:
        coverage.append("themes " + ",".join(str(item) for item in themes))
    _append_field(text, "coverage", "  ".join(coverage), "bold")
    bounds = manifest.get("bounds") if isinstance(manifest.get("bounds"), dict) else {}
    if bounds:
        _append_field(
            text,
            "bounds",
            f"lat {bounds.get('minLat', '-')}..{bounds.get('maxLat', '-')}  "
            f"lng {bounds.get('minLng', '-')}..{bounds.get('maxLng', '-')}",
            "bold",
        )
    tile_bytes = _number(payload.get("tileBytes")) or 0
    disk_free = _number(payload.get("diskFreeBytes"))
    _append_field(
        text,
        "size",
        f"{size_text(tile_bytes)} on disk  disk free "
        f"{size_text(disk_free) if disk_free is not None else '-'}",
        "bold",
    )
    versions = payload.get("versions") if isinstance(payload.get("versions"), list) else []
    versions_preview = ", ".join(str(item) for item in versions[:4])
    if len(versions) > 4:
        versions_preview += ", …"
    _append_field(
        text,
        "versions",
        f"{payload.get('versionsKept', len(versions))} kept: {versions_preview or '-'}",
        "bold",
    )

    _append_section(text, "SERVICE")
    if isinstance(gateway, dict):
        if gateway.get("ok"):
            latency = _number(gateway.get("latencyMs"))
            latency_text = f"  {latency:.0f} ms" if latency is not None else ""
            gateway_value = (
                f"OK  version {gateway.get('version') or '-'}  "
                f"HTTP {gateway.get('httpStatus') or '-'}{latency_text}"
            )
            _append_field(text, "gateway", gateway_value, "bold green", first=True)
        else:
            error = gateway.get("error") or payload.get("gatewayError") or "unreachable"
            _append_field(
                text,
                "gateway",
                f"ERROR  HTTP {gateway.get('httpStatus') or '-'}  {error}",
                "bold red",
                first=True,
            )
    else:
        _append_field(text, "gateway", "not configured", "dim", first=True)
    timer_line = timer_state
    if timer_info.get("next"):
        timer_line += f"  next {timer_info['next']}"
    if timer_info.get("last"):
        timer_line += f"  last {timer_info['last']}"
    _append_field(text, "timer", timer_line, "bold" if timer_state == "active" else "bold yellow")
    health_timer_line = health_timer_state
    if health_timer_info.get("next"):
        health_timer_line += f"  next {health_timer_info['next']}"
    if health_timer_info.get("last"):
        health_timer_line += f"  last {health_timer_info['last']}"
    _append_field(
        text,
        "health timer",
        health_timer_line,
        "bold" if health_timer_state == "active" else "bold yellow",
    )
    _append_field(
        text,
        "state",
        f"{payload.get('stateStatus') or '-'}  version {payload.get('version') or '-'}  "
        f"root {payload.get('root') or '-'}",
        "dim",
    )

    _append_section(text, "ACTION")
    busy = str(action_state.get("busy") or "")
    busy_labels = {
        "refreshing": "refreshing status…",
        "syncing": "syncing latest manifest…",
        "verifying": "verifying bundle and tiles…",
    }
    if busy:
        _append_field(text, "busy", busy_labels.get(busy, busy), "bold cyan", first=True)
    else:
        _append_field(text, "state", "idle", "dim", first=True)
    last_sync = action_state.get("last_sync") if isinstance(action_state.get("last_sync"), dict) else None
    if last_sync:
        if last_sync.get("state") == "running":
            sync_value = f"running since {_timestamp(last_sync.get('at'), tz_offset)}"
            sync_style = "bold cyan"
        else:
            sync_value = (
                f"{'ok' if last_sync.get('ok') else 'failed'}: "
                f"{last_sync.get('message') or '-'}  at "
                f"{_timestamp(last_sync.get('at'), tz_offset)}"
            )
            sync_style = "bold green" if last_sync.get("ok") else "bold red"
        _append_field(text, "last sync", sync_value, sync_style)
    last_verify = action_state.get("last_verify") if isinstance(action_state.get("last_verify"), dict) else None
    if last_verify:
        passed = sum(1 for item in last_verify.get("checks") or [] if item.get("ok") is True)
        failed = last_verify.get("failed") or []
        if last_verify.get("ok"):
            noun = "check" if passed == 1 else "checks"
            verify_value = f"ok ({passed} {noun} passed)  at {_timestamp(last_verify.get('checkedAt'), tz_offset)}"
            verify_style = "bold green"
        else:
            verify_value = (
                f"failed: {', '.join(str(name) for name in failed) or 'unknown'}"
                f"  at {_timestamp(last_verify.get('checkedAt'), tz_offset)}"
            )
            verify_style = "bold red"
        _append_field(text, "last verify", verify_value, verify_style)
    error = action_state.get("last_error")
    if error:
        _append_field(text, "error", str(error)[:180], "bold red")
    return text


class WatchLogsScreen(DialogScreen):
    BINDINGS = DialogScreen.BINDINGS + [
        Binding("r", "reload", "Reload"),
    ]
    DEFAULT_CSS = """
    #watch-logs-meta {
        height: 1;
        color: $text-muted;
    }
    #watch-logs {
        height: 1fr;
        width: 1fr;
        background: $surface;
    }
    """

    def __init__(
        self,
        root,
        ssh_host="",
        ssh_key="",
        remote_root="",
        tz_offset=7.0,
    ):
        super().__init__(hint="r reload    arrows / page keys scroll    Esc / q close")
        self.root = str(root)
        self.ssh_host = ssh_host
        self.ssh_key = ssh_key
        self.remote_root = remote_root
        self.tz_offset = tz_offset
        self._lock = threading.Lock()

    def render_header(self):
        target = self.ssh_host or self.root
        return Text.assemble(
            (" LOGS ", "bold reverse"),
            ("  ", ""),
            ("watch-tiles sync", "bold"),
            ("  ", ""),
            (target, "dim"),
        )

    def compose_body(self) -> ComposeResult:
        yield Static("loading logs…", id="watch-logs-meta")
        yield RichLog(id="watch-logs", highlight=False, markup=False, wrap=True)

    def on_mount(self) -> None:
        super().on_mount()
        self.action_reload()

    def action_reload(self) -> None:
        if not self._lock.acquire(blocking=False):
            return
        try:
            self.query_one("#watch-logs-meta", Static).update(
                Text(f" loading logs from {self.ssh_host or self.root}…", style="dim")
            )
        except Exception:
            pass
        self._load_logs()

    @work(thread=True, exclusive=True, group="logs")
    def _load_logs(self) -> None:
        text = ""
        try:
            try:
                text, error = fetch_logs(
                    root=self.root,
                    ssh_host=self.ssh_host,
                    ssh_key=self.ssh_key,
                    remote_root=self.remote_root,
                    lines=80,
                )
                if error:
                    text = f"{text}\n{error}".strip()
            except Exception as error:
                text = str(error)
        finally:
            self._lock.release()
        try:
            self.app.call_from_thread(self._apply_logs, text)
        except Exception:
            pass

    def _apply_logs(self, text: str) -> None:
        if self.app.screen is not self:
            return
        log = self.query_one("#watch-logs", RichLog)
        log.clear()
        log.write(text or "no logs")
        line_count = len((text or "").splitlines())
        self.query_one("#watch-logs-meta", Static).update(
            Text(
                f" {line_count} lines · {self.ssh_host or self.root} · r reload",
                style="dim",
            )
        )


class WatchTopPane(ServicePane):
    tab_id = "watch"
    tab_title = "Watch tiles"
    hints = "r refresh  p preview  s sync  v verify  l logs  ? help"
    DEFAULT_CSS = """
    #watch-resources {
        height: auto;
        margin: 0 1;
        padding: 0 1;
        border: round $panel;
        background: $panel;
    }
    #watch-scroll {
        height: 1fr;
        margin: 1 1 0 1;
        padding: 1 2;
        border: round $panel;
        background: $panel;
    }
    #watch-status {
        height: auto;
        width: 1fr;
    }
    """
    BINDINGS = [
        Binding("r", "refresh", "Refresh"),
        Binding("p", "preview", "Preview"),
        Binding("enter", "preview", "Preview", show=False),
        Binding("s", "sync", "Sync"),
        Binding("v", "verify", "Verify"),
        Binding("l", "logs", "Logs"),
        Binding("question_mark", "help", "Help"),
    ]

    def __init__(
        self,
        root,
        gateway_url="",
        token_file="",
        manifest_url="",
        ssh_host="",
        ssh_key="~/.ssh/roadassist_pi",
        remote_root="/home/archlinux/roadassist-watch-tiles",
        stale_hours=192.0,
        tz_offset=7.0,
        auto_refresh_seconds=25.0,
        fan_url="",
        local_fan_fetch=False,
    ):
        super().__init__()
        self.root = str(root)
        self.gateway_url = gateway_url
        self.token_file = token_file
        self.manifest_url = manifest_url
        self.ssh_host = ssh_host
        self.ssh_key = ssh_key
        self.remote_root = remote_root
        self.stale_hours = stale_hours
        self.tz_offset = tz_offset
        self.fan_url = fan_url
        self.local_fan_fetch = local_fan_fetch
        self.auto_refresh_seconds = max(5.0, float(auto_refresh_seconds))
        self.status = {}
        self.busy = ""
        self.error = None
        self.last_sync = None
        self.last_verify = None
        self._refresh_lock = threading.Lock()
        self._sync_lock = threading.Lock()
        self._last_status_at = None

    def compose(self) -> ComposeResult:
        yield Static(id="watch-resources")
        with VerticalScroll(id="watch-scroll"):
            yield Static(id="watch-status")

    def on_mount(self) -> None:
        self._render_view()
        self.set_interval(self.auto_refresh_seconds, self._auto_refresh)
        self.refresh_status()

    def focus_default(self) -> None:
        try:
            self.query_one("#watch-scroll", VerticalScroll).focus()
        except Exception:
            super().focus_default()

    def _collect_payload(self):
        if self.ssh_host:
            args = SimpleNamespace(
                root=self.root,
                gateway_url=self.gateway_url,
                token_file=self.token_file,
                manifest_url=self.manifest_url,
                stale_hours=self.stale_hours,
                ssh_host=self.ssh_host,
                ssh_key=self.ssh_key,
                remote_root=self.remote_root,
                remote_script=f"{self.remote_root}/tools/watchtop/watchtop/status.py",
                fan_url="" if self.local_fan_fetch else self.fan_url,
            )
            payload = remote_status(args)
            if self.local_fan_fetch:
                payload = attach_fan_status(payload, self.fan_url)
            return payload
        return collect_status(
            root=self.root,
            gateway_url=self.gateway_url,
            token_file=self.token_file,
            manifest_url=self.manifest_url,
            stale_seconds=self.stale_hours * 3600,
            fan_url=self.fan_url,
            include_host=True,
        )

    def _action_state(self):
        return {
            "busy": self.busy,
            "last_sync": self.last_sync,
            "last_verify": self.last_verify,
            "last_error": self.error,
        }

    def _render_resources(self) -> None:
        try:
            host = self.status.get("host") if isinstance(self.status.get("host"), dict) else {}
            resources = host.get("resources") if isinstance(host.get("resources"), dict) else {}
            fan = host.get("fan") if isinstance(host.get("fan"), dict) else None
            fan_error = host.get("fanError")
            self.query_one("#watch-resources", Static).update(
                pi_resources_text(resources, fan, fan_error)
            )
        except Exception:
            pass

    def _render_view(self) -> None:
        self._render_resources()
        try:
            self.query_one("#watch-status", Static).update(
                status_text(
                    self.status,
                    action_state=self._action_state(),
                    tz_offset=self.tz_offset,
                )
            )
        except Exception:
            pass

    def refresh_status(self):
        if self.busy in ("syncing", "verifying"):
            return False
        if not self._refresh_lock.acquire(blocking=False):
            return False
        self.busy = "refreshing"
        self._render_view()
        self._fetch_status()
        return True

    @work(thread=True, exclusive=True, group="status")
    def _fetch_status(self) -> None:
        try:
            try:
                payload = self._collect_payload()
            except Exception as error:
                payload = {"badge": "ERROR", "error": str(error)}
            try:
                self.call_from_thread(self.apply_status, payload)
            except Exception:
                pass
        finally:
            self._refresh_lock.release()

    def apply_status(self, payload) -> None:
        if not isinstance(payload, dict):
            payload = {"badge": "ERROR", "error": "invalid status payload"}
        self.status = payload
        self._last_status_at = time.monotonic()
        manifest = payload.get("manifest") if isinstance(payload.get("manifest"), dict) else {}
        self.error = payload.get("error") or manifest.get("error")
        if self.busy == "refreshing":
            self.busy = ""
        badge = str(payload.get("badge") or "ERROR")
        mapped = "ERR" if badge in ("ERROR", "ERR") else badge
        self.report_status(mapped)
        self._render_view()

    def refresh_active(self) -> None:
        if self.busy == "refreshing" and not self._refresh_lock.locked():
            self.busy = ""
        self.refresh_status()

    def _auto_refresh(self) -> None:
        if not getattr(self, "_pane_active", True):
            return
        if self.busy in ("syncing", "verifying"):
            return
        if self._refresh_lock.locked():
            return
        if self.busy == "refreshing":
            self.busy = ""
        self.refresh_status()

    def action_refresh(self) -> None:
        self.refresh_status()

    def action_preview(self) -> None:
        self.push_screen(TilePreviewScreen(
            self.root,
            self.status,
            ssh_host=self.ssh_host,
            ssh_key=self.ssh_key,
            remote_root=self.remote_root,
        ))

    def action_sync(self) -> None:
        if self.busy == "syncing" or self._sync_lock.locked():
            self.notify("Sync already running", severity="warning")
            return
        if self.busy == "verifying":
            self.notify("Verify is running", severity="warning")
            return
        if self._refresh_lock.locked():
            self.notify("Status refresh is running", severity="warning")
            return
        state = self.status.get("state") if isinstance(self.status.get("state"), dict) else {}
        manifest_url = (
            self.manifest_url
            or (self.status.get("manifest") or {}).get("url")
            or state.get("manifestUrl")
            or ""
        )
        if not manifest_url:
            self.notify("No manifest URL configured", severity="error")
            return
        self.push_screen(
            ConfirmScreen("Run watch-tiles sync now?"),
            lambda confirmed: self._start_sync(manifest_url) if confirmed else None,
        )

    def _start_sync(self, manifest_url) -> None:
        if self.busy in ("syncing", "verifying"):
            self.notify("Another watch-tiles action is running", severity="warning")
            return
        if not self._sync_lock.acquire(blocking=False):
            self.notify("Sync already running", severity="warning")
            return
        self.busy = "syncing"
        self.last_sync = {
            "state": "running",
            "at": datetime.now(timezone.utc).isoformat(),
        }
        self.error = None
        self._render_view()
        self._run_sync_worker(manifest_url)

    @work(thread=True, exclusive=True, group="control")
    def _run_sync_worker(self, manifest_url) -> None:
        ok = False
        message = ""
        try:
            try:
                result = run_sync(
                    root=self.root,
                    manifest_url=manifest_url,
                    ssh_host=self.ssh_host,
                    ssh_key=self.ssh_key,
                    remote_root=self.remote_root,
                )
                code = getattr(result, "returncode", 1)
                stdout = (getattr(result, "stdout", "") or "").strip()
                stderr = (getattr(result, "stderr", "") or "").strip()
                if code == 0:
                    ok = True
                    lines = [line for line in stdout.splitlines() if line.strip()]
                    message = lines[-1] if lines else "sync completed"
                else:
                    message = stderr or stdout or f"sync exited {code}"
            except Exception as error:
                message = str(error)
        finally:
            self._sync_lock.release()
        try:
            self.app.call_from_thread(self._finish_sync, ok, message)
        except Exception:
            pass

    def _finish_sync(self, ok: bool, message: str) -> None:
        self.last_sync = {
            "ok": ok,
            "message": str(message)[:240],
            "at": datetime.now(timezone.utc).isoformat(),
        }
        if self.busy == "syncing":
            self.busy = ""
        if ok:
            self.notify("Sync completed", timeout=2)
        else:
            self.error = self.last_sync["message"]
            self.notify(f"Sync failed: {self.error[:120]}", severity="error")
        self._render_view()
        if getattr(self, "_pane_active", True):
            self.refresh_status()

    def action_verify(self) -> None:
        if self.busy in ("syncing", "verifying"):
            self.notify("Another watch-tiles action is running", severity="warning")
            return
        if self.busy == "refreshing" and not self._refresh_lock.locked():
            self.busy = ""
        if not self._refresh_lock.acquire(blocking=False):
            self.notify("Refresh in progress", severity="warning")
            return
        self.busy = "verifying"
        self.error = None
        self._render_view()
        self._verify_worker()

    @work(thread=True, exclusive=True, group="control")
    def _verify_worker(self) -> None:
        payload = {}
        report = {"ok": False, "checks": [], "failed": ["status"]}
        try:
            try:
                payload = self._collect_payload()
            except Exception as error:
                payload = {"badge": "ERROR", "error": str(error)}
            report = verify_payload(payload)
        finally:
            self._refresh_lock.release()
        try:
            self.app.call_from_thread(self._finish_verify, payload, report)
        except Exception:
            pass

    def _finish_verify(self, payload: dict, report: dict) -> None:
        if self.busy == "verifying":
            self.busy = ""
        self.apply_status(payload)
        self.last_verify = report
        checks = report.get("checks") or []
        passed = sum(1 for item in checks if item.get("ok") is True)
        skipped = sum(1 for item in checks if item.get("ok") is None)
        if report.get("ok"):
            message = f"Verified: {passed} checks passed"
            if skipped:
                message += f", {skipped} skipped"
            self.notify(message, timeout=3)
        else:
            failed = report.get("failed") or []
            message = f"Verify failed: {', '.join(str(name) for name in failed[:4])}"
            self.error = message
            self.notify(message, severity="error", timeout=4)
        self._render_view()

    def action_logs(self) -> None:
        self.push_screen(WatchLogsScreen(
            self.root,
            ssh_host=self.ssh_host,
            ssh_key=self.ssh_key,
            remote_root=self.remote_root,
            tz_offset=self.tz_offset,
        ))

    def action_help(self) -> None:
        self.push_screen(HelpScreen(
            "watchtop",
            "r                    refresh status and latest manifest\n"
            "p / enter            preview current map tiles\n"
            "s                    run watch-tiles sync now\n"
            "v                    verify bundle, counts, sha256 and gateway\n"
            "l                    open scrollable sync logs\n"
            "question mark        help\n"
            "q                    quit\n\n"
            "Preview: arrows pan  +/- zoom  t light/dark  r reload  0 recenter  Esc close\n",
        ))


class WatchTopApp(SinglePaneApp):
    TITLE = "watchtop"

    def __init__(
        self,
        root,
        gateway_url="",
        token_file="",
        manifest_url="",
        ssh_host="",
        ssh_key="~/.ssh/roadassist_pi",
        remote_root="/home/archlinux/roadassist-watch-tiles",
        stale_hours=192.0,
        tz_offset=7.0,
        auto_refresh_seconds=25.0,
        fan_url="",
        local_fan_fetch=False,
    ):
        super().__init__(
            WatchTopPane(
                root,
                gateway_url=gateway_url,
                token_file=token_file,
                manifest_url=manifest_url,
                ssh_host=ssh_host,
                ssh_key=ssh_key,
                remote_root=remote_root,
                stale_hours=stale_hours,
                tz_offset=tz_offset,
                auto_refresh_seconds=auto_refresh_seconds,
                fan_url=fan_url,
                local_fan_fetch=local_fan_fetch,
            ),
            title="watchtop",
        )
