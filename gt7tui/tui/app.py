from __future__ import annotations

import time

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.widgets import Footer, Static, TabbedContent, TabPane

from ..config import AppConfig
from ..core.demo import DemoSource
from ..core.receiver import LiveReceiver
from ..core.replay import ReplaySource
from ..core.state import StateStore
from .widgets.dashboard import DashboardPane
from .widgets.detail import DetailPane
from .widgets.status import StatusBar
from .widgets.tyres import TyresPane


class GT7App(App):
    TITLE = "gt7tui"
    CSS = """
    Screen {
        layout: vertical;
        background: black;
        color: white;
    }
    /* Stream/always-on: no tab bar, no footer; the status line stays so
       RECV/STALE/DEMO is always visible to viewers. */
    .stream Footer {
        display: none;
    }
    .stream Tabs {
        display: none;
    }
    #status {
        height: 1;
        dock: top;
        background: $panel;
    }
    #main-tabs {
        height: 1fr;
    }
    #help-panel {
        dock: bottom;
        height: auto;
        background: $panel;
        border: round $primary;
        padding: 0 1;
    }
    #dashboard-root, #tyres-root, #detail-root {
        height: 1fr;
        overflow-y: auto;
    }
    /* Overview: everything on one screen. Pedals/intervention/drive/
       electric is the biggest panel; bars scale to the terminal. */
    #block-reference {
        height: 3;
    }
    #block-waiting {
        height: 1fr;
        display: none;
    }
    #dash-cols {
        height: 1fr;
        layout: horizontal;
    }
    .tiny #dash-cols {
        layout: vertical;
        height: auto;
    }
    .dash-col {
        height: 1fr;
        width: 1fr;
    }
    .tiny .dash-col {
        height: auto;
    }
    #block-tyres {
        height: 3fr;
    }
    #block-dynamics {
        height: 2fr;
    }
    #block-drive {
        height: 3fr;
    }
    #block-powertrain {
        height: 2fr;
    }
    .tiny #block-tyres, .tiny #block-dynamics,
    .tiny #block-drive, .tiny #block-powertrain {
        height: auto;
    }
    TyresPane Horizontal {
        height: auto;
        layout: horizontal;
    }
    TyresPane Horizontal > Static {
        width: 1fr;
        height: auto;
    }
    .tiny TyresPane Horizontal {
        layout: vertical;
    }
    DetailPane {
        layout: vertical;
    }
    DetailPane > Vertical {
        height: 1fr;
    }
    DetailPane > Vertical > Horizontal {
        height: 1fr;
    }
    .tiny DetailPane > Vertical > Horizontal {
        layout: vertical;
        height: auto;
    }
    DetailPane Static {
        height: auto;
        width: auto;
    }
    DetailPane .detail-session {
        width: 3fr;
    }
    DetailPane .detail-gearing {
        width: 2fr;
        height: 1fr;
        overflow-y: auto;
    }
    DetailPane .detail-dynamics {
        width: 2fr;
    }
    DetailPane #flags-panel {
        width: 1.5fr;
        height: 1fr;
        overflow-y: auto;
    }
    DetailPane #dynamics-panel {
        height: 1fr;
        overflow-y: auto;
    }
    DetailPane > Vertical > Horizontal.top-row {
        height: 1fr;
    }
    DetailPane > Vertical > Horizontal.bottom-row {
        height: 2fr;
    }
    """

    BINDINGS = [
        Binding("q", "quit", "Quit"),
        Binding("r", "reconnect", "Reconnect"),
        Binding("1", "tab_dashboard", "Overview"),
        Binding("2", "tab_tyres", "Tyres"),
        Binding("3", "tab_detail", "Detail"),
        Binding("?", "help_panel", "Help"),
        Binding("escape", "help_close", "Close help", show=False),
    ]

    def __init__(self, config: AppConfig) -> None:
        super().__init__()
        self.config = config
        self.store = StateStore()
        self.receiver: LiveReceiver | None = None
        self.demo: DemoSource | None = None
        self.replay: ReplaySource | None = None
        self.status_bar: StatusBar | None = None
        self.dashboard: DashboardPane | None = None
        self.tyres: TyresPane | None = None
        self.detail: DetailPane | None = None
        self._help_visible = False
        self._help_widget: Static | None = None
        self._layout = ""
        self._last_rendered_packet = -2
        self._last_render_mono = 0.0

    def compose(self) -> ComposeResult:
        self.status_bar = StatusBar(id="status")
        yield self.status_bar
        show = self.config.show or {}
        if self.config.stream:
            show = {"dashboard": True, "tyres": False, "detail": False}
        panes = []
        if show.get("dashboard", True):
            panes.append("tab-dashboard")
        if show.get("tyres", True):
            panes.append("tab-tyres")
        if show.get("detail", True):
            panes.append("tab-detail")
        if not panes:
            panes = ["tab-dashboard"]
        with TabbedContent(id="main-tabs", initial=panes[0]):
            if "tab-dashboard" in panes:
                with TabPane("Overview", id="tab-dashboard"):
                    self.dashboard = DashboardPane(self.config, id="dashboard-root")
                    yield self.dashboard
            if "tab-tyres" in panes:
                with TabPane("Tyres", id="tab-tyres"):
                    self.tyres = TyresPane(self.config, id="tyres-root")
                    yield self.tyres
            if "tab-detail" in panes:
                with TabPane("Detail", id="tab-detail"):
                    self.detail = DetailPane(self.config, id="detail-root")
                    yield self.detail
        self._help_widget = Static("", id="help-panel")
        self._help_widget.display = False
        yield self._help_widget
        yield Footer()

    def on_mount(self) -> None:
        if self.config.stream:
            self.screen.add_class("stream")
        self.title = "gt7tui"
        sub = f"mode={self.config.mode}"
        if self.config.record_path:
            sub += f" rec={self.config.record_path}"
        self.sub_title = sub
        self._apply_layout_mode()
        if self.config.overlay_port:
            from ..overlay import start_overlay
            start_overlay(self.store, self.config.overlay_port)
            self.sub_title += f" overlay=:{self.config.overlay_port}"
        self._start_source()
        hz = max(1.0, float(self.config.refresh_hz))
        self.set_interval(1.0 / hz, self._tick)

    def _start_source(self) -> None:
        self._stop_source()
        if self.config.mode == "demo":
            self.demo = DemoSource(self.store, refresh_hz=self.config.refresh_hz)
            self.demo.start()
        elif self.config.mode == "replay":
            if not self.config.replay_path:
                self.store.mark_waiting("missing replay file")
                return
            self.replay = ReplaySource(self.config.replay_path, self.store, speed=self.config.replay_speed)
            self.replay.start()
        else:
            if not self.config.ps_ip:
                self.store.mark_waiting("missing PS4 IP")
                return
            self.receiver = LiveReceiver(
                ps_ip=self.config.ps_ip,
                bind=self.config.bind,
                recv_port=self.config.recv_port,
                send_port=self.config.send_port,
                timeout=self.config.timeout,
                heartbeat_interval_packets=self.config.heartbeat_interval_packets,
                store=self.store,
                record_path=self.config.record_path,
                heartbeat=self.config.heartbeat,
            )
            self.receiver.start()

    def _stop_source(self) -> None:
        if self.receiver:
            self.receiver.stop()
            self.receiver = None
        if self.demo:
            self.demo.stop()
            self.demo = None
        if self.replay:
            self.replay.stop()
            self.replay = None

    def _layout_mode(self) -> str:
        # Width alone decides the column shape; a short terminal scrolls the
        # overview instead of also shrinking every gauge.
        w = self.size.width
        if w < 110:
            return "tiny"
        if w < 130:
            return "compact"
        if w < 180:
            return "wide"
        return "ultra"

    def _apply_layout_mode(self) -> str:
        mode = self._layout_mode()
        if mode != self._layout:
            self._layout = mode
            for name in ("tiny", "compact", "wide", "ultra"):
                self.screen.set_class(mode == name, name)
        return mode

    def on_resize(self, event) -> None:
        self._apply_layout_mode()

    def _tick(self) -> None:
        layout = self._apply_layout_mode()
        snap = self.store.snapshot()
        now = time.monotonic()
        if (snap.last_packet_id == self._last_rendered_packet
                and now - self._last_render_mono < 1.0):
            return
        self._last_rendered_packet = snap.last_packet_id
        self._last_render_mono = now
        if self.status_bar:
            self.status_bar.update_view(snap, self.config)
        # Only the visible pane is rebuilt; hidden panes catch up on switch.
        active = None
        tabs = self.query("#main-tabs")
        if tabs:
            active = tabs.first(TabbedContent).active
        if active == "tab-dashboard" and self.dashboard:
            self.dashboard.update_view(snap, self.config, layout=layout)
        elif active == "tab-tyres" and self.tyres:
            self.tyres.update_view(snap, self.config)
        elif active == "tab-detail" and self.detail:
            self.detail.update_view(snap, self.config)

    def on_unmount(self) -> None:
        self._stop_source()

    def action_reconnect(self) -> None:
        if self.config.mode == "live":
            self.store.mark_waiting("reconnecting")
            self._start_source()

    def _switch_tab(self, tab_id: str) -> None:
        tabs = self.query("#main-tabs")
        if not tabs:
            return
        content = tabs.first(TabbedContent)
        if content.query(f"#{tab_id}"):
            content.active = tab_id
            self._tick()

    def action_tab_dashboard(self) -> None:
        self._switch_tab("tab-dashboard")

    def action_tab_tyres(self) -> None:
        self._switch_tab("tab-tyres")

    def action_tab_detail(self) -> None:
        self._switch_tab("tab-detail")

    def action_help_panel(self) -> None:
        if not self._help_widget:
            return
        self._help_visible = not self._help_visible
        if self._help_visible:
            self._help_widget.update(
                "[b]Keys[/b]  q: quit  r: reconnect(live)  1: Overview  2: Tyres  3: Detail  ?: help  Esc: close\n"
                "[b]Overview[/b] hidden-in-game values as thick bars with numbers; "
                "pedals/intervention/drive/electric is the biggest panel.\n"
                "[b]Stream[/b] --stream: overview only, no tabs/footer; stale feeds dim with STALE age.\n"
                "[b]Modes[/b] --live <PS4_IP> [--record file]  --replay <file> [--speed N]  --demo\n"
                "[b]Config[/b] ./gt7tui.json (fixed path, optional)   [b]Ports[/b] recv 33740 / send 33739"
            )
            self._help_widget.display = True
        else:
            self._help_widget.display = False

    def action_help_close(self) -> None:
        if self._help_widget and self._help_visible:
            self._help_visible = False
            self._help_widget.display = False


def run_app(config: AppConfig) -> None:
    app = GT7App(config)
    app.run()
