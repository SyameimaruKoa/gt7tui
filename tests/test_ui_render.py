from __future__ import annotations

import io
import time
import unittest

from rich.console import Console

from gt7tui.config import build_config
from gt7tui.core.decoder import TelemetryFrame, TyreWheel
from gt7tui.core.state import RuntimeState
from gt7tui.tui.app import GT7App
from gt7tui.tui.widgets.dashboard import (
    DriveBlock,
    DynamicsBlock,
    PowertrainBlock,
    ReferenceBlock,
    TyresBlock,
    _gear_text,
)
from gt7tui.tui.widgets.status import StatusBar


def render_text(renderable, width: int = 90) -> str:
    console = Console(file=io.StringIO(), width=width, legacy_windows=False)
    console.print(renderable)
    return console.file.getvalue()


def sample_frame() -> TelemetryFrame:
    tyre = lambda temp, slip: TyreWheel(
        temp_c=temp, diameter_m=0.64, speed_kph=100.0 * slip,
        slip_ratio=slip, suspension=0.24,
    )
    return TelemetryFrame(
        packet_id=42, current_lap=2, total_laps=5, best_lap_ms=90000,
        last_lap_ms=90120, position=3, total_positions=16, car_id=1234,
        throttle=80.0, brake=0.0, clutch=0.0, clutch_engaged=1.0,
        rpm=6500.0, rpm_after_clutch=6400.0, speed_kph=100.0,
        gear=10, suggested_gear=9, boost_kpa=82.0, has_turbo=True,
        rev_warning=6800, rev_limiter=7400, est_top_speed=265,
        fuel_capacity=60.0, fuel_or_charge=42.3, is_ev=False,
        oil_temp_c=102.0, water_temp_c=91.0, oil_pressure_bar=4.8,
        ride_height_mm=110.0,
        tyres={"FL": tyre(92, 1.01), "FR": tyre(93, 1.02),
               "RL": tyre(88, 1.06), "RR": tyre(89, 1.07)},
        gear_ratios=[3.2, 2.1, 1.6, 1.3, 1.1, 0.95, 0.85, 0.78],
        gear_ratio_unknown=4.1,
        wheel_rotation_rad=0.42, steering_rate=0.8,
        sway=12.0, heave=1.0, surge=-8.0,
        throttle_filtered=160, brake_filtered=0,
        car_type=1, energy_recovery=0.42, engine_output=0.87,
        energy_recovery_flag=1, motor_outputs=(0.1, 0.1, 0.3, 0.3),
        packet_expansion="0x158", flags_8e=0x01, flags_8f=0x08,
    )


class GearTextTest(unittest.TestCase):
    def test_all_gears(self):
        self.assertEqual([_gear_text(g) for g in (0, 1, 8, 9, 10, 15)],
                         ["R", "1", "8", "9", "10", "N"])


