import argparse
import json
import math
import os
import sys
import threading
import time
from pathlib import Path

from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.widgets import (
    Button,
    DataTable,
    Footer,
    Input,
    Static,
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
    fan_rpm_text,
    pi_fan_summary,
)

from .client import DEFAULT_URL, FanClient, FanError


def _number(value: str, label: str) -> float:
    try:
        result = float(str(value).strip())
    except ValueError as error:
        raise ValueError(f"{label} must be a number") from error
    if not math.isfinite(result):
        raise ValueError(f"{label} must be finite")
    return result


def validate_point(values: dict[str, str]) -> dict:
    temp_c = _number(values.get("temp_c", ""), "temperature")
    duty = _number(values.get("duty_percent", ""), "duty")
    if temp_c < -50.0 or temp_c > 150.0:
        raise ValueError("temperature must be between -50 and 150")
    if duty < 0.0 or duty > 100.0:
        raise ValueError("duty must be between 0 and 100")
    return {"temp_c": temp_c, "duty_percent": duty}


def validate_fixed(values: dict[str, str]) -> dict:
    duty = _number(values.get("duty_percent", ""), "fixed duty")
    if duty < 0.0 or duty > 100.0:
        raise ValueError("fixed duty must be between 0 and 100")
    return {"fixed_duty_percent": duty}


def validate_settings(values: dict[str, str]) -> dict:
    hysteresis = _number(values.get("hysteresis_c", ""), "hysteresis")
    off_raw = str(values.get("off_below_c", "")).strip()
    off_below = None if off_raw == "" else _number(off_raw, "off below")
    min_duty = _number(
        values.get("min_running_duty_percent", ""),
        "minimum running duty",
    )
    ramp = _number(values.get("ramp_step_percent", ""), "ramp step")
    critical = _number(values.get("critical_temp_c", ""), "critical temperature")
    if hysteresis < 0.0 or hysteresis > 100.0:
        raise ValueError("hysteresis must be 0..100")
    if off_below is not None and (off_below < -50.0 or off_below > 150.0):
        raise ValueError("off below must be between -50 and 150")
    if critical < -50.0 or critical > 150.0:
        raise ValueError("critical temperature must be between -50 and 150")
    if min_duty < 0.0 or min_duty > 100.0:
        raise ValueError("minimum running duty must be 0..100")
    if ramp <= 0.0 or ramp > 100.0:
        raise ValueError("ramp step must be > 0 and <= 100")
    return {
        "hysteresis_c": hysteresis,
        "off_below_c": off_below,
        "min_running_duty_percent": min_duty,
        "ramp_step_percent": ramp,
        "critical_temp_c": critical,
    }


def curve_points(config: dict) -> list[dict]:
    raw = config.get("curve") if isinstance(config.get("curve"), list) else []
    points = []
    for item in raw:
        if isinstance(item, dict):
            points.append({
                "temp_c": float(item.get("temp_c", 0.0)),
                "duty_percent": float(item.get("duty_percent", 0.0)),
            })
    points.sort(key=lambda item: item["temp_c"])
    return points


def settings_text(config: dict) -> Text:
    if not config:
        return Text.assemble((" settings ", "dim"), ("waiting", "dim"))
    off_below = config.get("off_below_c")
    return Text.assemble(
        (" settings ", "dim"),
        (
            f"interp {config.get('interpolation', '?')}  "
            f"hyst {float(config.get('hysteresis_c') or 0):.1f}C  "
            f"offBelow {off_below if off_below is not None else '-'}C  "
            f"min {float(config.get('min_running_duty_percent') or 0):.0f}%  "
            f"ramp {float(config.get('ramp_step_percent') or 0):.0f}%/s  "
            f"critical {float(config.get('critical_temp_c') or 0):.0f}C",
            "dim",
        ),
    )


