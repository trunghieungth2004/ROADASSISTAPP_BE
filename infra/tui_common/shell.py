from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.screen import ModalScreen, Screen
from textual.widgets import Static

from .theme import APP_THEME, BASE_CSS

BADGE_STYLES = {
    "OK": "bold green",
    "WARN": "bold yellow",
    "STALE": "bold yellow",
    "ERR": "bold red",
    "?": "dim",
}

BADGE_LABELS = {
    "OK": "●",
    "WARN": "▲",
    "STALE": "▲",
    "ERR": "✕",
    "?": "…",
}


class TabButton(Static):
    can_focus = False

    def __init__(self, tab_id, title, hint=""):
        super().__init__(id=f"tab-{tab_id}")
        self.tab_id = tab_id
        self.tab_title = title
        self.tab_hint = hint

    def on_click(self, event) -> None:
        try:
            event.stop()
        except Exception:
            pass
        switch = getattr(self.app, "switch_tab", None)
        if switch is not None:
            switch(self.tab_id)

    def render(self) -> Text:
        active = getattr(self.app, "active_tab", "") == self.tab_id
        badges = getattr(self.app, "tab_badges", {})
        badge = badges.get(self.tab_id, "?")
        label = (
            f"{self.tab_hint} {self.tab_title}"
            if self.tab_hint else self.tab_title
        )
        label_style = "bold reverse" if active else ""
        parts = [(f" {label} ", label_style)]
        if badge:
            badge_label = BADGE_LABELS.get(badge, badge)
            parts.append((f" {badge_label} ", BADGE_STYLES.get(badge, "dim")))
        return Text.assemble(*parts)


class MasterHintBar(Static):
    def update_for(self, pane) -> None:
        try:
            width = self.app.size.width
        except Exception:
            width = 120
        if width < 48:
            global_hint = "Ctrl+1-4 tabs  q quit"
        else:
            global_hint = "Ctrl+1-4 tabs  Ctrl+←/→ cycle  q quit"
        hints = str(getattr(pane, "hints", "") or "") if pane is not None else ""
        if hints and width >= 100:
            text = f"{global_hint}  |  {hints}"
        elif hints and width >= 72:
            text = f"{global_hint}  |  ? help"
        else:
            text = global_hint
        self.update(Text(text, style="dim"))


class MasterTabBar(Horizontal):
    can_focus = False

    def __init__(self, tabs, hints=None):
        super().__init__()
        self.tabs = tabs
        self.hints = hints or {}

    def compose(self) -> ComposeResult:
        for tab_id, title in self.tabs:
            yield TabButton(tab_id, title, self.hints.get(tab_id, ""))

    def refresh_tabs(self) -> None:
        try:
            for button in self.query(TabButton):
                button.refresh()
        except Exception:
            pass


class ServiceScreen(Screen):
    def __init__(self, pane, tabs, hints=None):
        super().__init__(name=pane.tab_id)
        self.pane = pane
        self.tabs = tabs
        self.hints = hints or {}

    def compose(self) -> ComposeResult:
        yield MasterTabBar(self.tabs, self.hints)
        yield self.pane
        yield MasterHintBar(id="master-hints")


class MasterShellApp(App):
    CSS = BASE_CSS + """
    ServicePane {
        width: 1fr;
        height: 1fr;
    }
    #master-hints {
        height: 1;
        padding: 0 1;
        background: $panel;
    }
    MasterTabBar {
        height: 1;
        width: 100%;
        background: $panel;
    }
    TabButton {
        width: auto;
        height: 1;
        padding: 0;
    }
    #boot {
        height: 1fr;
    }
    """
    BINDINGS = [
        Binding("q", "quit", "Quit"),
    ]

    def __init__(self, panes, *, title="roadassist-top"):
        super().__init__()
        self.register_theme(APP_THEME)
        self.theme = APP_THEME.name
        self.TITLE = title
        self.panes_by_id = {}
        self.tab_order = []
        self.tab_titles = {}
        self.tab_badges = {}
        self.active_tab = ""
        for pane in panes:
            self.panes_by_id[pane.tab_id] = pane
            self.tab_order.append(pane.tab_id)
            self.tab_titles[pane.tab_id] = pane.tab_title
            self.tab_badges[pane.tab_id] = "?"
        self._tabs = [
            (tab_id, self.tab_titles[tab_id])
            for tab_id in self.tab_order
        ]
        self._tab_hints = {
            tab_id: str(index + 1)
            for index, tab_id in enumerate(self.tab_order)
        }
        self._service_screens = []
        for tab_id in self.tab_order:
            pane = self.panes_by_id[tab_id]
            screen = ServiceScreen(pane, self._tabs, self._tab_hints)
            self._service_screens.append(screen)
            self.install_screen(screen, tab_id)
        if self.tab_order:
            self.active_tab = self.tab_order[0]

    def compose(self) -> ComposeResult:
        yield Static("", id="boot")

    def on_mount(self) -> None:
        if not self.tab_order:
            return
        self.push_screen(self.active_tab)
        self.call_after_refresh(
            lambda: self._activate_tab(self.active_tab),
        )

    def switch_tab(self, tab_id) -> None:
        if tab_id not in self.panes_by_id or tab_id == self.active_tab:
            return
        if isinstance(self.screen, ModalScreen):
            return
        old = self.active_tab
        try:
            self.panes_by_id[old].set_active(False)
        except Exception:
            pass
        self.active_tab = tab_id
        try:
            self.switch_screen(tab_id)
        except Exception:
            return
        self.call_after_refresh(lambda: self._activate_tab(tab_id))

    def _activate_tab(self, tab_id) -> None:
        pane = self.panes_by_id.get(tab_id)
        if pane is None:
            return
        try:
            pane.set_active(True)
        except Exception:
            pass
        self._refresh_chrome()
        try:
            pane.ensure_focus()
        except Exception:
            pass
        try:
            pane.call_after_refresh(pane.ensure_focus)
        except Exception:
            pass

    def _refresh_chrome(self) -> None:
        pane = self.panes_by_id.get(self.active_tab)
        try:
            screen = self.screen
        except Exception:
            return
        if isinstance(screen, ModalScreen):
            return
        try:
            screen.query_one(MasterHintBar).update_for(pane)
        except Exception:
            pass
        try:
            screen.query_one(MasterTabBar).refresh_tabs()
        except Exception:
            pass

    def set_tab_badge(self, tab_id, badge) -> None:
        if tab_id not in self.tab_badges:
            return
        self.tab_badges[tab_id] = badge
        for screen in self._service_screens:
            try:
                screen.query_one(MasterTabBar).refresh_tabs()
            except Exception:
                pass
        self._refresh_chrome()

    def action_previous_tab(self) -> None:
        if not self.tab_order or isinstance(self.screen, ModalScreen):
            return
        index = self.tab_order.index(self.active_tab)
        self.switch_tab(self.tab_order[(index - 1) % len(self.tab_order)])

    def action_next_tab(self) -> None:
        if not self.tab_order or isinstance(self.screen, ModalScreen):
            return
        index = self.tab_order.index(self.active_tab)
        self.switch_tab(self.tab_order[(index + 1) % len(self.tab_order)])

    def action_quit(self) -> None:
        if isinstance(self.screen, ModalScreen):
            return
        self.exit()
