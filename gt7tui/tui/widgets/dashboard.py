from __future__ import annotations

import math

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


def _panel(*args, **kwargs):
    kwargs.setdefault("box", box.SQUARE)
    return Panel(*args, **kwargs)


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


def _center_bar(value: float, limit: float, width: int = 21, color: str = "cyan") -> Text:
    limit = max(1e-6, limit)
    ratio = _clamp(value / limit, -1.0, 1.0)
    mid = width // 2
    pos = _clamp(mid + int(round(ratio * (mid - 1))), 0, width - 1)
    t = Text()
    t.append("[", style="grey50")
    for i in range(width):
        if i == pos:
            t.append("●", style=f"bold {color}")
        elif i == mid:
            t.append("┼", style="white")
        elif (mid < i <= pos) or (pos <= i < mid):
            t.append("━", style=color)
        else:
            t.append("·", style="grey30")
    t.append("]", style="grey50")
    return t


def _temp_style(temp: float, cfg: AppConfig) -> str:
    th = cfg.thresholds.get("tyre_temp", {})
    colors = cfg.colors.get("tyre_temp", {})
    if temp < float(th.get("cold", 60.0)):
        return colors.get("cold", "cyan")
    if float(th.get("optimal_min", 80.0)) <= temp <= float(th.get("optimal_max", 100.0)):
        return colors.get("optimal", "green")
    if temp >= float(th.get("hot", 110.0)):
        return colors.get("hot", "red")
    return colors.get("warm", "yellow")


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

    def render_block(self, frame: TelemetryFrame | None, snap: RuntimeState, cfg: AppConfig, compact: bool = False):
        if not frame:
            text = Text("No telemetry — check PS4 IP, GT7 on track, UDP 33740/33739", style="bold yellow")
            return _panel(text, title="Reference", border_style="grey50")
        gear = _gear_text(frame.gear)
        sug = _gear_text(frame.suggested_gear) if 0 < frame.suggested_gear <= 10 else "-"
        lap = f"{frame.current_lap if frame.current_lap >= 0 else '--'}/{frame.total_laps if frame.total_laps >= 0 else '--'}"
        pos = f"{frame.position if frame.position >= 0 else '--'}/{frame.total_positions if frame.total_positions >= 0 else '--'}"
        t = Text()
        t.append("Gear ", style="grey50")
        t.append(gear, style="bold white")
        if sug != "-" and frame.suggested_gear != frame.gear:
            t.append(f" (sug {sug})", style="yellow")
        t.append(f"   {frame.speed_kph:.0f} km/h   {frame.rpm:.0f} rpm", style="white")
        t.append(f"   Lap {lap}  Pos {pos}", style="grey70")
        if not compact:
            cur = snap.current_lap_time_s if frame.current_lap > 0 else 0.0
            t.append(f"   Cur {_fmt_lap_s(cur)}  Best {_fmt_lap(frame.best_lap_ms)}  Last {_fmt_lap(frame.last_lap_ms)}", style="grey70")
            if frame.best_lap_ms > 0 and cur > 0 and frame.current_lap > 1:
                delta = cur - frame.best_lap_ms / 1000.0
                style = "green" if delta < 0 else "red" if delta > 0 else "white"
                t.append(f"  Δ{delta:+.3f}s", style=f"bold {style}")
        return _panel(t, title="Reference (in game)", border_style="grey50")


