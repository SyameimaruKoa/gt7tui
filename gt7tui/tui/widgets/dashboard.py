from __future__ import annotations

import math
import time

from rich import box
from rich.console import Group
from rich.panel import Panel
from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, ScrollableContainer, Vertical
from textual.widgets import Static

from ...config import AppConfig
from ...core.decoder import (
    FLAG8E_BITS,
    FLAG8F_BITS,
    TelemetryFrame,
    drivetrain_layout,
    flag_names,
    induction_state,
    tyre_roles,
)
from ...core.state import RuntimeState

# Thick block bars: full blocks for the filled part, light shade for the
# track, eighth-blocks for the fractional edge so motion stays smooth.
_PARTIAL = " ▏▎▍▌▋▊▉"


def _panel(*args, **kwargs):
    kwargs.setdefault("box", box.SQUARE)
    return Panel(*args, **kwargs)


def _stale_panel(lines, title: str, border_style: str,
                 stale_age: float | None):
    """Always-on/stream safety: old values must never look live. When the
    feed stops, panels dim and the title carries the age."""
    if stale_age is None:
        return _panel(Group(*lines), title=title, border_style=border_style)
    return _panel(Group(*lines), title=f"{title} — STALE {stale_age:.0f}s",
                  border_style="bold red", style="dim")


