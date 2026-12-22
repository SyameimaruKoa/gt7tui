from __future__ import annotations

import time

from rich.text import Text
from textual.widgets import Static

from ...config import AppConfig
from ...core.state import RuntimeState

# Telemetry arrives at ~60 Hz live; anything older than this is not "receiving",
# however generous the socket timeout is.
STALE_AFTER_S = 2.5


class StatusBar(Static):
    def render_text(self, snap: RuntimeState, cfg: AppConfig) -> Text:
        now = time.time()
        age = (now - snap.last_packet_time) if snap.last_packet_time > 0 else None
        if snap.connected and age is not None and age < STALE_AFTER_S:
            status = "DEMO" if cfg.mode == "demo" else "RECV"
            style = cfg.colors.get("status", {}).get("ok", "green")
        elif snap.frame is not None and age is not None:
            status, style = "STALE", cfg.colors.get("status", {}).get("error", "red")
        elif snap.last_error and not snap.waiting:
            status, style = "ERROR", cfg.colors.get("status", {}).get("error", "red")
        else:
            status, style = "WAIT", cfg.colors.get("status", {}).get("waiting", "yellow")

        t = Text()
        lamp = "●" if status in ("RECV", "DEMO") else "◐" if status == "WAIT" else "◉"
        t.append(f" {lamp} {status} ", style=f"bold white on {style}")
        t.append(f" {snap.source}", style="bold cyan")
        if cfg.ps_ip:
            t.append(f" {cfg.ps_ip}", style="grey70")
        if cfg.record_path:
            t.append("  ●REC", style="bold red")
            t.append(f" {cfg.record_path}", style="grey70")
        if age is not None:
            age_style = "green" if age < STALE_AFTER_S else "red"
            t.append(f"  age {age:.2f}s", style=age_style)
        if snap.packets_dropped > 0:
            t.append(f"  DROP {snap.packets_dropped}", style="red")
        if snap.last_error and snap.last_error not in ("waiting for packets", "timeout", "reconnecting"):
            t.append(f"  err: {snap.last_error.replace(chr(10), ' ')[:60]}", style="red")
        return t

    def update_view(self, snap: RuntimeState, cfg: AppConfig) -> None:
        self.update(self.render_text(snap, cfg))