class TyresBlock(Static):
    """Main panel: per-wheel values the game never shows numerically."""

    def render_block(self, frame: TelemetryFrame | None, snap: RuntimeState, cfg: AppConfig, compact: bool = False):
        title = "Tyres — temp / slip / Δspeed / suspension"
        if not frame or not frame.tyres:
            lines = [Text("No tyre data", style="dim")] + [Text("")] * (4 if compact else 5)
            return _panel(Group(*lines), title=title, border_style="blue")
        roles = tyre_roles(frame, snap.g_lateral, snap.g_longitudinal)

        def cell(key: str) -> tuple[Text, Text]:
            w = frame.tyres.get(key)
            if not w:
                return Text(f"{key}  no data", style="dim"), Text("")
            slip_txt = f"{w.slip_ratio:.2f}" if w.slip_ratio is not None else "--"
            delta = w.speed_kph - frame.speed_kph
            susp_mm = (w.suspension - 0.25) * 1000.0
            top = Text()
            top.append(f"{key} ", style="bold white")
            top.append(f"{w.temp_c:5.0f}°C ", style=f"bold {_temp_style(w.temp_c, cfg)}")
            top.append(f"slip {slip_txt} ", style=_slip_style(w.slip_ratio, cfg))
            top.append(f"{delta:+5.1f}km/h", style=_slip_style(w.slip_ratio, cfg))
            bottom = Text()
            bottom.append(f"    susp {susp_mm:+5.0f}mm ", style="magenta")
            bottom.append(f"{roles.get(key, ''):<9}", style="grey70")
            if not compact:
                bottom.append(f"Ø{w.diameter_m * 100:.0f}cm", style="grey50")
            return top, bottom

        lines: list[Text] = []
        if compact:
            for key in ("FL", "FR", "RL", "RR"):
                top, bottom = cell(key)
                line = Text()
                line.append_text(top)
                line.append("  ")
                line.append_text(bottom)
                lines.append(line)
        else:
            for left, right in (("FL", "FR"), ("RL", "RR")):
                lt, lb = cell(left)
                rt, rb = cell(right)
                top = Text()
                top.append_text(lt)
                top.append(" │ ")
                top.append_text(rt)
                bottom = Text()
                bottom.append_text(lb)
                bottom.append(" │ ")
                bottom.append_text(rb)
                lines.extend([top, bottom])

        temps = {k: frame.tyres[k].temp_c for k in frame.tyres}
        front_t = (temps.get("FL", 0) + temps.get("FR", 0)) / 2
        rear_t = (temps.get("RL", 0) + temps.get("RR", 0)) / 2
        left_t = (temps.get("FL", 0) + temps.get("RL", 0)) / 2
        right_t = (temps.get("FR", 0) + temps.get("RR", 0)) / 2
        front_s = _avg_slip(frame, ("FL", "FR"))
        rear_s = _avg_slip(frame, ("RL", "RR"))
        slip_diff = (
            f"F-R slip {front_s - rear_s:+.3f}"
            if front_s is not None and rear_s is not None
            else "F-R slip --"
        )
        if compact:
            lines.append(Text(f"Balance F{front_t:.0f}° R{rear_t:.0f}° L{left_t:.0f}° R{right_t:.0f}°  {slip_diff}", style="grey70"))
        else:
            lines.append(
                Text(
                    f"Balance  F{front_t:.0f}° R{rear_t:.0f}° (Δ{front_t - rear_t:+.0f}°)  "
                    f"L{left_t:.0f}° R{right_t:.0f}° (Δ{left_t - right_t:+.0f}°)  {slip_diff}",
                    style="grey70",
                )
            )
            speeds = "  ".join(f"{k} {frame.tyres[k].speed_kph:.1f}" for k in ("FL", "FR", "RL", "RR") if k in frame.tyres)
            lines.append(Text(f"Wheel km/h  {speeds}", style="grey50"))
        return _panel(Group(*lines), title=title, border_style="blue")