def status_summary_text(status: dict, config: dict) -> Text:
    if not status:
        return Text(" waiting for fan status", style="dim")
    control_mode = str(status.get("controlMode") or config.get("mode") or "curve")
    fan_duty = status.get("fanDutyPercent")
    target = status.get("targetDutyPercent")
    gpio_duty = status.get("gpioDutyPercent")
    temp = status.get("tempC")
    rpm = status.get("rpm")
    ok = status.get("ok") is not False
    duty_style = "bold"
    if not ok or status.get("tachFault") or status.get("tempFault"):
        duty_style = "bold red"
    elif status.get("critical"):
        duty_style = "bold yellow"
    duty_text = f"{fan_duty:.1f}%" if isinstance(fan_duty, (int, float)) else "?"
    target_text = f"{target:.1f}%" if isinstance(target, (int, float)) else "?"
    gpio_text = f"{gpio_duty:.1f}%" if isinstance(gpio_duty, (int, float)) else "?"
    temp_text = f"{temp:.1f}C" if isinstance(temp, (int, float)) else "?"
    rpm_text = fan_rpm_text(rpm)
    text = Text()
    text.append(" 12v fan ", style="dim")
    text.append(control_mode, style="bold")
    text.append("  ", style="dim")
    text.append(duty_text, style=duty_style)
    text.append(" duty  target ", style="dim")
    text.append(target_text, style="bold")
    text.append("  gpio ", style="dim")
    text.append(gpio_text, style="dim")
    text.append("  ", style="dim")
    text.append(f"{rpm_text} rpm" if rpm_text is not None else "rpm ?", style="bold")
    if control_mode == "fixed":
        fixed = status.get("fixedDutyPercent")
        text.append("  fixed ", style="dim")
        text.append(
            f"{fixed:.0f}%" if isinstance(fixed, (int, float)) else "?",
            style="bold",
        )
    if status.get("tachFault"):
        text.append("  TACH FAULT", style="bold red")
    if status.get("tempFault"):
        text.append("  TEMP FAULT", style="bold red")
    if status.get("critical"):
        text.append("  CRITICAL", style="bold red")
    pi_fan = pi_fan_summary(status.get("piFan"))
    if pi_fan:
        text.append("\n pi fan  ", style="dim")
        text.append("firmware  ", style="dim")
        text.append(pi_fan, style="bold")
    elif "piFan" in status:
        text.append("\n pi fan  ", style="dim")
        text.append("n/a", style="dim")
    text.append("\n temp    ", style="dim")
    if isinstance(temp, (int, float)):
        temp_style = (
            "bold red"
            if temp >= 80
            else "bold yellow"
            if temp >= 70
            else "bold"
        )
        text.append(temp_text, style=temp_style)
    else:
        text.append(temp_text, style="bold")
    if status.get("startup"):
        text.append("  startup", style="bold yellow")
    error = status.get("error")
    if error:
        text.append(f"\n error   {str(error)[:110]}", style="red")
    return text


class FanHeader(Static):
    def update_state(
        self,
        status: dict,
        error: str | None = None,
        updated_seconds: float | None = None,
    ) -> None:
        parts: list[tuple[str, str]] = [
            (" FANTOP ", "bold reverse"),
            ("  ", ""),
        ]
        if error:
            parts.extend([("OFFLINE", "bold red")])
        elif status:
            mode = str(status.get("controlMode") or "curve").upper()
            ok = status.get("ok") is not False
            parts.extend([
                (mode, "bold cyan" if mode == "CURVE" else "bold yellow"),
                ("  ", ""),
                ("ONLINE" if ok else "FAULT", "bold green" if ok else "bold red"),
            ])
        else:
            parts.append(("STARTING", "dim"))
        if updated_seconds is not None:
            freshness = "bold red" if error else "dim"
            parts.extend([
                ("  updated ", "dim"),
                (f"{updated_seconds:.0f}s", freshness),
            ])
        if error:
            parts.extend([
                ("  error ", "dim"),
                (str(error)[:80], "bold red"),
            ])
        self.update(Text.assemble(*parts))


