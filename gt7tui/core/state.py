from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

from .decoder import TelemetryFrame, drivetrain_layout


@dataclass
class RuntimeState:
    frame: Optional[TelemetryFrame] = None
    connected: bool = False
    waiting: bool = True
    last_packet_time: float = 0.0
    last_packet_id: int = -1
    packets_received: int = 0
    packets_decoded: int = 0
    packets_dropped: int = 0
    last_error: str = ""
    source: str = "live"
    started_at: float = field(default_factory=time.time)

    # lap timing helpers
    current_lap_start_mono: float = 0.0
    current_lap_seen: int = -1
    current_lap_time_s: float = 0.0
    current_car_id: int = -1
    ev_peak_charge: float = 0.0
    ev_last_charge: float = 0.0
    fuel_lap_start: float = -1.0
    fuel_per_lap: float = 0.0
    fuel_lap_history: list[float] = field(default_factory=list)

    # G sensor (derived from velocity delta): lateral, longitudinal, vertical in G
    g_lateral: float = 0.0
    g_longitudinal: float = 0.0
    g_vertical: float = 0.0

    # drivetrain layout statistics
    layout_counts: dict[str, int] = field(default_factory=dict)
    layout_throttle: dict[str, float] = field(default_factory=dict)
    layout_speed: dict[str, float] = field(default_factory=dict)
    layout_total: int = 0
    _prev_velocity: tuple[float, float, float] | None = None
    _last_mono: float = 0.0
    _prev_vel_time: float = 0.0
    # Intervention totals and peak G for the current car/session.
    racing_time_s: float = 0.0
    tcs_time_s: float = 0.0
    asm_time_s: float = 0.0
    tcs_count: int = 0
    asm_count: int = 0
    peak_g_lat: float = 0.0
    peak_g_long: float = 0.0
    _prev_flags_8f: int = 0
    # Session statistics / shift quality / engine uptime.
    full_throttle_time_s: float = 0.0
    brake_time_s: float = 0.0
    coast_time_s: float = 0.0
    both_pedals_time_s: float = 0.0
    distance_km: float = 0.0
    engine_on_time_s: float = 0.0
    shift_count: int = 0
    shift_rpm_delta_sum: float = 0.0
    _prev_gear: int = 0
    _prev_rpm: float = 0.0
    # Live delta vs best lap by arc length, and fuel burn rate.
    lap_arc_m: float = 0.0
    lap_delta_s: float | None = None
    lap_progress: float | None = None
    fuel_rate_l_min: float = 0.0
    _lap_samples: list = field(default_factory=list)
    _best_samples: list = field(default_factory=list)
    _best_lap_time_s: float = 0.0
    _prev_pos: tuple | None = None
    _prev_fuel: float = -1.0
    _fuel_hist: list = field(default_factory=list)
    _lap_start_vel_time: float = 0.0
    in_pit: bool = False
    _stopped_since: float = 0.0
    _pit_fuel_start: float = -1.0
    _lap_had_pit: bool = False


class StateStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state = RuntimeState()

    def update_frame(self, frame: TelemetryFrame, current_lap_time_s: float | None = None, packet_ts: float | None = None) -> None:
        now = time.time()
        mono = time.monotonic()
        with self._lock:
            st = self._state
            st.frame = frame
            st.connected = True
            st.waiting = False
            st.last_packet_time = now
            st.last_packet_id = frame.packet_id
            st.packets_decoded += 1
            st.last_error = ""
            # Reset per-car accumulators when the car/session changes, so stats
            # never mix data from different cars or races.
            if st.current_car_id != frame.car_id:
                st.current_car_id = frame.car_id
                st.ev_peak_charge = 0.0
                st.ev_last_charge = 0.0
                st.fuel_lap_start = -1.0
                st.fuel_per_lap = 0.0
                st.fuel_lap_history = []
                st.layout_counts = {}
                st.layout_throttle = {}
                st.layout_speed = {}
                st.layout_total = 0
                st._prev_velocity = None
                st._prev_vel_time = 0.0
                st.g_lateral = 0.0
                st.g_longitudinal = 0.0
                st.g_vertical = 0.0
                st.racing_time_s = 0.0
                st.tcs_time_s = 0.0
                st.asm_time_s = 0.0
                st.tcs_count = 0
                st.asm_count = 0
                st.peak_g_lat = 0.0
                st.peak_g_long = 0.0
                st._prev_flags_8f = 0
                st.full_throttle_time_s = 0.0
                st.brake_time_s = 0.0
                st.coast_time_s = 0.0
                st.both_pedals_time_s = 0.0
                st.distance_km = 0.0
                st.engine_on_time_s = 0.0
                st.shift_count = 0
                st.shift_rpm_delta_sum = 0.0
                st._prev_gear = 0
                st._prev_rpm = 0.0
                st.lap_arc_m = 0.0
                st.lap_delta_s = None
                st.lap_progress = (min(st.lap_arc_m / st._best_samples[-1][0], 1.0)
                                   if st._best_samples and st._best_samples[-1][0] > 500.0 else None)
                st.fuel_rate_l_min = 0.0
                st._lap_samples = []
                st._best_samples = []
                st._best_lap_time_s = 0.0
                st._prev_pos = None
                st._prev_fuel = -1.0
                st._fuel_hist = []
            # EV charge jumps at session boundaries (0->80->192 in real
            # captures); a jump means a new session, so reset the peak
            # instead of carrying a stale denominator across sessions.
            if frame.is_ev and st.ev_last_charge > 0 and abs(
                    frame.fuel_or_charge - st.ev_last_charge) > 5.0:
                st.ev_peak_charge = 0.0
            # EV battery: track peak charge this session to derive SOC
            if frame.is_ev:
                if frame.fuel_or_charge > st.ev_peak_charge:
                    st.ev_peak_charge = frame.fuel_or_charge
                if frame.fuel_or_charge > 0:
                    st.ev_last_charge = frame.fuel_or_charge
            # Fuel use per lap (real captures: 3.6-21.9 L/lap when
            # consumption is on, exactly 0 when off). Only a completed
            # lap with a real drop counts.
            if frame.current_lap > 0:
                if st.fuel_lap_start < 0 or frame.current_lap != st.current_lap_seen:
                    if st.fuel_lap_start > 0:
                        used = st.fuel_lap_start - frame.fuel_or_charge
                        # EV capacity is 0; bound by lap-start charge.
                        limit = (0.8 * st.fuel_lap_start if frame.is_ev
                                 else 0.25 * max(frame.fuel_capacity, 1.0))
                        if (0.5 < used < limit
                                and not st._lap_had_pit):
                            # Median over completed laps: partial laps
                            # (pit, session edges) would skew a single
                            # reading (seen 1.1-21.9 in one capture).
                            st.fuel_lap_history = (
                                st.fuel_lap_history + [used])[-5:]
                            hist = sorted(st.fuel_lap_history)
                            st.fuel_per_lap = hist[len(hist) // 2]
                    st.fuel_lap_start = frame.fuel_or_charge
                    st._lap_had_pit = st.in_pit
            # Pit detection: stopped for >3s after having raced, or
            # fuel rising while stopped. Start grid: lap<=1 and no
            # racing time yet, so not pit.
            if frame.speed_kph < 1.0 and (st.racing_time_s > 30.0 or frame.current_lap > 1):
                if st._stopped_since == 0.0:
                    st._stopped_since = mono
                    st._pit_fuel_start = frame.fuel_or_charge
                fuel_rising = frame.fuel_or_charge > st._pit_fuel_start + 0.5
                if mono - st._stopped_since > 3.0 or fuel_rising:
                    st.in_pit = True
                    st._lap_had_pit = True
            elif frame.speed_kph > 20.0:
                st.in_pit = False
                st._stopped_since = 0.0
            # Drivetrain layout statistics (on-demand AWD detection)
            lay = drivetrain_layout(frame)
            st.layout_counts[lay] = st.layout_counts.get(lay, 0) + 1
            st.layout_throttle[lay] = st.layout_throttle.get(lay, 0.0) + frame.throttle
            st.layout_speed[lay] = st.layout_speed.get(lay, 0.0) + frame.speed_kph
            st.layout_total += 1
            # G sensor: differentiate velocity. Use packet timestamp when replay provides it,
            # otherwise wall clock. Guard against noise / duplicated packets.
            v = (frame.velocity_xyz.x, frame.velocity_xyz.y, frame.velocity_xyz.z)
            vel_time = packet_ts if packet_ts is not None else now
            if st._prev_velocity is not None:
                dt = vel_time - st._prev_vel_time
                if 0.001 < dt < 0.5:
                    # Car-frame G. World-axis deltas rotate with the car's
                    # heading, which made the G map flip depending on the
                    # course direction (verified on a 226k-frame capture).
                    # GT7 world: +x east, +y up, +z south, so heading
                    # atan2(vx, vz) increases turning LEFT.
                    # Convention: g_lateral + = right turn, g_longitudinal
                    # + = accelerating.
                    pv = st._prev_velocity
                    speed_prev = math.hypot(pv[0], pv[2])
                    speed_now = math.hypot(v[0], v[2])
                    long_acc = (speed_now - speed_prev) / dt
                    if speed_prev > 3.0 and speed_now > 3.0:
                        heading_prev = math.atan2(pv[0], pv[2])
                        heading_now = math.atan2(v[0], v[2])
                        d_heading = math.atan2(
                            math.sin(heading_now - heading_prev),
                            math.cos(heading_now - heading_prev))
                        lat_acc = -speed_now * d_heading / dt
                    else:
                        lat_acc = 0.0
                    vert_acc = (v[1] - pv[1]) / dt
                    # Light smoothing only - favour live responsiveness over jitter
                    # suppression; clamp implausible spikes.
                    def smooth_g(prev: float, raw: float) -> float:
                        raw = max(-5.0, min(5.0, raw))
                        val = prev * 0.35 + raw * 0.65
                        delta = max(-2.0, min(2.0, val - prev))
                        return max(-5.0, min(5.0, prev + delta))
                    st.g_longitudinal = smooth_g(st.g_longitudinal, long_acc / 9.81)
                    st.g_lateral = smooth_g(st.g_lateral, lat_acc / 9.81)
                    st.g_vertical = smooth_g(st.g_vertical, vert_acc / 9.81)
            # Intervention totals: only while racing (lap>0, not paused,
            # not menu). dt from packet timestamps when replaying.
            if frame.current_lap > 0 and not frame.flags_8e & 0x02:
                dt_stat = vel_time - st._prev_vel_time if st._prev_velocity else 0.0
                if 0.0 < dt_stat < 0.5:
                    st.racing_time_s += dt_stat
                    if frame.flags_8f & 0x08:
                        st.tcs_time_s += dt_stat
                    if frame.flags_8f & 0x04:
                        st.asm_time_s += dt_stat
                if frame.flags_8f & 0x08 and not st._prev_flags_8f & 0x08:
                    st.tcs_count += 1
                if frame.flags_8f & 0x04 and not st._prev_flags_8f & 0x04:
                    st.asm_count += 1
                # Peak from sway/surge raw, not derived G: the derived
                # value is spiky and hits its 5g clamp in every capture
                # (p99 already 3.4-5.0), so its peak carries no signal.
                st.peak_g_lat = max(st.peak_g_lat, abs(frame.sway or 0.0))
                st.peak_g_long = max(st.peak_g_long, abs(frame.surge or 0.0))
                if 0.0 < dt_stat < 0.5:
                    if frame.throttle > 95:
                        st.full_throttle_time_s += dt_stat
                    if frame.brake > 5:
                        st.brake_time_s += dt_stat
                    if frame.throttle < 5 and frame.brake < 5:
                        st.coast_time_s += dt_stat
                    if frame.throttle > 5 and frame.brake > 5:
                        st.both_pedals_time_s += dt_stat
                    st.distance_km += frame.speed_kph / 3600.0 * dt_stat
                    if (not frame.is_ev and (
                            (frame.engine_output or 0.0) > 0.05
                            or frame.oil_pressure_bar >= 1.5)):
                        st.engine_on_time_s += dt_stat
                # Upshift quality: rpm at the shift vs the rev-warning
                # point (real captures: median -64..-478 rpm).
                if (st._prev_gear > 0 and frame.gear == st._prev_gear + 1
                        and frame.rev_warning > 0):
                    st.shift_count += 1
                    st.shift_rpm_delta_sum += st._prev_rpm - frame.rev_warning
                st._prev_gear = frame.gear
                st._prev_rpm = frame.rpm
            # Arc-length delta vs the best completed lap. Samples are
            # (arc_m, lap_time_s) at ~10 m spacing; lap time comes
            # from the packet clock so replay works too.
            pos = (frame.position_xyz.x, frame.position_xyz.z)
            if frame.current_lap > 0 and not frame.flags_8e & 0x02:
                if st._prev_pos is not None:
                    step = math.hypot(pos[0] - st._prev_pos[0],
                                      pos[1] - st._prev_pos[1])
                    if step < 5.0:
                        st.lap_arc_m += step
                lap_t = vel_time - st._lap_start_vel_time
                if not st._lap_samples or st.lap_arc_m - st._lap_samples[-1][0] >= 10.0:
                    st._lap_samples.append((st.lap_arc_m, lap_t))
                st.lap_delta_s = None
                if st._best_samples and st.lap_arc_m > 50.0:
                    bs = st._best_samples
                    if st.lap_arc_m <= bs[-1][0]:
                        lo, hi = 0, len(bs) - 1
                        while lo < hi:
                            mid = (lo + hi) // 2
                            if bs[mid][0] < st.lap_arc_m:
                                lo = mid + 1
                            else:
                                hi = mid
                        if lo > 0:
                            a0, t0s = bs[lo - 1]
                            a1, t1s = bs[lo]
                            frac = (st.lap_arc_m - a0) / max(a1 - a0, 1e-9)
                            st.lap_delta_s = lap_t - (t0s + frac * (t1s - t0s))
                # Fuel burn rate over a trailing window. Fuel drops
                # in discrete steps, so per-frame rates spike far
                # past any sane cap and were all rejected (rate
                # stayed 0 in a real EV consumption race).
                if st._prev_fuel >= 0 and frame.fuel_or_charge > st._prev_fuel + 2.0:
                    # Refuel/charge jump: stale rate is meaningless.
                    st.fuel_rate_l_min = 0.0
                    st._fuel_hist = []
                st._fuel_hist.append((vel_time, frame.fuel_or_charge))
                while st._fuel_hist and vel_time - st._fuel_hist[0][0] > 8.0:
                    st._fuel_hist.pop(0)
                if st._fuel_hist:
                    t0, f0 = st._fuel_hist[0]
                    if vel_time - t0 > 3.0:
                        rate = (f0 - frame.fuel_or_charge) / (vel_time - t0) * 60.0
                        st.fuel_rate_l_min = max(0.0, rate)
                st._prev_fuel = frame.fuel_or_charge
            st._prev_pos = pos
            st._prev_flags_8f = frame.flags_8f
            st._prev_velocity = v
            st._prev_vel_time = vel_time
            # lap timing. While the Paused flag is set the game repeats a
            # frozen frame (verified on real captures: position/speed
            # identical for 71 s), so shift the lap start forward instead
            # of letting the current-lap clock run through the pause.
            if frame.flags_8e & 0x02 and st.current_lap_start_mono:
                st.current_lap_start_mono += mono - st._last_mono
            st._last_mono = mono
            if frame.current_lap > 0:
                if frame.current_lap != st.current_lap_seen:
                    # Finalise the completed lap as delta reference if
                    # it is the fastest seen (arc length is stable to
                    # ~0.9% lap to lap on real captures).
                    done_t = vel_time - st._lap_start_vel_time
                    if (st._lap_samples and st.lap_arc_m > 500.0
                            and (st._best_lap_time_s == 0.0
                                 or done_t < st._best_lap_time_s)):
                        st._best_samples = st._lap_samples
                        st._best_lap_time_s = done_t
                    st._lap_samples = []
                    st.lap_arc_m = 0.0
                    st.lap_delta_s = None
                    st._lap_start_vel_time = vel_time
                    st.current_lap_seen = frame.current_lap
                    st.current_lap_start_mono = mono
                    st.current_lap_time_s = max(0.0, float(current_lap_time_s or 0.0))
                else:
                    if current_lap_time_s is not None:
                        st.current_lap_time_s = max(0.0, float(current_lap_time_s))
                    else:
                        st.current_lap_time_s = max(0.0, mono - st.current_lap_start_mono)
            else:
                st.current_lap_seen = frame.current_lap
                st.current_lap_start_mono = 0.0
                st.current_lap_time_s = 0.0

    def mark_packet(self) -> None:
        with self._lock:
            self._state.packets_received += 1

    def mark_dropped(self) -> None:
        with self._lock:
            self._state.packets_dropped += 1

    def mark_waiting(self, error: str = "") -> None:
        with self._lock:
            self._state.waiting = True
            self._state.connected = False
            if error:
                self._state.last_error = error

    def set_error(self, error: str) -> None:
        with self._lock:
            self._state.last_error = error

    def set_source(self, source: str) -> None:
        with self._lock:
            self._state.source = source

    def snapshot(self) -> RuntimeState:
        with self._lock:
            st = self._state
            return RuntimeState(
                frame=st.frame,
                connected=st.connected,
                waiting=st.waiting,
                last_packet_time=st.last_packet_time,
                last_packet_id=st.last_packet_id,
                packets_received=st.packets_received,
                packets_decoded=st.packets_decoded,
                packets_dropped=st.packets_dropped,
                last_error=st.last_error,
                source=st.source,
                started_at=st.started_at,
                current_lap_start_mono=st.current_lap_start_mono,
                current_lap_seen=st.current_lap_seen,
                current_lap_time_s=st.current_lap_time_s,
                current_car_id=st.current_car_id,
                ev_peak_charge=st.ev_peak_charge,
                ev_last_charge=st.ev_last_charge,
                fuel_lap_start=st.fuel_lap_start,
                fuel_per_lap=st.fuel_per_lap,
                fuel_lap_history=list(st.fuel_lap_history),
                g_lateral=st.g_lateral,
                g_longitudinal=st.g_longitudinal,
                g_vertical=st.g_vertical,
                racing_time_s=st.racing_time_s,
                full_throttle_time_s=st.full_throttle_time_s,
                brake_time_s=st.brake_time_s,
                coast_time_s=st.coast_time_s,
                both_pedals_time_s=st.both_pedals_time_s,
                distance_km=st.distance_km,
                engine_on_time_s=st.engine_on_time_s,
                shift_count=st.shift_count,
                shift_rpm_delta_sum=st.shift_rpm_delta_sum,
                lap_arc_m=st.lap_arc_m,
                lap_delta_s=st.lap_delta_s,
                lap_progress=st.lap_progress,
                fuel_rate_l_min=st.fuel_rate_l_min,
                in_pit=st.in_pit,
                tcs_time_s=st.tcs_time_s,
                asm_time_s=st.asm_time_s,
                tcs_count=st.tcs_count,
                asm_count=st.asm_count,
                peak_g_lat=st.peak_g_lat,
                peak_g_long=st.peak_g_long,
                layout_counts=dict(st.layout_counts),
                layout_throttle=dict(st.layout_throttle),
                layout_speed=dict(st.layout_speed),
                layout_total=st.layout_total,
                _prev_velocity=st._prev_velocity,
                _prev_vel_time=st._prev_vel_time,
            )
