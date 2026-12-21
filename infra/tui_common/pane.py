from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.widgets import Footer

from .theme import APP_THEME, BASE_CSS


class ServicePane(Vertical):
    tab_id = "pane"
    tab_title = "Pane"
    hints = ""
    can_focus = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._pane_active = True
        self._pane_timers = []
        self._pane_badge = "?"
        self._last_focus_id = None

    def set_interval(self, interval, callback=None, *args, **kwargs):
        timer = super().set_interval(interval, callback, *args, **kwargs)
        self._pane_timers.append(timer)
        return timer

    def call_from_thread(self, callback, *args, **kwargs):
        if not getattr(self, "_pane_active", True):
            return None
        try:
            return self.app.call_from_thread(callback, *args, **kwargs)
        except Exception:
            return None

    def push_screen(self, screen, callback=None, wait_for_result=False):
        try:
            return self.app.push_screen(
                screen,
                callback=callback,
                wait_for_dismiss=wait_for_result,
            )
        except TypeError:
            try:
                return self.app.push_screen(
                    screen,
                    callback=callback,
                    wait_for_result=wait_for_result,
                )
            except Exception:
                return None
        except Exception:
            return None

    def pop_screen(self):
        try:
            return self.app.pop_screen()
        except Exception:
            return None

    def call_after_refresh(self, callback, *args, **kwargs):
        try:
            return self.app.call_after_refresh(callback, *args, **kwargs)
        except Exception:
            return None

    def report_status(self, badge):
        self._pane_badge = badge
        try:
            self.app.set_tab_badge(self.tab_id, badge)
        except Exception:
            pass

    def _owns_widget(self, widget):
        if widget is None:
            return False
        if widget is self:
            return True
        try:
            return any(node is self for node in widget.ancestors)
        except Exception:
            return False

    def set_active(self, active):
        was_active = getattr(self, "_pane_active", True)
        if not active:
            try:
                focused = self.screen.focused if self.screen is not None else None
                if focused is not None and focused is not self and self._owns_widget(focused):
                    widget_id = getattr(focused, "id", None)
                    if widget_id:
                        self._last_focus_id = widget_id
            except Exception:
                pass
        self._pane_active = active
        for timer in getattr(self, "_pane_timers", []):
            try:
                if active:
                    timer.resume()
                else:
                    timer.pause()
            except Exception:
                pass
        if active and not was_active:
            self.refresh_active()
        if active:
            self.call_after_refresh(self.ensure_focus)

    def focus_default(self):
        self.focus()

    def ensure_focus(self):
        try:
            if self.screen is None:
                return
            focused = self.screen.focused
            if focused is not None and focused is not self:
                if any(node is self for node in focused.ancestors):
                    return
            saved = getattr(self, "_last_focus_id", None)
            if saved:
                try:
                    target = self.query_one(f"#{saved}")
                    if getattr(target, "can_focus", False):
                        target.focus()
                        return
                except Exception:
                    pass
            self.focus_default()
        except Exception:
            pass

    def refresh_active(self):
        return None


class SinglePaneApp(App):
    CSS = BASE_CSS + """
    ServicePane {
        width: 1fr;
        height: 1fr;
    }
    """
    BINDINGS = [
        Binding("q", "quit", "Quit"),
    ]

    def __init__(self, pane, *, title=""):
        super().__init__()
        self.pane = pane
        if title:
            self.TITLE = title
        self.register_theme(APP_THEME)
        self.theme = APP_THEME.name

    def compose(self) -> ComposeResult:
        yield self.pane
        yield Footer()

    def on_mount(self) -> None:
        self.call_after_refresh(self._focus_pane)

    def _focus_pane(self):
        try:
            self.pane.ensure_focus()
        except Exception:
            pass

    def action_quit(self) -> None:
        self.exit()

    def __getattr__(self, name):
        if not name.startswith("_"):
            pane = self.__dict__.get("pane")
            if pane is not None:
                try:
                    return getattr(pane, name)
                except AttributeError:
                    pass
        raise AttributeError(name)

    def __setattr__(self, name, value):
        if not name.startswith("_") and "pane" in self.__dict__:
            pane = self.__dict__["pane"]
            if not hasattr(type(self), name) and hasattr(pane, name):
                setattr(pane, name, value)
                return
        super().__setattr__(name, value)