class HiddenInfoPanelsTest(unittest.TestCase):
    def setUp(self):
        self.cfg = build_config(cli={"mode": "demo"})
        self.frame = sample_frame()
        self.snap = RuntimeState(
            frame=self.frame, connected=True, last_packet_time=time.time(),
            layout_counts={"AWD?": 40, "RWD": 60}, layout_total=100,
        )

    def test_reference_is_one_line_context(self):
        text = render_text(ReferenceBlock().render_block(self.frame, self.snap, self.cfg))
        self.assertIn("Gear 10", text)
        self.assertIn("100 km/h", text)

    def test_tyres_show_temp_slip_delta_suspension(self):
        text = render_text(TyresBlock().render_block(
            self.frame, self.snap, self.cfg, width=100, height=25), width=100)
        for needle in ("92°C", "1.01", "+1.0", "+0mm", "Balance", "█", "░"):
            self.assertIn(needle, text)

    def test_drive_shows_layout_intervention_electric(self):
        text = render_text(DriveBlock().render_block(
            self.frame, self.snap, self.cfg, width=100, height=25), width=100)
        for needle in ("Layout", "F slip", "1.015", "Hist", "TCS", "ASSIST",
                       "Motors", "THR in", "█"):
            self.assertIn(needle, text)

    def test_dynamics_shows_steering_degrees(self):
        text = render_text(DynamicsBlock().render_block(
            self.frame, self.snap, self.cfg, width=100, height=18), width=100)
        self.assertIn("-24°", text)  # telemetry + = left, display + = right
        self.assertIn("RideH   110mm", text)
        self.assertIn("●", text)  # G map dot

    def test_powertrain_shows_numeric_hidden_values(self):
        text = render_text(PowertrainBlock().render_block(
            self.frame, self.snap, self.cfg, width=100, height=18), width=100)
        # Oil/water temp bars removed: constant 110/85C in all captures.
        for needle in ("+82.0kPa", "4.8bar",
                       "42.3/ 60.0L", "slip   +100rpm", "Shift 6800rpm", "█"):
            self.assertIn(needle, text)

    def test_flag_lamps_and_warnings(self):
        frame = sample_frame()
        frame.flags_8e = 0x01 | 0x40 | 0x20 | 0x02  # Racing+Handbrake+RevLimit+Paused
        frame.flags_8f = 0x08 | 0x04  # TCS+ASM
        frame.tyres["FL"].slip_ratio = 0.80  # locked
        frame.tyres["RR"].slip_ratio = 1.30  # spinning
        frame.oil_pressure_bar = 0.5
        frame.water_temp_c = 125.0
        frame.fuel_or_charge = 5.0
        snap = RuntimeState(frame=frame, connected=True,
                            last_packet_time=time.time())
        drive = render_text(DriveBlock().render_block(
            frame, snap, self.cfg, width=100, height=25), width=100)
        for needle in ("TCS", "ASM", "HB", "REV", "PAUSE"):
            self.assertIn(needle, drive)
        tyres = render_text(TyresBlock().render_block(
            frame, snap, self.cfg, width=100, height=25), width=100)
        self.assertIn("LOCK", tyres)
        self.assertIn("SPIN", tyres)
        power = render_text(PowertrainBlock().render_block(
            frame, snap, self.cfg, width=100, height=18), width=100)
        for needle in ("LOW OILP", "LOW FUEL"):
            self.assertIn(needle, power)
        ref = render_text(ReferenceBlock().render_block(
            frame, snap, self.cfg, width=200), width=200)
        self.assertIn("PAUSED", ref)
        self.assertIn("LIMIT", ref)

    def test_stale_panels_are_marked(self):
        # Always-on/stream: old values must not look live.
        for block in (TyresBlock(), DriveBlock(), DynamicsBlock(),
                      PowertrainBlock()):
            text = render_text(block.render_block(
                self.frame, self.snap, self.cfg, width=100, height=25,
                stale_age=12.0), width=100)
            self.assertIn("STALE 12s", text)
        text = render_text(ReferenceBlock().render_block(
            self.frame, self.snap, self.cfg, width=200, stale_age=12.0),
            width=200)
        self.assertIn("STALE 12.0s", text)

    def test_no_frame_panels_keep_fixed_height(self):
        empty = RuntimeState()
        for block in (TyresBlock(), DriveBlock(), DynamicsBlock(), PowertrainBlock()):
            with_frame = render_text(block.render_block(
                self.frame, self.snap, self.cfg, width=100, height=25), width=100)
            without = render_text(block.render_block(
                None, empty, self.cfg, width=100, height=25), width=100)
            self.assertEqual(len(with_frame.splitlines()), len(without.splitlines()))


class MotorLatchTest(unittest.TestCase):
    """Once motors have been shown for a car they stay shown at zero
    until the car changes (real capture: motors all-zero in 81% of
    frames, which made the rows flicker to "not reported")."""

    def test_motors_latched_per_car(self):
        cfg = build_config(cli={"mode": "demo"})
        snap = RuntimeState(connected=True, last_packet_time=time.time())
        block = DriveBlock()
        frame = sample_frame()
        frame.car_id = 3510
        frame.motor_outputs = (1.0, 1.0, 0.0, 0.0)
        text = render_text(block.render_block(frame, snap, cfg, width=96, height=24))
        self.assertIn("M0", text)
        frame.motor_outputs = (0.0, 0.0, 0.0, 0.0)  # idle, same car
        text = render_text(block.render_block(frame, snap, cfg, width=96, height=24))
        self.assertIn("M0", text)
        self.assertNotIn("not reported", text)
        frame.car_id = 9999  # car changed: latch resets
        text = render_text(block.render_block(frame, snap, cfg, width=96, height=24))
        self.assertIn("not reported", text)


class LayoutAuditTest(unittest.TestCase):
    """Rendered panels must be exactly their allotted height at every
    size: extra lines mean content wrapped inside the panel (the layout
    breakage seen on a real FHD terminal)."""

    def test_no_wrapping_at_any_size(self):
        cfg = build_config(cli={"mode": "demo"})
        frame = sample_frame()
        frame.flags_8e = 0xFF
        frame.flags_8f = 0x0F
        frame.tyres["FL"].slip_ratio = 0.80
        frame.oil_pressure_bar = 0.5
        frame.fuel_or_charge = 3.0
        snap = RuntimeState(
            frame=frame, connected=True, last_packet_time=time.time(),
            layout_counts={"AWD": 30, "AWD?": 20, "RWD": 40, "FWD": 5,
                           "COAST": 5},
            layout_total=100, layout_throttle={"AWD": 2400.0},
            layout_speed={"AWD": 3600.0}, g_lateral=1.8,
            g_longitudinal=-1.5)
        # (terminal width, panel width, drive/tyres height, dynamics/power height)
        sizes = [(240, 120, 28, 20), (200, 100, 25, 18), (192, 96, 24, 17),
                 (180, 90, 22, 16), (160, 80, 22, 16), (144, 72, 19, 14),
                 (120, 60, 17, 12)]
        for term_w, pw, dh, ph in sizes:
            blocks = [(ReferenceBlock(), term_w, 3), (TyresBlock(), pw, dh),
                      (DriveBlock(), pw, dh), (DynamicsBlock(), pw, ph),
                      (PowertrainBlock(), pw, ph)]
            for block, w, h in blocks:
                text = render_text(block.render_block(
                    frame, snap, cfg, width=w, height=h), width=w)
                self.assertEqual(
                    len(text.rstrip("\n").splitlines()), h,
                    f"{type(block).__name__} wraps at terminal {term_w}")