class FormScreen(DialogScreen):
    BINDINGS = DialogScreen.BINDINGS + [
        Binding("ctrl+s", "apply", "Apply"),
    ]

    def __init__(
        self,
        title: str,
        fields: list[tuple[str, str, str]],
        hint: str = "Tab moves fields    Enter applies    Esc / q closes",
    ):
        super().__init__(hint=hint)
        self.title_text = title
        self.fields = fields
        self._inputs: dict[str, Input] = {}

    def render_header(self):
        return Text.assemble(
            (" EDIT ", "bold reverse"),
            ("  ", ""),
            (self.title_text, "bold"),
        )

    def compose_body(self) -> ComposeResult:
        for key, label, value in self.fields:
            yield Static(label, classes="form-label")
            widget = Input(value=str(value), id=f"field-{key}")
            self._inputs[key] = widget
            yield widget
        yield Static("", id="form-error", classes="form-error")
        with Horizontal(classes="form-buttons"):
            yield Button("Apply", variant="primary", id="apply")
            yield Button("Cancel", variant="default", id="cancel")

    def on_mount(self) -> None:
        super().on_mount()
        if self._inputs:
            self.call_after_refresh(next(iter(self._inputs.values())).focus)

    def validate(self, values: dict[str, str]) -> dict:
        raise NotImplementedError

    def _submit(self) -> None:
        values = {
            key: widget.value for key, widget in self._inputs.items()
        }
        try:
            result = self.validate(values)
        except ValueError as error:
            self.query_one("#form-error", Static).update(str(error))
            return
        self.dismiss(result)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "apply":
            self._submit()
        elif event.button.id == "cancel":
            self.dismiss(None)

    def on_input_submitted(self, _event: Input.Submitted) -> None:
        self._submit()

    def action_apply(self) -> None:
        self._submit()


class PointForm(FormScreen):
    def __init__(self, point: dict | None = None, title: str = "curve point"):
        point = point or {"temp_c": 40.0, "duty_percent": 40.0}
        super().__init__(
            title,
            [
                ("temp_c", "Temperature (C)", f"{float(point.get('temp_c', 40.0)):g}"),
                ("duty_percent", "Fan duty (%)", f"{float(point.get('duty_percent', 40.0)):g}"),
            ],
        )

    def validate(self, values: dict[str, str]) -> dict:
        return validate_point(values)


class FixedForm(FormScreen):
    def __init__(self, duty: float):
        super().__init__(
            "fixed fan speed",
            [
                ("duty_percent", "Fixed fan duty (%)", f"{float(duty):g}"),
            ],
        )

    def validate(self, values: dict[str, str]) -> dict:
        return validate_fixed(values)


class SettingsForm(FormScreen):
    def __init__(self, config: dict):
        off_below = config.get("off_below_c")
        super().__init__(
            "curve limits",
            [
                ("hysteresis_c", "Hysteresis (C)", f"{float(config.get('hysteresis_c') or 0):g}"),
                (
                    "off_below_c",
                    "Off below temperature (C, blank = never)",
                    "" if off_below is None else f"{float(off_below):g}",
                ),
                (
                    "min_running_duty_percent",
                    "Minimum curve duty (%)",
                    f"{float(config.get('min_running_duty_percent') or 0):g}",
                ),
                (
                    "ramp_step_percent",
                    "Ramp step (% per second)",
                    f"{float(config.get('ramp_step_percent') or 0):g}",
                ),
                (
                    "critical_temp_c",
                    "Critical temperature (C)",
                    f"{float(config.get('critical_temp_c') or 0):g}",
                ),
            ],
        )

    def validate(self, values: dict[str, str]) -> dict:
        return validate_settings(values)