class DriveBlock(Static):
    """Driven axle, pedal intervention and electric drive: all hidden in game."""

    def render_block(self, frame: TelemetryFrame | None, snap: RuntimeState, cfg: AppConfig, compact: bool = False):
        title = "Drive / Intervention / Electric"
        if not frame:
            lines = [Text("No data", style="dim")] + [Text("")] * (6 if compact else 7)
            return _panel(Group(*lines), title=title, border_style="cyan")

        layout = drivetrain_layout(frame)
        front_s = _avg_slip(frame, ("FL", "FR"))
        rear_s = _avg_slip(frame, ("RL", "RR"))
        front_txt = f"{front_s:.3f}" if front_s is not None else "--"
        rear_txt = f"{rear_s:.3f}" if rear_s is not None else "--"
        diff_txt = f"{front_s - rear_s:+.3f}" if front_s is not None and rear_s is not None else "--"
        lines = [
            Text.assemble(
                ("Layout ", "grey50"),
                (f"{layout:<6}", "bold bright_cyan"),
                (f"F slip {front_txt}  R slip {rear_txt}  F-R {diff_txt}", "white"),
            )
        ]
        if snap.layout_total > 0:
            shares = []
            for name in ("AWD", "AWD?", "RWD", "FWD", "COAST"):
                cnt = snap.layout_counts.get(name, 0)
                if cnt:
                    shares.append(f"{name} {cnt / snap.layout_total * 100:.0f}%")
            lines.append(Text(f"History {'  '.join(shares)}  (n={snap.layout_total})", style="grey70"))
        else:
            lines.append(Text("History --", style="grey70"))

        if not compact:
            cnt = snap.layout_counts.get(layout, 0)
            if cnt:
                avg_thr = snap.layout_throttle.get(layout, 0.0) / cnt
                avg_spd = snap.layout_speed.get(layout, 0.0) / cnt
                lines.append(Text(f"{layout} conditions  avg thr {avg_thr:.0f}%  avg spd {avg_spd:.0f}km/h", style="grey50"))
            else:
                lines.append(Text("Layout conditions --", style="grey50"))

        def pedal(label: str, value: float, physical: int | None, flag: str) -> Text:
            t = Text()
            t.append(f"{label} pedal {value:5.1f}%", style="white")
            if physical is None:
                t.append("  phys -- (needs ~ packet)", style="grey50")
            else:
                phys = physical / 255.0 * 100.0
                diff = phys - value
                style = "bold yellow" if abs(diff) > 2.0 else "grey70"
                t.append(f"  phys {phys:5.1f}%  Δ{diff:+5.1f}pp", style=style)
            if flag:
                t.append(f"  {flag}", style="bold yellow")
            return t

        flags_8f = flag_names(frame.flags_8f, FLAG8F_BITS)
        flags_8e = flag_names(frame.flags_8e, FLAG8E_BITS)
        lines.append(pedal("THR", frame.throttle, frame.throttle_filtered, "TCS" if "TCS" in flags_8f else ""))
        lines.append(pedal("BRK", frame.brake, frame.brake_filtered, "ASM" if "ASM" in flags_8f else ""))
        shown_flags = ", ".join(f for f in (flags_8e, flags_8f) if f != "-") or "-"
        lines.append(Text.assemble(("Flags ", "grey50"), (shown_flags, "yellow")))

        if frame.energy_recovery is None:
            lines.append(Text("Electric -- (no ~ packet / not reported)", style="grey50"))
            lines.append(Text("Motors --", style="grey50"))
        else:
            er = _clamp(frame.energy_recovery, -1.0, 1.0)
            label = "ASSIST" if er > 0.05 else "REGEN" if er < -0.05 else "idle"
            color = "bright_green" if er > 0.05 else "bright_cyan" if er < -0.05 else "grey70"
            t = Text()
            t.append("Elec ", style="grey50")
            t.append_text(_center_bar(er, 1.0, width=15 if compact else 23, color=color))
            t.append(f" {label} {er:+.2f}", style=f"bold {color}")
            if frame.engine_output is not None:
                t.append(f"  ENG {frame.engine_output:+.2f}", style="grey70")
            lines.append(t)
            if frame.motor_outputs is not None and any(abs(v) > 1e-4 for v in frame.motor_outputs):
                motors = "  ".join(f"M{i} {v:+.2f}" for i, v in enumerate(frame.motor_outputs))
                lines.append(Text(f"Motors {motors}  sum {sum(frame.motor_outputs):+.2f}", style="bright_cyan"))
            else:
                lines.append(Text("Motors -- (not reported)", style="grey50"))
        return _panel(Group(*lines), title=title, border_style="cyan")


class DynamicsBlock(Static):
    def render_block(self, frame: TelemetryFrame | None, snap: RuntimeState, cfg: AppConfig, compact: bool = False):
        if not frame:
            lines = [Text("No data", style="dim")] + [Text("")] * (4 if compact else 5)
            return _panel(Group(*lines), title="Dynamics / Steering", border_style="bright_yellow")
        lines: list[Text] = []
        if frame.sway is not None:
            rows = (
                ("Sway ", frame.sway or 0.0, 40.0, "bright_yellow"),
                ("Surge", frame.surge or 0.0, 40.0, "bright_green"),
                ("Heave", frame.heave or 0.0, 40.0, "bright_cyan"),
            )
            unit = "raw"
        else:
            rows = (
                ("Lat  ", snap.g_lateral, 2.0, "bright_yellow"),
                ("Long ", snap.g_longitudinal, 2.0, "bright_green"),
                ("Vert ", snap.g_vertical, 2.0, "bright_cyan"),
            )
            unit = "g (derived)"
        for label, value, limit, color in rows:
            t = Text()
            t.append(f"{label} ", style="grey70")
            t.append_text(_center_bar(value, limit, width=21 if compact else 29, color=color))
            t.append(f" {value:+7.2f} {unit}", style=color)
            lines.append(t)
        if frame.wheel_rotation_rad is not None:
            deg = math.degrees(frame.wheel_rotation_rad)
            rate = frame.steering_rate or 0.0
            lines.append(
                Text(
                    f"Steer {deg:+6.0f}°  rate {rate:+5.2f}rad/s  "
                    f"yaw {frame.angular_velocity_xyz.y:+5.2f}rad/s",
                    style="bright_green",
                )
            )
        else:
            lines.append(Text("Steer -- (no extended data)", style="grey50"))
        lines.append(
            Text(
                f"RideH {frame.ride_height_mm:5.0f}mm  road dist {frame.road_plane_distance:+.2f}m  "
                f"car {frame.car_id}  pkt {frame.packet_expansion}",
                style="grey70",
            )
        )
        if not compact:
            av = frame.angular_velocity_xyz
            vel = frame.velocity_xyz
            speed_ms = math.sqrt(vel.x ** 2 + vel.y ** 2 + vel.z ** 2)
            lines.append(Text(f"Angular P{av.x:+.2f} Y{av.y:+.2f} R{av.z:+.2f}rad/s  |V| {speed_ms:.1f}m/s", style="grey50"))
        return _panel(Group(*lines), title="Dynamics / Steering", border_style="bright_yellow")