class StatusBarTest(unittest.TestCase):
    def test_stale_is_not_recv(self):
        cfg = build_config(cli={"mode": "live", "ps_ip": "192.168.1.50"})
        snap = RuntimeState(frame=sample_frame(), connected=True,
                            last_packet_time=time.time() - 9.0, source="live")
        text = StatusBar().render_text(snap, cfg).plain
        self.assertIn("STALE", text)
        self.assertNotIn("RECV", text)

    def test_fresh_recv_and_drop_only_when_present(self):
        cfg = build_config(cli={"mode": "live", "ps_ip": "192.168.1.50"})
        snap = RuntimeState(frame=sample_frame(), connected=True,
                            last_packet_time=time.time(), source="live")
        text = StatusBar().render_text(snap, cfg).plain
        self.assertIn("RECV", text)
        self.assertNotIn("DROP", text)
        self.assertNotIn("PKT", text)


class AppModesTest(unittest.IsolatedAsyncioTestCase):
    async def test_demo_tabs_help_and_sizes(self):
        for width, height in ((200, 50), (160, 45), (120, 36), (80, 30)):
            cfg = build_config(cli={"mode": "demo"})
            app = GT7App(cfg)
            async with app.run_test(size=(width, height)) as pilot:
                await pilot.pause(0.5)
                tabs = app.query_one("#main-tabs")
                self.assertEqual(tabs.active, "tab-dashboard")
                if width >= 120:
                    dashboard = app.query_one("#dashboard-root")
                    self.assertEqual(dashboard.max_scroll_y, 0,
                                     f"overview scrolls at {width}x{height}")
                if width != 200:
                    continue
                for key, tab in (("2", "tab-tyres"), ("3", "tab-detail"), ("1", "tab-dashboard")):
                    await pilot.press(key)
                    await pilot.pause(0.2)
                    self.assertEqual(tabs.active, tab)
                await pilot.press("?")
                await pilot.pause(0.1)
                self.assertTrue(app.query_one("#help-panel").display)
                await pilot.press("escape")
                await pilot.pause(0.1)
                self.assertFalse(app.query_one("#help-panel").display)

    async def test_stream_mode_hides_chrome(self):
        cfg = build_config(cli={"mode": "demo", "stream": True})
        self.assertTrue(cfg.stream)
        app = GT7App(cfg)
        async with app.run_test(size=(200, 50)) as pilot:
            await pilot.pause(0.5)
            self.assertTrue(app.screen.has_class("stream"))
            self.assertFalse(app.query_one("Footer").display)
            dashboard = app.query_one("#dashboard-root")
            self.assertEqual(dashboard.max_scroll_y, 0)


if __name__ == "__main__":
    unittest.main()


class SignConventionTest(unittest.TestCase):
    """Signs verified on a 226k-frame real capture (2026-12-23):
    telemetry steering/yaw are + = left, display is + = right;
    G is car-frame (+lat = right turn, +long = accelerating)."""

    def test_steering_display_right_positive(self):
        cfg = build_config(cli={"mode": "demo"})
        snap = RuntimeState(connected=True, last_packet_time=time.time())
        frame = sample_frame()
        frame.wheel_rotation_rad = -0.5  # right turn in telemetry sign
        text = render_text(DynamicsBlock().render_block(
            frame, snap, cfg, width=96, height=18))
        self.assertIn("+29°", text)

    def test_g_car_frame(self):
        from gt7tui.core.decoder import TelemetryFrame, Vector3
        from gt7tui.core.state import StateStore
        store = StateStore()
        # Heading south (+z), then veering west (-x): a right turn.
        for i, v in enumerate([(0.0, 0.0, 20.0), (-1.0, 0.0, 20.0),
                               (-2.0, 0.0, 20.0), (-3.0, 0.0, 20.0)]):
            frame = TelemetryFrame(car_id=1, packet_id=i,
                                   velocity_xyz=Vector3(*v))
            store.update_frame(frame, packet_ts=i * 0.1)
        snap = store.snapshot()
        self.assertGreater(snap.g_lateral, 0.1)  # right turn = +lat