def _fmt_lap(ms: int) -> str:
    if ms is None or ms < 0:
        return "--:--.---"
    s = ms / 1000.0
    m = int(s // 60)
    sec = s - m * 60
    return f"{m}:{sec:06.3f}"


def _fmt_lap_s(seconds: float) -> str:
    if seconds <= 0:
        return "--:--.---"
    m = int(seconds // 60)
    sec = seconds - m * 60
    return f"{m}:{sec:06.3f}"


def _gear_text(gear: int) -> str:
    if gear == 0:
        return "R"
    if gear == 15:
        return "N"
    if 1 <= gear <= 10:
        return str(gear)
    return "?"


def _clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def _hbar(value: float, lo: float, hi: float, width: int,
          style: str = "cyan",
          zones: list[tuple[float, str]] | None = None) -> Text:
    """Thick horizontal bar. zones: [(upper_value, style), ...] colour the
    filled part by the value range each cell falls in (temperature bands,
    danger ranges), so the band is visible before the value reaches it.
    Cells are coalesced into same-style runs: per-cell Text.append was
    the dominant CPU cost at 20 Hz on the streaming machine."""
    width = max(4, width)
    ratio = _clamp((value - lo) / max(1e-9, hi - lo), 0.0, 1.0)
    filled = ratio * width
    full = int(filled)
    frac = filled - full
    parts: list[tuple[str, str]] = []
    run_char = run_style = None
    run_len = 0
    for i in range(width):
        cell_value = lo + (i + 0.5) / width * (hi - lo)
        cell_style = style
        if zones:
            for upper, zone_style in zones:
                if cell_value <= upper:
                    cell_style = zone_style
                    break
            else:
                cell_style = zones[-1][1]
        if i < full:
            char = "█"
        elif i == full and frac > 0.06:
            char = _PARTIAL[min(7, int(frac * 8))]
            # Background fills the rest of the cell; without it the
            # fractional edge shows a black gap before the track.
            cell_style = f"{cell_style} on grey19"
        else:
            char, cell_style = " ", "on grey19"
        if char == run_char and cell_style == run_style:
            run_len += 1
        else:
            if run_len:
                parts.append((run_char * run_len, run_style))
            run_char, run_style, run_len = char, cell_style, 1
    if run_len:
        parts.append((run_char * run_len, run_style))
    return Text.assemble(*parts)


def _center_bar(value: float, limit: float, width: int = 21,
                color: str = "cyan", warn_at: float | None = None) -> Text:
    """Thick centre-zero bar: filled blocks grow from the middle."""
    width = max(7, width)
    if width % 2 == 0:
        width -= 1
    ratio = _clamp(value / max(1e-9, limit), -1.0, 1.0)
    mid = width // 2
    span = ratio * mid
    style = color
    if warn_at is not None and abs(value) >= warn_at:
        style = "bold red"
    parts: list[tuple[str, str]] = []
    run_char = run_style = None
    run_len = 0
    for i in range(width):
        offset = i - mid
        if i == mid:
            char, cell_style = "┼", "white"
        elif (0 < offset <= span) or (span <= offset < 0):
            char, cell_style = "█", style
        elif abs(offset - span) < 0.5 and abs(span) > 0.5:
            char, cell_style = ("▌" if span > 0 else "▐"), f"{style} on grey19"
        else:
            char, cell_style = " ", "on grey19"
        if char == run_char and cell_style == run_style:
            run_len += 1
        else:
            if run_len:
                parts.append((run_char * run_len, run_style))
            run_char, run_style, run_len = char, cell_style, 1
    if run_len:
        parts.append((run_char * run_len, run_style))
    return Text.assemble(*parts)


def _soft(value: float, knee: float = 40.0) -> float:
    """Soft-compress a raw value for bar display: near-linear below the
    knee, asymptotic above it. Sway/surge raw values reach +-177 on the
    Tomahawk X VGT while ordinary cars stay under +-35, so a fixed
    linear scale either saturates or barely moves."""
    import math
    return knee * math.tanh(value / knee)


def _engine_on(frame) -> bool:
    # Indirect: on series hybrids rpm is the motor side, while
    # engine_output / oil pressure drop to exactly 0 when the engine
    # stops (Qashqai / e:HEV captures, fuel-burn correlation 0.96+).
    return (not frame.is_ev and (
        (frame.engine_output or 0.0) > 0.05
        or frame.oil_pressure_bar > 2.0))


def _lamp(label: str, on: bool, color: str = "yellow") -> Text:
    """Fixed-width warning lamp: lit with a coloured background, dim when
    off, so the row never changes shape (stream/always-on friendly)."""
    if on:
        return Text(f" {label} ", style=f"bold black on {color}")
    return Text(f" {label} ", style="grey30")


def _flag(frame: TelemetryFrame, which: str, mask: int) -> bool:
    return bool((frame.flags_8e if which == "8e" else frame.flags_8f) & mask)


def _bar_line(label: str, bar: Text, value_text: str,
              label_style: str = "grey70", value_style: str = "white") -> Text:
    return Text.assemble((label, label_style), bar, (value_text, value_style))


def _pad_lines(lines: list[Text], target: int,
               width: int | None = None) -> list[Text]:
    if width is not None:
        for line in lines:
            if line.cell_len > width:
                line.truncate(width)
    if len(lines) > target:
        return lines[:target]
    return lines + [Text("")] * (target - len(lines))


def _temp_zones(cfg: AppConfig) -> list[tuple[float, str]]:
    th = cfg.thresholds.get("tyre_temp", {})
    colors = cfg.colors.get("tyre_temp", {})
    return [
        (float(th.get("cold", 60.0)), colors.get("cold", "cyan")),
        (float(th.get("optimal_min", 80.0)), colors.get("warm", "yellow")),
        (float(th.get("optimal_max", 100.0)), colors.get("optimal", "green")),
        (float(th.get("hot", 110.0)), colors.get("warm", "yellow")),
        (1e9, colors.get("hot", "red")),
    ]


def _temp_style(temp: float, cfg: AppConfig) -> str:
    for upper, style in _temp_zones(cfg):
        if temp <= upper:
            return style
    return "red"


def _slip_style(slip: float | None, cfg: AppConfig) -> str:
    if slip is None:
        return "grey50"
    warn = float(cfg.thresholds.get("slip", {}).get("warn_ratio", 1.10))
    colors = cfg.colors.get("slip", {})
    # Lock-up (slip well below 1) matters as much as wheelspin above it.
    if slip >= warn + 0.1 or slip <= 0.90:
        return colors.get("high", "red")
    if slip >= warn or slip <= 0.97:
        return colors.get("warn", "yellow")
    return colors.get("normal", "green")


def _avg_slip(frame: TelemetryFrame, keys: tuple[str, str]) -> float | None:
    vals = [
        frame.tyres[k].slip_ratio
        for k in keys
        if k in frame.tyres and frame.tyres[k].slip_ratio is not None
    ]
    return sum(vals) / len(vals) if vals else None


class ReferenceBlock(Static):
    """One-line context strip: values the game HUD already shows."""

    def render_block(self, frame: TelemetryFrame | None, snap: RuntimeState,
                     cfg: AppConfig, compact: bool = False,
                     width: int = 200, height: int = 3,
                     stale_age: float | None = None):
        if not frame:
            text = Text("No telemetry — check PS4 IP, GT7 on track, UDP 33740/33739", style="bold yellow")
            return _panel(text, title="Reference", border_style="grey50")
        gear = _gear_text(frame.gear)
        sug = _gear_text(frame.suggested_gear) if 0 < frame.suggested_gear <= 10 else "-"
        lap = f"{frame.current_lap if frame.current_lap > 0 else '--'}/{frame.total_laps if frame.total_laps > 0 else '--'}"
        pos = f"{frame.position if frame.position > 0 else '--'}/{frame.total_positions if frame.total_positions > 0 else '--'}"
        t = Text()
        if stale_age is not None:
            t.append(f"■ STALE {stale_age:.1f}s — last values   ",
                     style="bold red")
        elif _flag(frame, "8e", 0x02):
            t.append("■ PAUSED   ", style="bold yellow")
        elif _flag(frame, "8e", 0x04):
            t.append("■ LOADING   ", style="bold yellow")
        t.append("Gear ", style="grey50")
        t.append(gear, style="bold white")
        if sug != "-" and frame.suggested_gear != frame.gear:
            t.append(f" (sug {sug})", style="yellow")
        t.append(f"   {frame.speed_kph:3.0f} km/h   {frame.rpm:5.0f} rpm", style="white")
        # RPM bar against the rev limiter: the one HUD value worth a bar,
        # because the shift point is not numeric in game.
        limit = frame.rev_limiter or frame.rev_warning or 8000
        warn = frame.rev_warning or int(limit * 0.92)
        bar_w = 36 if width >= 170 else 24 if width >= 140 else 14
        t.append("  ")
        t.append_text(_hbar(frame.rpm, 0, limit, bar_w,
                            zones=[(warn, "green"), (limit, "yellow"), (1e9, "red")]))
        t.append(f" shift {warn} ", style="grey50")
        if _flag(frame, "8e", 0x20) or frame.rpm >= limit:
            t.append_text(_lamp("LIMIT", True, "red"))
        elif frame.rpm >= warn:
            t.append_text(_lamp("SHIFT", True, "yellow"))
        else:
            t.append(" " * 7)  # SHIFT/LIMIT lamp slot, blank when off
        t.append(f"   Lap {lap}  Pos {pos}", style="grey70")
        if not compact and width >= 170:
            cur = snap.current_lap_time_s if frame.current_lap > 0 else 0.0
            t.append(f"   Cur {_fmt_lap_s(cur)}  Best {_fmt_lap(frame.best_lap_ms)}  Last {_fmt_lap(frame.last_lap_ms)}", style="grey70")
            if frame.best_lap_ms > 0 and cur > 0 and frame.current_lap > 1:
                delta = cur - frame.best_lap_ms / 1000.0
                style = "green" if delta < 0 else "red" if delta > 0 else "white"
                t.append(f"  Δ{delta:+.3f}s", style=f"bold {style}")
        if t.cell_len > width - 4:
            t.truncate(width - 4)
        return _panel(t, title="Reference (in game)",
                      border_style="bold red" if stale_age is not None else "grey50")


class TyresBlock(Static):
    """2x2 wheels, each with temperature / slip / suspension bars and
    LOCK / SPIN / HOT lamps (latched briefly for stream viewers)."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._lamp_seen: dict[str, float] = {}
        self._susp_car_id: int | None = None
        self._susp_base: dict[str, float] = {}
        self._susp_samples = 0

    def _latched(self, name: str, active: bool, now: float) -> bool:
        if active:
            self._lamp_seen[name] = now
            return True
        return now - self._lamp_seen.get(name, -1e9) < 1.0

    def render_block(self, frame: TelemetryFrame | None, snap: RuntimeState,
                     cfg: AppConfig, compact: bool = False,
                     width: int = 98, height: int = 24,
                     stale_age: float | None = None):
        title = "Tyres — temp / slip / suspension"
        inner_w = max(40, width - 4)
        inner_h = max(8, height - 2)
        if not frame or not frame.tyres:
            lines = _pad_lines([Text("No tyre data", style="dim")], inner_h, inner_w)
            return _panel(Group(*lines), title=title, border_style="blue")
        if self._susp_car_id != frame.car_id:
            self._susp_car_id = frame.car_id
            self._susp_base = {}
            self._susp_samples = 0
        if self._susp_samples < 120:
            self._susp_samples += 1
            for k, w in frame.tyres.items():
                prev = self._susp_base.get(k, w.suspension)
                self._susp_base[k] = prev + (w.suspension - prev) / self._susp_samples
        roles = tyre_roles(frame, snap.g_lateral, snap.g_longitudinal)
        cell_w = (inner_w - 3) // 2
        # label(5) + bar + value(11) must fit the cell
        bar_w = max(10, cell_w - 17)
        tall = inner_h >= 13

        def cell(key: str) -> list[Text]:
            w = frame.tyres.get(key)
            if not w:
                rows = 7 if inner_h >= 21 else 4 if tall else 3
                return [Text(f"{key}  no data", style="dim")] + [Text("")] * (rows - 1)
            slip = w.slip_ratio
            delta = w.speed_kph - frame.speed_kph
            susp_mm = (w.suspension - self._susp_base.get(key, w.suspension)) * 1000.0
            head = Text()
            head.append(f"{key} ", style="bold white")
            head.append(f"{roles.get(key, ''):<7}", style="grey70")
            if cell_w >= 44:
                head.append(f"Ø{w.diameter_m * 100:.0f}cm ", style="grey50")
            head.append(f"{w.speed_kph:5.1f}km/h ", style="grey70")
            now = time.monotonic()
            hot = float(cfg.thresholds.get("tyre_temp", {}).get("hot", 110.0))
            lock = slip is not None and slip <= 0.90 and frame.speed_kph > 20
            spin = slip is not None and slip >= 1.15 and frame.speed_kph > 20
            if self._latched(f"{key}LOCK", lock, now):
                head.append_text(_lamp("LOCK", True, "red"))
            if self._latched(f"{key}SPIN", spin, now):
                head.append_text(_lamp("SPIN", True, "orange3"))
            if w.temp_c >= hot:
                head.append_text(_lamp("HOT", True, "red"))
            temp_line = _bar_line(
                "temp ", _hbar(w.temp_c, 0, 220, bar_w, zones=_temp_zones(cfg)),
                f" {w.temp_c:4.0f}°C", value_style=f"bold {_temp_style(w.temp_c, cfg)}")
            if slip is None:
                slip_line = _bar_line("slip ", _center_bar(0, 0.3, bar_w, "grey50"),
                                      "  --  ", value_style="grey50")
            else:
                slip_line = _bar_line(
                    "slip ", _center_bar(slip - 1.0, 0.35, bar_w,
                                         _slip_style(slip, cfg), warn_at=0.10),
                    f" {slip:4.2f}", value_style=_slip_style(slip, cfg))
                slip_line.append(f" {delta:+5.1f}", style=_slip_style(slip, cfg))
            susp_line = _bar_line(
                "susp ", _center_bar(susp_mm, 100, bar_w, "magenta", warn_at=80),
                f" {susp_mm:+4.0f}mm", value_style="magenta")
            if inner_h >= 21:
                # Two rows per bar: genuinely thick bars on a tall panel.
                return [head, temp_line, temp_line, slip_line, slip_line,
                        susp_line, susp_line]
            if tall:
                return [head, temp_line, slip_line, susp_line]
            return [temp_line, slip_line, susp_line]

        lines: list[Text] = []
        for left, right in (("FL", "FR"), ("RL", "RR")):
            lc, rc = cell(left), cell(right)
            for a, b in zip(lc, rc):
                line = Text()
                line.append_text(a)
                line.append(" " * max(1, cell_w - a.cell_len))
                line.append("│ ", style="grey30")
                line.append_text(b)
                lines.append(line)
            if tall:
                lines.append(Text(""))

        temps = {k: frame.tyres[k].temp_c for k in frame.tyres}
        front_t = (temps.get("FL", 0) + temps.get("FR", 0)) / 2
        rear_t = (temps.get("RL", 0) + temps.get("RR", 0)) / 2
        left_t = (temps.get("FL", 0) + temps.get("RL", 0)) / 2
        right_t = (temps.get("FR", 0) + temps.get("RR", 0)) / 2
        bal_w = max(8, inner_w - 42)
        if inner_h >= 21:
            for label, temp in (("Front temp ", front_t), ("Rear  temp ", rear_t),
                                ("Left  temp ", left_t), ("Right temp ", right_t)):
                lines.append(_bar_line(
                    label, _hbar(temp, 0, 220, bal_w + 12, zones=_temp_zones(cfg)),
                    f" {temp:4.0f}°C", value_style=_temp_style(temp, cfg)))
        lines.append(_bar_line(
            "Balance F-R temp ",
            _center_bar(front_t - rear_t, 60, bal_w, "yellow", warn_at=15),
            f" F{front_t:.0f}° R{rear_t:.0f}° Δ{front_t - rear_t:+.0f}°"))
        lines.append(_bar_line(
            "Balance L-R temp ",
            _center_bar(left_t - right_t, 60, bal_w, "yellow", warn_at=15),
            f" L{left_t:.0f}° R{right_t:.0f}° Δ{left_t - right_t:+.0f}°"))
        front_s = _avg_slip(frame, ("FL", "FR"))
        rear_s = _avg_slip(frame, ("RL", "RR"))
        if front_s is not None and rear_s is not None:
            lines.append(_bar_line(
                "Balance F-R slip ",
                _center_bar(front_s - rear_s, 0.35, bal_w, "bright_cyan", warn_at=0.08),
                f" F{front_s:.3f} R{rear_s:.3f} Δ{front_s - rear_s:+.3f}"))
        return _stale_panel(_pad_lines(lines, inner_h, inner_w), title, "blue", stale_age)


_LAYOUT_COLORS = {
    "AWD": "bright_cyan", "AWD?": "cyan", "RWD": "bright_green",
    "FWD": "yellow", "COAST": "grey50",
}


class DriveBlock(Static):
    """The main panel: vertical pedals with intervention gap, driven axle,
    and electric drive. Biggest panel on the overview by request.

    Intervention flags and the peak pedal gap latch briefly so a stream
    viewer (or a glance a second later) still sees that TCS/ASM worked.
    """

    _LATCH_S = 1.2

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._flag_seen: dict[str, float] = {}
        self._peak_gap: dict[str, tuple[float, float]] = {}
        # Per-car display latch: once a subsystem has been shown for this
        # car it stays shown (at zero when idle) until the car changes.
        # Motors sitting at 0 are still motors, not "not reported".
        self._latch_car_id: int | None = None
        self._motors_seen = False
        self._extended_seen = False

    def _latched(self, name: str, active: bool, now: float) -> bool:
        if active:
            self._flag_seen[name] = now
            return True
        return now - self._flag_seen.get(name, -1e9) < self._LATCH_S

    def _peak(self, name: str, gap: float | None, now: float) -> float | None:
        if gap is not None and abs(gap) > 2.0:
            old, _ = self._peak_gap.get(name, (0.0, 0.0))
            if abs(gap) >= abs(old):
                self._peak_gap[name] = (gap, now)
            else:
                self._peak_gap[name] = (old, now)
        peak, seen = self._peak_gap.get(name, (None, 0.0))
        return peak if peak is not None and now - seen < 2.0 else None

    def render_block(self, frame: TelemetryFrame | None, snap: RuntimeState,
                     cfg: AppConfig, compact: bool = False,
                     width: int = 98, height: int = 24,
                     stale_age: float | None = None):
        title = "Pedals / Intervention / Drive / Electric"
        inner_w = max(44, width - 4)
        inner_h = max(10, height - 2)
        if not frame:
            lines = _pad_lines([Text("No data", style="dim")], inner_h, inner_w)
            return _panel(Group(*lines), title=title, border_style="cyan")

        flags_8f = flag_names(frame.flags_8f, FLAG8F_BITS)
        flags_8e = flag_names(frame.flags_8e, FLAG8E_BITS)
        now = time.monotonic()
        tcs_on = self._latched("TCS", "TCS" in flags_8f, now)
        asm_on = self._latched("ASM", "ASM" in flags_8f, now)

        def phys_pct(physical: int | None) -> float | None:
            return None if physical is None else physical / 255.0 * 100.0

        thr_phys = phys_pct(frame.throttle_filtered)
        brk_phys = phys_pct(frame.brake_filtered)

        # --- vertical pedals: input vs physical output side by side.
        # The segment between the two levels is the intervention gap,
        # coloured yellow so TCS/ABS work is visible at a glance.
        pedal_rows = int(_clamp(inner_h - 4, 6, 24))
        col_w = 6 if inner_w >= 70 else 4
        if col_w >= 6:
            labels = ("THR in", "THR out", "BRK in", "BRK out")
        else:
            labels = ("THR", "out", "BRK", "out")
        columns = [
            (labels[0], thr_phys, "bright_green"),
            (labels[1], frame.throttle, "green"),
            (labels[2], frame.brake, "bright_red"),
            (labels[3], brk_phys, "red"),
        ]
        gaps = [
            None if thr_phys is None else (thr_phys, frame.throttle),
            None if brk_phys is None else (frame.brake, brk_phys),
        ]
        left: list[Text] = []
        for row in range(pedal_rows):
            # row 0 is the top; level thresholds in percent
            hi = (pedal_rows - row) / pedal_rows * 100.0
            lo = (pedal_rows - row - 1) / pedal_rows * 100.0
            line = Text()
            for idx, (_label, value, color) in enumerate(columns):
                if idx:
                    line.append("  ")
                if value is None:
                    line.append("┄" * col_w, style="grey30")
                    continue
                gap = gaps[idx // 2]
                # Gap segment = rows between the in and out levels only.
                # (Previously every filled row counted, painting the whole
                # out column yellow whenever in != out.)
                in_gap = (
                    gap is not None and idx % 2 == 1
                    and hi > min(gap) and lo < max(gap)
                    and abs(gap[0] - gap[1]) > 2.0
                )
                if value >= hi:
                    line.append("█" * col_w, style=color)
                elif value > lo:
                    frac = (value - lo) / (hi - lo)
                    block = "▁▂▃▄▅▆▇█"[min(7, int(frac * 8))]
                    # Partial row inside the gap: out colour in front,
                    # yellow behind, so both levels read in one cell.
                    bg = "yellow" if in_gap else "grey19"
                    line.append(block * col_w, style=f"{color} on {bg}")
                elif in_gap:
                    line.append("▒" * col_w, style="yellow on grey7")
                else:
                    line.append(" " * col_w, style="on grey19")
            left.append(line)
        label_line = Text()
        value_line = Text()
        for idx, (label, value, color) in enumerate(columns):
            if idx:
                label_line.append("  ")
                value_line.append("  ")
            label_line.append(f"{label:^{col_w}}", style="grey70")
            txt = "--%" if value is None else f"{value:.0f}%"
            value_line.append(f"{txt:^{col_w}}", style=f"bold {color}")
        left.extend([label_line, value_line])
        left_w = col_w * 4 + 6

        def gap_text(label: str, pedal: float, phys: float | None, flag: str) -> Text:
            t = Text()
            t.append(f"{label} ", style="grey70")
            if phys is None:
                t.append(f"{pedal:.0f}%  out -- (~ packet)", style="grey50")
                self._peak(label, None, now)
            else:
                diff = phys - pedal
                style = "bold yellow" if abs(diff) > 2.0 else "grey70"
                t.append(f"{pedal:.0f}→{phys:.0f}% Δ{diff:+.0f}pp", style=style)
                peak = self._peak(label, diff, now)
                if peak is not None and abs(peak - diff) > 0.5:
                    t.append(f" pk{peak:+.0f}", style="yellow")
            if flag:
                t.append(f"  {flag}", style="bold yellow")
            return t

        left.append(gap_text("THR", thr_phys if thr_phys is not None else frame.throttle,
                             frame.throttle if thr_phys is not None else None,
                             "TCS" if tcs_on else ""))
        left.append(gap_text("BRK", frame.brake, brk_phys,
                             "ASM" if asm_on else ""))

        # --- right side: layout, axle slip, history share, electric.
        right_w = max(24, inner_w - left_w - 2)
        bar_w = max(8, right_w - 24)
        layout = drivetrain_layout(frame)
        front_s = _avg_slip(frame, ("FL", "FR"))
        rear_s = _avg_slip(frame, ("RL", "RR"))
        right: list[Text] = []
        head = Text()
        head.append("Layout ", style="grey50")
        head.append(layout, style=f"bold {_LAYOUT_COLORS.get(layout, 'white')}")
        cnt = snap.layout_counts.get(layout, 0)
        if cnt and right_w >= 46:
            avg_thr = snap.layout_throttle.get(layout, 0.0) / cnt
            avg_spd = snap.layout_speed.get(layout, 0.0) / cnt
            head.append(f"  avg thr {avg_thr:.0f}%  avg spd {avg_spd:.0f}km/h", style="grey50")
        right.append(head)
        for label, slip in (("F slip ", front_s), ("R slip ", rear_s)):
            if slip is None:
                right.append(_bar_line(label, _center_bar(0, 0.3, bar_w, "grey50"),
                                       "  --", value_style="grey50"))
            else:
                right.append(_bar_line(
                    label, _center_bar(slip - 1.0, 0.35, bar_w,
                                       _slip_style(slip, cfg), warn_at=0.10),
                    f" {slip:.3f}", value_style=_slip_style(slip, cfg)))
        if front_s is not None and rear_s is not None:
            right.append(_bar_line(
                "F-R    ", _center_bar(front_s - rear_s, 0.35, bar_w,
                                       "bright_cyan", warn_at=0.08),
                f" {front_s - rear_s:+.3f}"))
        # History as one stacked share bar with numeric shares under it.
        if snap.layout_total > 0:
            share = Text()
            labels = []
            used = 0
            names = [n for n in ("AWD", "AWD?", "RWD", "FWD", "COAST")
                     if snap.layout_counts.get(n, 0)]
            for i, name in enumerate(names):
                pct = snap.layout_counts[name] / snap.layout_total
                cells = bar_w - used if i == len(names) - 1 else round(pct * bar_w)
                share.append("█" * max(0, cells), style=_LAYOUT_COLORS.get(name, "white"))
                used += max(0, cells)
                labels.append(f"{name} {pct * 100:.0f}%")
            right.append(_bar_line("Hist   ", share, f" n={snap.layout_total}",
                                   value_style="grey50"))
            if right_w >= 44:
                right.append(Text("       " + "  ".join(labels), style="grey70"))
            else:
                right.append(Text("       " + " ".join(labels[:3]), style="grey70"))
                right.append(Text("       " + " ".join(labels[3:]), style="grey70"))
        else:
            right.append(Text("Hist   --", style="grey50"))
            right.append(Text(""))
        # Engine running state, indirect: on series hybrids the rpm
        # field is the motor side, while engine_output / oil pressure
        # drop to exactly 0 when the engine stops (verified on
        # Qashqai / e:HEV captures, fuel-burn correlation 0.96+).
        eng_on = _engine_on(frame)
        lamp_rows = [
            [("ENG", eng_on, "orange3"),
             ("TCS", tcs_on, "yellow"),
             ("ASM", asm_on, "yellow"),
             ("HB", self._latched("HB", _flag(frame, "8e", 0x40), now), "orange3"),
             ("REV", self._latched("REV", _flag(frame, "8e", 0x20), now), "red")],
            [("TURBO", _flag(frame, "8e", 0x10), "cyan"),
             ("INGEAR", _flag(frame, "8e", 0x08), "green"),
             ("LIGHT", _flag(frame, "8e", 0x80) or _flag(frame, "8f", 0x03), "bright_yellow"),
             ("PAUSE", _flag(frame, "8e", 0x02), "yellow")],
        ]
        for row_idx, lamp_defs in enumerate(lamp_rows):
            lamps = Text()
            lamps.append("Flags  " if row_idx == 0 else "       ", style="grey50")
            for label, on, color in lamp_defs:
                lamps.append_text(_lamp(label, on, color))
                lamps.append(" ")
            right.append(lamps)
        if snap.racing_time_s > 1.0:
            right.append(Text(
                f"Interv TCS {snap.tcs_time_s / snap.racing_time_s * 100:.0f}%"
                f" x{snap.tcs_count}  ASM {snap.asm_time_s / snap.racing_time_s * 100:.0f}%"
                f" x{snap.asm_count}",
                style="grey70"))
        else:
            right.append(Text(""))
        if snap.racing_time_s > 1.0:
            rt = snap.racing_time_s
            shift = (f" shift{snap.shift_rpm_delta_sum / snap.shift_count:+.0f}rpm"
                     f"x{snap.shift_count}") if snap.shift_count else ""
            right.append(Text(
                f"Full {snap.full_throttle_time_s / rt * 100:.0f}%"
                f" Brk {snap.brake_time_s / rt * 100:.0f}%"
                f" Coast {snap.coast_time_s / rt * 100:.0f}%"
                f" Both {snap.both_pedals_time_s / rt * 100:.0f}%"
                f" {snap.distance_km:.1f}km"
                f" Eng {snap.engine_on_time_s / rt * 100:.0f}%{shift}",
                style="grey70"))
        else:
            right.append(Text(""))
        if frame.car_id and frame.car_id != self._latch_car_id:
            self._latch_car_id = frame.car_id
            self._motors_seen = False
            self._extended_seen = False
        if frame.energy_recovery is not None:
            self._extended_seen = True
        if frame.motor_outputs is not None and any(
                abs(v) > 1e-4 for v in frame.motor_outputs):
            self._motors_seen = True
        if frame.energy_recovery is None and not self._extended_seen:
            right.append(Text("Electric -- (no ~ packet / not reported)", style="grey50"))
            right.append(Text("Motors --", style="grey50"))
        else:
            er = _clamp(frame.energy_recovery or 0.0, -1.0, 1.0)
            label = "ASSIST" if er > 0.05 else "REGEN" if er < -0.05 else "idle"
            color = "bright_green" if er > 0.05 else "bright_cyan" if er < -0.05 else "grey70"
            right.append(_bar_line(
                "Elec   ", _center_bar(er, 1.0, bar_w, color),
                f" {label} {er:+.2f}", value_style=f"bold {color}"))
            if frame.is_ev:
                right.append(Text("Engine -- (EV)", style="grey50"))
            else:
                engine = frame.engine_output or 0.0
                right.append(_bar_line(
                    "Engine ", _center_bar(engine, 2.0, bar_w, "orange3"),
                    f" {engine:+.2f}", value_style="orange3"))
            if self._motors_seen:
                motors = frame.motor_outputs or (0.0, 0.0, 0.0, 0.0)
                for i, v in enumerate(motors):
                    right.append(_bar_line(
                        f"M{i}     ", _center_bar(v, 1.5, bar_w, "bright_cyan"),
                        f" {v:+.2f}", value_style="bright_cyan"))
                right.append(Text(f"Motors sum {sum(motors):+.2f}",
                                  style="grey70"))
            else:
                right.append(Text("Motors -- (not reported)", style="grey50"))

        lines: list[Text] = []
        for i in range(max(len(left), len(right))):
            line = Text()
            if i < len(left):
                line.append_text(left[i])
                line.append(" " * max(0, left_w - left[i].cell_len))
            else:
                line.append(" " * left_w)
            line.append("  ")
            if i < len(right):
                line.append_text(right[i])
            lines.append(line)
        return _stale_panel(_pad_lines(lines, inner_h, inner_w), title, "cyan",
                            stale_age)


class DynamicsBlock(Static):
    """G map plus steering / sway / surge / heave centre bars."""

    def render_block(self, frame: TelemetryFrame | None, snap: RuntimeState,
                     cfg: AppConfig, compact: bool = False,
                     width: int = 98, height: int = 18,
                     stale_age: float | None = None):
        title = "Dynamics / Steering"
        inner_w = max(44, width - 4)
        inner_h = max(8, height - 2)
        if not frame:
            lines = _pad_lines([Text("No data", style="dim")], inner_h, inner_w)
            return _panel(Group(*lines), title=title, border_style="bright_yellow")

        # G map on the left, sized to the panel height.
        map_rows = int(_clamp(inner_h - 1, 7, 15))
        if map_rows % 2 == 0:
            map_rows -= 1
        map_cols = map_rows * 2 - 1
        # Felt-G convention (user-verified): in a left curve the dot
        # goes right, under braking it goes up -- the direction the
        # driver is thrown, opposite the acceleration vector.
        lat = _clamp(-snap.g_lateral, -3.0, 3.0)
        lon = _clamp(-snap.g_longitudinal, -3.0, 3.0)
        dot_x = round((lat / 3.0 * 0.5 + 0.5) * (map_cols - 1))
        dot_y = round((0.5 - lon / 3.0 * 0.5) * (map_rows - 1))
        left: list[Text] = []
        for y in range(map_rows):
            parts: list[tuple[str, str]] = []
            run_char = run_style = None
            run_len = 0
            for x in range(map_cols):
                if x == dot_x and y == dot_y:
                    char, cell_style = "●", "bold bright_yellow"
                elif x == map_cols // 2 and y == map_rows // 2:
                    char, cell_style = "┼", "white"
                elif x == map_cols // 2:
                    char, cell_style = "│", "grey30"
                elif y == map_rows // 2:
                    char, cell_style = "─", "grey30"
                elif (x - map_cols // 2) ** 2 + ((y - map_rows // 2) * 2) ** 2 <= (map_cols // 2) ** 2:
                    char, cell_style = "·", "grey30"
                else:
                    char, cell_style = " ", ""
                if char == run_char and cell_style == run_style:
                    run_len += 1
                else:
                    if run_len:
                        parts.append((run_char * run_len, run_style))
                    run_char, run_style, run_len = char, cell_style, 1
            if run_len:
                parts.append((run_char * run_len, run_style))
            left.append(Text.assemble(*parts))
        left.append(Text(f"G lat {-snap.g_lateral:+.2f}  long {-snap.g_longitudinal:+.2f}"
            f"  pkSway {snap.peak_g_lat:.0f}/{snap.peak_g_long:.0f}",
                         style="bright_yellow"))

        right_w = max(24, inner_w - map_cols - 2)
        bar_w = max(10, right_w - 24)
        right: list[Text] = []
        if frame.wheel_rotation_rad is not None:
            # Telemetry steering is + = left (verified against heading
            # change on real captures); display + = right like the G map.
            deg = -math.degrees(frame.wheel_rotation_rad)
            rate = -(frame.steering_rate or 0.0)
            right.append(_bar_line(
                "Steer  ", _center_bar(deg, 180, bar_w, "bright_green", warn_at=120),
                f" {deg:+5.0f}°", value_style="bright_green"))
            right.append(_bar_line(
                "Rate   ", _center_bar(_soft(rate, 3.0), 3.0, bar_w, "green", warn_at=2.0),
                f" {rate:+5.2f}rad/s", value_style="green"))
        else:
            right.append(Text("Steer -- (no extended data)", style="grey50"))
            right.append(Text(""))
        if frame.sway is not None:
            rows = (("Sway   ", -(frame.sway or 0.0), 40.0, "bright_yellow", "raw"),
                    ("Surge  ", -(frame.surge or 0.0), 40.0, "bright_green", "raw"),
                    ("Heave  ", frame.heave or 0.0, 40.0, "bright_cyan", "raw"))
        else:
            rows = (("Lat    ", -snap.g_lateral, 3.0, "bright_yellow", "g"),
                    ("Long   ", -snap.g_longitudinal, 3.0, "bright_green", "g"),
                    ("Vert   ", snap.g_vertical, 2.0, "bright_cyan", "g"))
        for label, value, limit, color, unit in rows:
            shown = _soft(value, limit) if unit == "raw" else value
            right.append(_bar_line(
                label, _center_bar(shown, limit, bar_w, color,
                                   warn_at=limit * 0.75),
                f" {value:+6.2f}{unit}", value_style=color))
        av = frame.angular_velocity_xyz
        right.append(_bar_line(
            "Yaw    ", _center_bar(-av.y, 2.0, bar_w, "magenta", warn_at=1.0),
            f" {-av.y:+5.2f}rad/s", value_style="magenta"))
        if frame.sway is not None:
            for label, value, color in (
                    ("G lat  ", -snap.g_lateral, "bright_yellow"),
                    ("G long ", -snap.g_longitudinal, "bright_green"),
                    ("G vert ", snap.g_vertical, "bright_cyan")):
                right.append(_bar_line(
                    label, _center_bar(value, 3.0, bar_w, color, warn_at=2.0),
                    f" {value:+6.2f}g", value_style=color))
        # rotation_pyr + north_south is a quaternion (x,y,z,w), norm
        # 1.000000 on all 802k frames checked; forward is -Z. True
        # pitch/roll angles and drift angle beta (velocity heading
        # minus car heading; + = velocity left of the nose).
        q = frame.rotation_pyr
        qw = frame.north_south
        fwd_y = -2.0 * (q.y * q.z + q.x * qw)
        pitch_deg = math.degrees(math.asin(max(-1.0, min(1.0, fwd_y))))
        up_x = 2.0 * (q.x * q.z + q.y * qw)
        up_y = 1.0 - 2.0 * (q.x * q.x + q.z * q.z)
        roll_deg = math.degrees(math.atan2(up_x, up_y))
        vel0 = frame.velocity_xyz
        if math.hypot(vel0.x, vel0.z) > 3.0:
            car_h = 2.0 * math.atan2(q.y, qw) + math.pi
            vel_h = math.atan2(vel0.x, vel0.z)
            beta = math.degrees(math.atan2(
                math.sin(vel_h - car_h), math.cos(vel_h - car_h)))
        else:
            beta = 0.0
        right.append(_bar_line(
            "Beta   ", _center_bar(beta, 30.0, bar_w, "bright_magenta",
                                   warn_at=10.0),
            f" {beta:+5.1f}°", value_style="bright_magenta"))
        right.append(Text(
            f"Pitch {pitch_deg:+5.1f}°  Roll {roll_deg:+5.1f}°"
            + ("  DRIFT" if abs(beta) >= 10.0 else ""),
            style="magenta"))
        # Road bank/grade from the road-plane normal rotated into the
        # car frame (real captures: bank -17.6..18.8 deg, grade
        # -9.7..8.5 deg). Bank + = road tilts down to the right.
        vel = frame.velocity_xyz
        bank = grade = 0.0
        if abs(frame.road_plane_y) > 0.5 and math.hypot(vel.x, vel.z) > 5:
            heading = math.atan2(vel.x, vel.z)
            lat_n = (frame.road_plane_x * math.cos(heading)
                     - frame.road_plane_z * math.sin(heading))
            lon_n = (frame.road_plane_x * math.sin(heading)
                     + frame.road_plane_z * math.cos(heading))
            bank = math.degrees(math.atan2(lat_n, frame.road_plane_y))
            grade = math.degrees(math.atan2(lon_n, frame.road_plane_y))
        right.append(Text(
            f"RideH {frame.ride_height_mm:5.0f}mm"
            f"  Bank {bank:+5.1f}°  Grade {grade:+5.1f}°",
            style="grey70"))
        if inner_h >= 13 and inner_w >= 78:
            vel = frame.velocity_xyz
            speed_ms = math.sqrt(vel.x ** 2 + vel.y ** 2 + vel.z ** 2)
            right.append(Text(
                (f"Delta {snap.lap_delta_s:+.2f}s vs best  arc {snap.lap_arc_m:.0f}m"
                 if snap.lap_delta_s is not None else
                 f"Angular P{av.x:+.2f} Y{av.y:+.2f} R{av.z:+.2f}rad/s  |V| {speed_ms:.1f}m/s"),
                style="grey50"))
            right.append(Text(f"car {frame.car_id}  pkt {frame.packet_expansion}",
                              style="grey50"))

        lines: list[Text] = []
        for i in range(max(len(left), len(right))):
            line = Text()
            if i < len(left):
                line.append_text(left[i])
                line.append(" " * max(0, map_cols - left[i].cell_len))
            else:
                line.append(" " * map_cols)
            line.append("  ")
            if i < len(right):
                line.append_text(right[i])
            lines.append(line)
        return _stale_panel(_pad_lines(lines, inner_h, inner_w), title,
                            "bright_yellow", stale_age)


class PowertrainBlock(Static):
    """Boost / oil / water / fuel / clutch as bars with numeric values."""

    def render_block(self, frame: TelemetryFrame | None, snap: RuntimeState,
                     cfg: AppConfig, compact: bool = False,
                     width: int = 98, height: int = 18,
                     stale_age: float | None = None):
        title = "Powertrain"
        inner_w = max(44, width - 4)
        inner_h = max(8, height - 2)
        if not frame:
            lines = _pad_lines([Text("No data", style="dim")], inner_h, inner_w)
            return _panel(Group(*lines), title=title, border_style="green")
        bar_w = max(10, inner_w - 40)
        lines: list[Text] = []
        limit = frame.rev_limiter or frame.rev_warning or 8000
        warn = frame.rev_warning or int(limit * 0.92)
        lines.append(_bar_line(
            "RPM    ",
            _hbar(frame.rpm, 0, limit, bar_w,
                  zones=[(warn, "green"), (limit, "yellow"), (1e9, "red")]),
            f" {frame.rpm:.0f}rpm shift {warn} limit {limit}",
            value_style="white"))
        if frame.has_turbo:
            lines.append(_bar_line(
                "Boost  ",
                _hbar(frame.boost_kpa, -100, 350, bar_w,
                      zones=[(0, "grey50"), (150, "cyan"), (250, "yellow"),
                             (1e9, "red")]),
                f" {frame.boost_kpa:+6.1f}kPa ({frame.boost_kpa / 100:+.2f}bar) {induction_state(frame)}",
                value_style="cyan"))
        else:
            lines.append(Text("Boost  -- (NA)", style="grey50"))
        if frame.is_ev:
            lines.append(Text("OilP   -- (EV)", style="grey50"))
        else:
            lines.append(_bar_line(
            "OilP   ",
            _hbar(frame.oil_pressure_bar, 0, 10, bar_w,
                  zones=[(1.0, "red"), (2.0, "yellow"), (7.0, "green"),
                         (1e9, "yellow")]),
            f" {frame.oil_pressure_bar:4.1f}bar", value_style="yellow3"))
        # Suppress on a stopped series-hybrid engine: oil pressure 0
        # there is normal (Qashqai 37.8% of racing frames).
        if (frame.oil_pressure_bar < 1.0 and frame.rpm > 1000
                and _engine_on(frame) and inner_w >= 72):
            lines[-1].append(" ")
            lines[-1].append_text(_lamp("LOW OILP", True, "red"))
        # Oil/water temperatures are constant (110/85C) in every real
        # capture; bars for them carry no information (user decision).
        if frame.is_ev:
            cur = snap.ev_last_charge if frame.fuel_or_charge <= 0 and snap.ev_last_charge > 0 else frame.fuel_or_charge
            peak = snap.ev_peak_charge if snap.ev_peak_charge > 0 else cur
            pct = cur / peak * 100.0 if peak > 0 else 0.0
            lines.append(_bar_line(
                "Charge ",
                _hbar(pct, 0, 100, bar_w,
                      zones=[(15, "red"), (30, "yellow"), (1e9, "bright_green")]),
                f" {cur:5.1f}kWh / peak {peak:5.1f}kWh  {pct:.0f}%",
                value_style="bright_green"))
        else:
            cap = frame.fuel_capacity
            pct = frame.fuel_or_charge / cap * 100.0 if cap > 0 else 0.0
            low = float(cfg.thresholds.get("fuel", {}).get("low_percent", 15.0))
            lines.append(_bar_line(
                "Fuel   ",
                _hbar(pct, 0, 100, bar_w,
                      zones=[(low, "red"), (30, "yellow"), (1e9, "green")]),
                f" {frame.fuel_or_charge:5.1f}/{cap:5.1f}L  {pct:.0f}%"
                + (f"  {snap.fuel_per_lap:.1f}L/lap"
                   f"  ~{frame.fuel_or_charge / snap.fuel_per_lap:.1f} laps"
                   if snap.fuel_per_lap > 0 else "")
                + (f"  {snap.fuel_rate_l_min:.1f}L/min"
                   if snap.fuel_rate_l_min > 0.05 else ""),
                value_style="bold red" if pct <= low else "green"))
            if pct <= low and inner_w >= 72:
                lines[-1].append(" ")
                lines[-1].append_text(_lamp("LOW FUEL", True, "red"))
        clutch_pct = frame.clutch * 100.0 if frame.clutch <= 1.5 else frame.clutch
        clutch_slip = frame.rpm - frame.rpm_after_clutch
        lines.append(_bar_line(
            "Clutch ",
            _hbar(clutch_pct, 0, 100, bar_w, style="blue"),
            f" pedal {clutch_pct:5.1f}%", value_style="blue"))
        lines.append(_bar_line(
            "Engaged",
            _hbar(frame.clutch_engaged, 0, 1, bar_w,
                  zones=[(0.5, "yellow"), (0.95, "green"), (1e9, "bright_green")]),
            f" {frame.clutch_engaged:.2f}  slip {clutch_slip:+6.0f}rpm",
            value_style="blue"))
        if frame.est_top_speed:
            lines.append(_bar_line(
                "Speed  ",
                _hbar(frame.speed_kph, 0, frame.est_top_speed, bar_w,
                      zones=[(frame.est_top_speed * 0.85, "cyan"),
                             (1e9, "yellow")]),
                f" {frame.speed_kph:.0f}/{frame.est_top_speed}km/h estVmax",
                value_style="grey70"))
        ratio = (
            f"{frame.gear_ratios[frame.gear - 1]:.3f}"
            if 1 <= frame.gear <= len(frame.gear_ratios) and frame.gear_ratios[frame.gear - 1] > 0
            else "N/A"
        )
        lines.append(Text(
            f"Shift {frame.rev_warning or '--'}rpm  Limit {frame.rev_limiter or '--'}rpm  "
            f"ratio {ratio}  unk {frame.gear_ratio_unknown:.3f}",
            style="grey70"))
        if inner_h >= 12:
            ratios = " ".join(f"{r:.2f}" if r > 0 else "--" for r in frame.gear_ratios)
            lines.append(Text(f"Ratios {ratios}", style="grey50"))
        return _stale_panel(_pad_lines(lines, inner_h, inner_w), title, "green",
                            stale_age)


class WaitingBlock(Static):
    """Full-screen waiting view shown when telemetry has stopped (menu,
    loading, PS4 off) instead of leaving the last values on screen.
    Large centred text so stream viewers can read the state at a glance."""

    def render_waiting(self, snap: RuntimeState, age: float | None,
                       width: int, height: int) -> Panel:
        inner_w = max(40, width - 4)
        inner_h = max(8, height - 2)
        if snap.frame is None:
            headline = "WAITING FOR TELEMETRY"
            detail = "no packets received yet"
        else:
            headline = "WAITING"
            detail = (f"telemetry stopped {age:.0f}s ago"
                      if age and age > 5.0 else "in menu / not on track")
        lines: list[Text] = [Text("")] * max(0, inner_h // 2 - 3)
        lines.append(Text(headline.center(inner_w), style="bold bright_yellow"))
        lines.append(Text(""))
        lines.append(Text(detail.center(inner_w), style="grey70"))
        if snap.frame is not None:
            lines.append(Text(
                f"last car {snap.frame.car_id}   packets {snap.packets_received}"
                .center(inner_w), style="grey50"))
        lines.append(Text("resumes automatically on track".center(inner_w),
                          style="grey50"))
        return Panel(Group(*_pad_lines(lines, inner_h, inner_w)),
                     title="gt7tui", border_style="bright_yellow")



class DashboardPane(ScrollableContainer):
    def __init__(self, config: AppConfig, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.config = config
        self.reference = ReferenceBlock(id="block-reference")
        self.tyres = TyresBlock(id="block-tyres")
        self.drive = DriveBlock(id="block-drive")
        self.dynamics = DynamicsBlock(id="block-dynamics")
        self.powertrain = PowertrainBlock(id="block-powertrain")
        self.waiting = WaitingBlock(id="block-waiting")
        self._waiting_shown = False
        self._menu_since: float | None = None
        self._frozen_sig: tuple | None = None
        self._frozen_since: float | None = None

    def compose(self) -> ComposeResult:
        yield self.waiting
        yield self.reference
        with Horizontal(id="dash-cols"):
            with Vertical(classes="dash-col"):
                yield self.tyres
                yield self.dynamics
            with Vertical(classes="dash-col"):
                yield self.drive
                yield self.powertrain

    def update_view(self, snap: RuntimeState, cfg: AppConfig, layout: str = "wide") -> None:
        compact = layout in ("compact", "tiny")
        frame = snap.frame
        stale_age = None
        age = None
        if frame is not None and snap.last_packet_time > 0:
            age = time.time() - snap.last_packet_time
            if age > 2.5:
                stale_age = age
        # Waiting screen. Real captures show the menu does NOT stop the
        # packets: they keep arriving with incrementing packet IDs but
        # frozen content, flags 0x00 and lap -1 (verified over 87k
        # frames; flags 0 + lap -1 never occurs while racing). So wait
        # on any of: no frame yet, packets stopped >5 s, menu state
        # sustained >2 s, or content frozen >5 s (paused excluded: that
        # keeps the PAUSED dashboard).
        now = time.time()
        menu = frame is not None and frame.flags_8e == 0 and frame.current_lap < 0
        if menu:
            if self._menu_since is None:
                self._menu_since = now
        else:
            self._menu_since = None
        frozen = False
        if frame is not None and not frame.flags_8e & 0x02:
            sig = (frame.position_xyz.x, frame.position_xyz.y,
                   frame.position_xyz.z, frame.speed_kph, frame.rpm)
            if sig == self._frozen_sig:
                frozen = (self._frozen_since is not None
                          and now - self._frozen_since > 5.0)
            else:
                self._frozen_sig = sig
                self._frozen_since = now
        waiting = (frame is None or (age is not None and age > 5.0)
                   or (self._menu_since is not None and now - self._menu_since > 2.0)
                   or frozen)
        if waiting != self._waiting_shown:
            self._waiting_shown = waiting
            self.waiting.styles.display = "block" if waiting else "none"
            self.reference.styles.display = "none" if waiting else "block"
            for col in self.query("#dash-cols"):
                col.styles.display = "none" if waiting else "block"
        if waiting:
            size = self.size
            self.waiting.update(self.waiting.render_waiting(
                snap, age, width=size.width or 98, height=size.height or 40))
            return
        defaults = {id(self.reference): 3, id(self.tyres): 24,
                    id(self.drive): 24, id(self.dynamics): 18,
                    id(self.powertrain): 18}
        for block in (self.reference, self.tyres, self.drive,
                      self.dynamics, self.powertrain):
            size = block.size
            height = size.height or defaults[id(block)]
            if layout == "tiny":
                # Single column scrolls; render full-height panels.
                height = max(height, defaults[id(block)])
            block.update(block.render_block(
                frame, snap, cfg, compact=compact,
                width=size.width or 98, height=height,
                stale_age=stale_age))
