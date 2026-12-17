from textual.theme import Theme

APP_THEME = Theme(
    name="roadassist-blue",
    primary="#2563eb",
    secondary="#0ea5e9",
    accent="#38bdf8",
    warning="#f59e0b",
    error="#ef4444",
    success="#22c55e",
    foreground="#e2e8f0",
    background="#0b1220",
    surface="#111a2e",
    panel="#162033",
    dark=True,
    variables={
        "text-muted": "#94a3b8",
        "panel-lighten-1": "#1d2940",
        "primary-lighten-1": "#3b82f6",
    },
)

BASE_CSS = """
Screen {
    layout: vertical;
    background: $background;
    color: $foreground;
}
#header {
    height: auto;
    min-height: 1;
    padding: 0 1;
    background: $panel;
}
#overview, #providers {
    height: auto;
    min-height: 2;
    padding: 0 1;
    background: $panel;
}
.resource-grid, #resources {
    height: auto;
    min-height: 5;
    layout: horizontal;
    margin: 1 1 0 1;
    border: round $panel;
    background: $panel;
}
#resources .resource-card {
    padding: 0 1;
}
.resource-grid.stacked {
    layout: vertical;
}
.resource-grid.stacked .resource-card,
#resources.stacked .resource-card {
    width: 100%;
}
#resources.stacked {
    layout: vertical;
}
.resource-card, #host-resources, #radio-resources, #coral-resources, #route-resources {
    width: 1fr;
    height: auto;
    padding: 0 1;
}
#radio-resources, #coral-resources, #route-resources {
    border-left: solid $accent;
}
.resource-grid.stacked #radio-resources,
.resource-grid.stacked #coral-resources,
.resource-grid.stacked #route-resources {
    border-left: none;
    border-top: solid $accent;
}
.dialog-content {
    height: auto;
}
#resources.local #coral-resources {
    display: none;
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
DataTable {
    height: 1fr;
    background: $surface;
}
DataTable > .datatable--header {
    background: $panel;
    color: $text-muted;
    text-style: bold;
}
Footer {
    background: $panel;
}
.dialog-screen {
    align: center middle;
    background: $background 70%;
}
.dialog {
    width: 90%;
    height: 90%;
    border: solid $accent;
    background: $surface;
    padding: 1 2;
}
.dialog-header {
    height: auto;
}
.dialog-body {
    height: 1fr;
    border: solid $primary;
    padding: 0 1;
    margin-top: 1;
}
.dialog-hint {
    height: 1;
    color: $text-muted;
}
.confirm-screen {
    align: center middle;
    background: $background 70%;
}
.confirm-dialog {
    width: 64;
    height: auto;
    border: solid $warning;
    background: $surface;
    padding: 1 2;
}
.confirm-buttons {
    height: auto;
    align: center middle;
    margin-top: 1;
}
"""