class PowertrainBlock(Static):
    """Numeric values the game shows only as bars, or not at all."""

    def render_block(self, frame: TelemetryFrame | None, snap: RuntimeState, cfg: AppConfig, compact: bool = False):
        title = "Powertrain — numeric"
        if not frame:
            lines = [Text("No data", style="dim")] + [Text("")] * (4 if compact else 5)
            return _panel(Group(*lines), title=title, border_style="green")
        if frame.has_turbo:
            boost = f"Boost {frame.boost_kpa:+6.1f}kPa ({frame.boost_kpa / 100:+.2f}bar)  {induction_state(frame)}"
        else:
            boost = "Boost -- (NA)"
        lines = [Text(f"{boost}  estVmax {frame.est_top_speed}km/h", style="cyan")]
        lines.append(
            Text(
                f"Oil {frame.oil_pressure_bar:4.1f}bar {frame.oil_temp_c:5.0f}°C   "
                f"Water {frame.water_temp_c:5.0f}°C",
                style="yellow3",
            )
        )
        if frame.is_ev:
            cur = snap.ev_last_charge if frame.fuel_or_charge <= 0 and snap.ev_last_charge > 0 else frame.fuel_or_charge
            peak = snap.ev_peak_charge if snap.ev_peak_charge > 0 else cur
            pct = cur / peak * 100.0 if peak > 0 else 0.0
            lines.append(Text(f"Charge {cur:5.1f}kWh  session peak {peak:5.1f}kWh  {pct:.0f}%", style="bright_green"))
        else:
            cap = frame.fuel_capacity
            pct = frame.fuel_or_charge / cap * 100.0 if cap > 0 else 0.0
            low = pct <= float(cfg.thresholds.get("fuel", {}).get("low_percent", 15.0))
            lines.append(
                Text(
                    f"Fuel {frame.fuel_or_charge:5.1f}/{cap:5.1f}L  {pct:.0f}%",
                    style="bold red" if low else "green",
                )
            )
        clutch_pct = frame.clutch * 100.0 if frame.clutch <= 1.5 else frame.clutch
        clutch_slip = frame.rpm - frame.rpm_after_clutch
        lines.append(
            Text(
                f"Clutch pedal {clutch_pct:5.1f}%  engaged {frame.clutch_engaged:.2f}  "
                f"slip {clutch_slip:+6.0f}rpm",
                style="blue",
            )
        )
        ratio = (
            f"{frame.gear_ratios[frame.gear - 1]:.3f}"
            if 1 <= frame.gear <= len(frame.gear_ratios) and frame.gear_ratios[frame.gear - 1] > 0
            else "N/A"
        )
        lines.append(
            Text(
                f"Shift {frame.rev_warning or '--'}rpm  Limit {frame.rev_limiter or '--'}rpm  "
                f"ratio {ratio}  final {frame.gear_ratio_unknown:.3f}",
                style="grey70",
            )
        )
        if not compact:
            ratios = " ".join(f"{r:.2f}" if r > 0 else "--" for r in frame.gear_ratios)
            lines.append(Text(f"Ratios {ratios}", style="grey50"))
        return _panel(Group(*lines), title=title, border_style="green")


class DashboardPane(ScrollableContainer):
    def __init__(self, config: AppConfig, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.config = config
        self.reference = ReferenceBlock()
        self.tyres = TyresBlock()
        self.drive = DriveBlock()
        self.dynamics = DynamicsBlock()
        self.powertrain = PowertrainBlock()

    def compose(self) -> ComposeResult:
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
        self.reference.update(self.reference.render_block(frame, snap, cfg, compact=compact))
        self.tyres.update(self.tyres.render_block(frame, snap, cfg, compact=compact))
        self.drive.update(self.drive.render_block(frame, snap, cfg, compact=compact))
        self.dynamics.update(self.dynamics.render_block(frame, snap, cfg, compact=compact))
        self.powertrain.update(self.powertrain.render_block(frame, snap, cfg, compact=compact))