class FantopPane(ServicePane):
    tab_id = "fan"
    tab_title = "Fan"
    hints = "r refresh  m mode  e edit  a add  d delete  +/- duty  h limits  x reset  ? help"
    DEFAULT_CSS = """
    #status {
        height: auto;
        padding: 0 1;
        background: $panel;
    }
    #settings {
        height: auto;
        padding: 0 1;
        background: $panel;
    }
    #curve-header {
        height: 2;
        padding: 0 1;
        color: $text;
    }
    #curve-table {
        height: 1fr;
        margin: 0 1;
    }
    .form-label {
        height: auto;
        padding: 1 0 0 0;
        color: $text-muted;
    }
    .form-error {
        height: auto;
        padding: 1 0 0 0;
        color: $error;
    }
    .form-buttons {
        height: auto;
        margin-top: 1;
    }
    """
    BINDINGS = [
        Binding("r", "refresh", "Refresh"),
        Binding("m", "toggle_mode", "Mode"),
        Binding("e", "edit", "Edit"),
        Binding("enter", "edit", "Edit", show=False),
        Binding("a", "add_point", "Add"),
        Binding("d", "delete_point", "Delete"),
        Binding("plus", "increase", "+"),
        Binding("minus", "decrease", "-"),
        Binding("h", "edit_settings", "Limits"),
        Binding("x", "reset_settings", "Reset"),
        Binding("question_mark", "help", "Help"),
    ]

    def __init__(
        self,
        client: FanClient,
        refresh_seconds: float = 2.0,
    ):
        super().__init__()
        self.client = client
        self.refresh_seconds = max(0.5, refresh_seconds)
        self.status: dict = {}
        self.config: dict = {}
        self.error: str | None = None
        self.error_time: float | None = None
        self._last_success_at: float | None = None
        self._selected_index = 0
        self._refresh_lock = threading.Lock()

    def compose(self) -> ComposeResult:
        yield FanHeader(id="header")
        yield Static(id="status")
        yield Static(id="settings")
        yield Static(id="curve-header")
        yield DataTable(id="curve-table")

    def on_mount(self) -> None:
        self.query_one(FanHeader).update_state({}, updated_seconds=0)
        self.query_one("#status", Static).update(
            status_summary_text({}, {})
        )
        self.query_one("#settings", Static).update(settings_text({}))
        self.query_one("#curve-header", Static).update(
            Text.assemble(
                (" CURVE ", "bold reverse"),
                ("  temp -> duty   enter edits point   a add   d delete   +/- adjust", "dim"),
            )
        )
        table = self.query_one("#curve-table", DataTable)
        table.add_columns("TEMP C", "DUTY %")
        table.cursor_type = "row"
        table.zebra_stripes = True
        self.set_interval(self.refresh_seconds, self.refresh_data)
        self.refresh_data()

    def _updated_seconds(self) -> float | None:
        if self._last_success_at is None:
            return None
        return max(0.0, time.monotonic() - self._last_success_at)

    def _show_error(self, message: str) -> None:
        self.error = message
        self.error_time = time.monotonic()
        self.report_status("ERR")
        self.query_one(FanHeader).update_state(
            self.status,
            error=message,
            updated_seconds=self._updated_seconds(),
        )
        if not self.status:
            self.query_one("#status", Static).update(Text.assemble(
                (" waiting for fan status", "dim"),
                ("  telemetry unavailable: ", "bold yellow"),
                (str(message)[:100], "bold red"),
                ("  press r to retry", "dim"),
            ))

    def apply_snapshot(self, status: dict, config: dict) -> None:
        self.error = None
        self.error_time = None
        self.status = status
        self.config = config
        self._last_success_at = time.monotonic()
        fault = (
            status.get("ok") is False
            or bool(status.get("tachFault"))
            or bool(status.get("tempFault"))
            or bool(status.get("critical"))
        )
        self.report_status("WARN" if fault else "OK")
        self.query_one(FanHeader).update_state(
            status,
            updated_seconds=0,
        )
        self.query_one("#status", Static).update(
            status_summary_text(status, config)
        )
        self.query_one("#settings", Static).update(settings_text(config))
        points = curve_points(config)
        table = self.query_one("#curve-table", DataTable)
        table.clear()
        for index, point in enumerate(points):
            table.add_row(
                f"{point['temp_c']:g}",
                f"{point['duty_percent']:g}",
                key=f"point-{index}",
            )
        if points:
            self._selected_index = min(self._selected_index, len(points) - 1)
            table.move_cursor(row=self._selected_index)
        if points:
            header_text = Text.assemble(
                (" CURVE ", "bold reverse"),
                ("  ", ""),
                (f"{len(points)} points", "bold"),
                ("  temp -> duty   enter edits   a add   d delete   +/- adjust", "dim"),
            )
        else:
            header_text = Text.assemble(
                (" CURVE ", "bold reverse"),
                ("  ", ""),
                ("no curve points — press a to add or m to switch fixed mode", "bold yellow"),
            )
        self.query_one("#curve-header", Static).update(header_text)

    @work(thread=True, exclusive=True, group="poll")
    def refresh_data(self) -> None:
        if not self._refresh_lock.acquire(blocking=False):
            return
        try:
            try:
                status = self.client.status()
                config = self.client.config()
            except FanError as error:
                self.call_from_thread(self._show_error, str(error))
                return
            self.call_from_thread(self.apply_snapshot, status, config)
        finally:
            self._refresh_lock.release()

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
            f"{label}: applied",
            severity="information",
        )
        self.call_from_thread(self.refresh_data)

    def _points(self) -> list[dict]:
        return curve_points(self.config)

    def _selected_point(self, points: list[dict]) -> tuple[int, dict]:
        if not points:
            return -1, {"temp_c": 40.0, "duty_percent": 40.0}
        index = max(0, min(self._selected_index, len(points) - 1))
        return index, points[index]

    def on_data_table_row_highlighted(
        self,
        event: DataTable.RowHighlighted,
    ) -> None:
        if event.data_table.id == "curve-table":
            self._selected_index = event.cursor_row

    def on_data_table_row_selected(
        self,
        event: DataTable.RowSelected,
    ) -> None:
        if event.data_table.id == "curve-table":
            self._selected_index = event.cursor_row
            self.action_edit()

    def action_toggle_mode(self) -> None:
        current = str(self.config.get("mode") or "curve")
        target = "fixed" if current == "curve" else "curve"
        fixed = float(self.config.get("fixed_duty_percent") or 40.0)
        self.run_control(
            f"set {target} mode",
            lambda: self.client.set_mode(
                target,
                fixed if target == "fixed" else None,
            ),
        )

    def action_edit(self) -> None:
        if not self.config:
            self.notify("waiting for fan config", severity="warning")
            return
        mode = str(self.config.get("mode") or "curve")
        if mode == "fixed":
            fixed = float(self.config.get("fixed_duty_percent") or 40.0)
            self.push_screen(FixedForm(fixed), self._apply_fixed)
            return
        points = self._points()
        index, point = self._selected_point(points)
        self.push_screen(
            PointForm(point, "edit curve point"),
            lambda result: self._apply_point(index, points, result),
        )

    def _apply_fixed(self, result: dict | None) -> None:
        if not result:
            return
        self.run_control(
            "set fixed speed",
            lambda: self.client.set_mode(
                "fixed",
                float(result["fixed_duty_percent"]),
            ),
        )

    def _apply_point(
        self,
        index: int,
        points: list[dict],
        result: dict | None,
    ) -> None:
        if not result:
            return
        updated = [dict(point) for point in points]
        if 0 <= index < len(updated):
            updated[index] = result
        else:
            updated.append(result)
        temps = [float(point["temp_c"]) for point in updated]
        if len(set(temps)) != len(temps):
            self.notify("duplicate curve temperature", severity="error")
            return
        updated.sort(key=lambda point: point["temp_c"])
        self.run_control(
            "update curve",
            lambda: self.client.update_curve({"curve": updated}),
        )

    def action_add_point(self) -> None:
        points = self._points()
        index, point = self._selected_point(points)
        default = {
            "temp_c": float(point["temp_c"]) + 5.0,
            "duty_percent": float(point["duty_percent"]),
        }
        self.push_screen(
            PointForm(default, "add curve point"),
            lambda result: self._apply_point(len(points), points, result),
        )

    def action_delete_point(self) -> None:
        points = self._points()
        if len(points) <= 2:
            self.notify("curve needs at least two points", severity="warning")
            return
        index, _point = self._selected_point(points)
        remaining = [
            point for position, point in enumerate(points)
            if position != index
        ]
        self.run_control(
            "delete curve point",
            lambda: self.client.update_curve({"curve": remaining}),
        )

    def _adjust(self, delta: float) -> None:
        if not self.config:
            return
        if str(self.config.get("mode") or "curve") == "fixed":
            current = float(self.config.get("fixed_duty_percent") or 40.0)
            duty = max(0.0, min(100.0, current + delta))
            self.run_control(
                "adjust fixed speed",
                lambda: self.client.set_mode("fixed", duty),
            )
            return
        points = self._points()
        index, point = self._selected_point(points)
        if index < 0:
            return
        updated = [dict(item) for item in points]
        updated[index]["duty_percent"] = max(
            0.0,
            min(100.0, float(updated[index]["duty_percent"]) + delta),
        )
        self.run_control(
            "adjust curve duty",
            lambda: self.client.update_curve({"curve": updated}),
        )

    def action_increase(self) -> None:
        self._adjust(5.0)

    def action_decrease(self) -> None:
        self._adjust(-5.0)

    def action_edit_settings(self) -> None:
        if not self.config:
            self.notify("waiting for fan config", severity="warning")
            return
        self.push_screen(SettingsForm(self.config), self._apply_settings)

    def _apply_settings(self, result: dict | None) -> None:
        if not result:
            return
        self.run_control(
            "update limits",
            lambda: self.client.update_config(result),
        )

    def action_reset_settings(self) -> None:
        self.push_screen(
            ConfirmScreen("Reset fan curve, mode and limits to defaults?"),
            lambda confirmed: self.run_control(
                "reset settings",
                self.client.reset,
            ) if confirmed else None,
        )

    def focus_default(self) -> None:
        try:
            self.query_one("#curve-table", DataTable).focus()
        except Exception:
            super().focus_default()

    def refresh_active(self) -> None:
        self.refresh_data()

    def action_refresh(self) -> None:
        self.refresh_data()

    def action_help(self) -> None:
        self.push_screen(HelpScreen(
            "fantop",
            "m                    toggle curve / fixed mode\n"
            "e / enter            edit selected curve point or fixed speed\n"
            "a                    add curve point\n"
            "d                    delete selected curve point\n"
            "+ / -                adjust fixed speed or selected point duty\n"
            "h                    edit hysteresis, off-below, min/ramp/critical\n"
            "x                    reset runtime settings to defaults\n"
            "r                    refresh now\n"
            "?                    this help\n"
            "q                    quit\n",
        ))


class FantopApp(SinglePaneApp):
    TITLE = "fantop"

    def __init__(
        self,
        client: FanClient,
        refresh_seconds: float = 2.0,
    ):
        super().__init__(
            FantopPane(client, refresh_seconds=refresh_seconds),
            title="fantop",
        )


def main() -> None:
    parser = argparse.ArgumentParser(prog="fantop")
    parser.add_argument("--url", default=DEFAULT_URL)
    parser.add_argument("--token", default=os.getenv("FAN_CONTROL_TOKEN", ""))
    parser.add_argument("--refresh", type=float, default=2.0)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    client = FanClient(args.url, token=args.token)
    if args.once:
        print(json.dumps({"status": client.status(), "config": client.config()}, ensure_ascii=False, indent=2))
        return
    FantopApp(client, refresh_seconds=args.refresh).run()


if __name__ == "__main__":
    main()
