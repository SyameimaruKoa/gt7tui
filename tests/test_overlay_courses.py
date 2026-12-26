from __future__ import annotations

import json
import math
import os
import tempfile
import unittest
from types import SimpleNamespace

from gt7tui import courses, overlay
from gt7tui.core.capture import CaptureReader, CaptureWriter


def frame(x, z, car=1, y=0.0):
    return SimpleNamespace(
        car_id=car,
        position_xyz=SimpleNamespace(x=x, z=z, y=y))


def loop_points(variant=False, start=0.7, span=2 * math.pi + 0.9):
    pts = []
    a = start
    while a < start + span:
        bump = max(0.0, 1.0 - abs((a % (2 * math.pi)) - 0.72) / 0.35)
        r = 500 + (150 * bump if variant else 0)
        pts.append((r * math.cos(a), r * math.sin(a), 0.0))
        a += 0.03
    return pts


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class CourseStoreTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.td.name, "courses.json")
        self.clock = FakeClock()
        self.store = courses.CourseStore(self.path, clock=self.clock)

    def tearDown(self):
        self.td.cleanup()

    def drive(self, pts, store=None):
        store = store or self.store
        for x, z, y in pts:
            self.clock.t += 0.2
            store.update(frame(x, z, y=y))
        return store

    def saved(self):
        with open(self.path, encoding="utf-8") as f:
            return json.load(f)

    def test_course_file_inside_project_folder(self):
        project = os.path.dirname(os.path.dirname(
            os.path.abspath(courses.__file__)))
        self.assertEqual(os.path.dirname(courses.COURSE_FILE), project)
        self.assertNotEqual(os.path.dirname(courses.COURSE_FILE),
                            os.path.expanduser("~"))

    def test_learn_variant_diff_and_switch_back(self):
        # Learn base layout A.
        self.drive(loop_points(start=0.0, span=2 * 3.141592653589793))
        self.assertTrue(self.store.frozen)
        self.assertEqual(len(self.saved()), 1)
        self.assertIn("trail", self.saved()[0])

        # Switch to variant B: deviation, learn, save as diff.
        self.drive(loop_points(variant=True, start=0.0))
        self.assertTrue(self.store.frozen)
        entries = self.saved()
        self.assertEqual(len(entries), 2)
        variant = entries[1]
        self.assertNotIn("trail", variant)
        self.assertEqual(variant["base"], entries[0]["key"])
        self.assertTrue(variant["diff"])
        recon = self.store.reconstruct(variant)
        self.assertGreater(
            courses.frac_on(loop_points(variant=True), recon, th=25),
            0.95)

        # Back to A: adopted, not relearned.
        self.drive(loop_points(start=0.9, span=2.0))
        self.assertTrue(self.store.frozen)
        self.assertEqual(
            len([e for e in self.saved() if not e["partial"]]), 2)

        # Back to B in a new session (car change clears
        # rejections): adopted, not relearned.
        for x, z, y in loop_points(variant=True, start=2.9, span=2.0):
            self.clock.t += 0.2
            self.store.update(frame(x, z, car=2, y=y))
        self.assertTrue(self.store.frozen)
        self.assertEqual(
            len([e for e in self.saved() if not e["partial"]]), 2)

        # Restart: both layouts still adopted from disk.
        store2 = courses.CourseStore(self.path, clock=self.clock)
        self.drive(loop_points(variant=True, span=2.0), store=store2)
        self.assertTrue(store2.frozen)
        self.assertEqual(
            len([e for e in self.saved() if not e["partial"]]), 2)

    def test_periodic_save_only(self):
        pts = loop_points(span=2.0)
        self.drive(pts[:30])  # 6 s of learning
        self.assertFalse(os.path.exists(self.path))
        self.clock.t += 31
        self.drive(pts[30:40])
        self.assertTrue(os.path.exists(self.path))
        entries = self.saved()
        self.assertEqual(len(entries), 1)
        self.assertTrue(entries[0]["partial"])

    def test_partial_resume_after_restart(self):
        self.drive(loop_points(span=3.0))
        self.clock.t += 31
        self.drive(loop_points(start=3.7, span=0.2))
        self.assertTrue(self.saved()[0]["partial"])
        store2 = courses.CourseStore(self.path, clock=self.clock)
        self.drive(loop_points(start=2.0), store=store2)
        self.assertTrue(store2.frozen)
        entries = self.saved()
        self.assertEqual(len(entries), 1)
        self.assertFalse(entries[0]["partial"])

    def test_open_trail_never_complete(self):
        pts = [(i * 20.0, 0.0, 0.0) for i in range(80)]
        self.assertIsNone(self.store.save_complete(pts))
        self.assertFalse(os.path.exists(self.path))

    def test_corrupt_file_starts_empty(self):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("{not json")
        store = courses.CourseStore(self.path, clock=self.clock)
        self.assertEqual(store.courses, [])

    def test_candidate_size_filter(self):
        self.drive(loop_points())
        big = [(3000 * math.cos(a), 3000 * math.sin(a), 0.0)
               for a in [i * 0.05 for i in range(126)]]
        self.store.courses.append({
            "key": courses.course_key(big),
            "cal": list(courses.bbox(big)), "partial": False,
            "trail": [list(q) for q in big]})
        self.store._recon.clear()
        x, z, _y = loop_points()[10]
        cands = self.store._candidates_at(x, z, 0.0)
        self.assertEqual(len(cands), 1)


class CloseLoopTest(unittest.TestCase):
    def test_rejoin_past_first_point_trims_head(self):
        pts = [(500 * math.cos(a), 500 * math.sin(a), 0.0)
               for a in [i * 0.05 for i in range(140)]]
        closed = courses.close_loop(pts)
        chord = math.hypot(closed[-1][0] - closed[0][0],
                           closed[-1][1] - closed[0][1])
        self.assertLess(chord, 30)
        self.assertLess(len(closed), len(pts))


class TransitionTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.td.name, "courses.json")
        self.clock = FakeClock()
        self.store = courses.CourseStore(self.path, clock=self.clock)

    def tearDown(self):
        self.td.cleanup()

    def drive(self, pts):
        for x, z, y in pts:
            self.clock.t += 0.2
            self.store.update(frame(x, z, y=y))

    def test_deviation_seeds_learning_and_keeps_scale(self):
        self.drive(loop_points(start=0.0, span=2 * 3.141592653589793))
        self.assertTrue(self.store.frozen)
        cal_before = self.store.display_cal
        # Drive the variant until deviation triggers.
        cal = self.store.display_cal
        for x, z, y in loop_points(variant=True, start=0.0, span=1.6):
            self.drive([(x, z, y)])
            cal = self.store.display_cal
            if not self.store.frozen:
                break
        self.assertFalse(self.store.frozen)
        # Learning trail is seeded, not empty: the map can
        # switch to LEARNING immediately.
        self.assertGreaterEqual(len(self.store.trail), 2)
        # Display scale comes from the collected trail, not
        # a union with past layouts (that shrank the map).
        self.assertGreater(cal[0], cal_before[0])

    def test_rotate_loop_starts_on_straight(self):
        pts = [(i * 20.0, 0.0, 0.0) for i in range(20)]
        pts += [(380.0, i * 20.0, 0.0) for i in range(1, 20)]
        pts += [(380.0 - i * 20.0, 380.0, 0.0) for i in range(1, 20)]
        pts += [(0.0, 380.0 - i * 20.0, 0.0) for i in range(1, 20)]
        rotated = courses.rotate_loop(pts)
        self.assertEqual(len(rotated), len(pts))
        # Start point is not a corner.
        self.assertNotIn(rotated[0],
                         [(0.0, 0.0, 0.0), (380.0, 0.0, 0.0),
                          (380.0, 380.0, 0.0), (0.0, 380.0, 0.0)])


class GradeSeparationTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.td.name, "courses.json")
        self.clock = FakeClock()
        self.store = courses.CourseStore(self.path, clock=self.clock)

    def tearDown(self):
        self.td.cleanup()

    def test_same_xz_different_elevation_is_distinct(self):
        lower = loop_points(span=2 * math.pi)
        upper = [(x, z, 60.0) for x, z, _y in loop_points(span=2 * math.pi)]
        self.assertFalse(courses.same_trail(lower, upper))
        self.store.save_complete(lower)
        self.store.save_complete(upper)
        with open(self.path, encoding="utf-8") as f:
            entries = json.load(f)
        self.assertEqual(len(entries), 2)
        # Elevation is stored, not flattened away.
        self.assertEqual(len(entries[0]["trail"][0]), 3)
        self.assertEqual(entries[1]["key"][3], 0)
        # Driving the upper deck deviates from the lower
        # and adopts the upper layout instead.
        self.store._adopt(entries[0], self.store.reconstruct(entries[0]))
        for x, z, _y in loop_points(span=1.0):
            self.clock.t += 0.2
            self.store.update(frame(x, z, y=60.0))
        self.assertTrue(self.store.frozen)
        self.assertEqual(self.store.trail[0][2], 60.0)


class ShortcutVariantTest(unittest.TestCase):
    def test_shortcut_layout_reconstructs(self):
        # Suzuka East style: variant cuts across the base
        # layout, replacing most of it with a short link.
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "courses.json")
            store = courses.CourseStore(path, clock=FakeClock())
            base = loop_points(span=2 * math.pi)
            arc = [q for q in base
                   if 0.7 <= math.atan2(q[1], q[0]) % (2 * math.pi) <= 3.8]
            chord = [tuple(arc[-1][k] + (arc[0][k] - arc[-1][k]) * i / 20
                           for k in range(3)) for i in range(1, 21)]
            variant = arc + chord
            store.save_complete(base)
            store.save_complete(variant)
            with open(path, encoding="utf-8") as f:
                entries = json.load(f)
            self.assertEqual(len(entries), 2)
            recon = store.reconstruct(entries[1])
            self.assertAlmostEqual(
                courses.trail_length(recon),
                courses.trail_length(variant),
                delta=0.1 * courses.trail_length(variant))


class MisidentificationTest(unittest.TestCase):
    def test_overlapping_course_does_not_discard_learning(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "courses.json")
            clock = FakeClock()
            store = courses.CourseStore(path, clock=clock)
            base = loop_points(span=2 * math.pi)
            # Another course overlapping the variant section.
            other = [(x + 650.0, z, y) for x, z, y in base]
            store.save_complete(base)
            store.save_complete(other)
            store._adopt(store.courses[0],
                         store.reconstruct(store.courses[0]))
            store.car_id = 1
            # Drive the variant: bump out toward the other
            # course's coordinates, then keep going.
            deviated = False
            for x, z, y in loop_points(variant=True, span=2.2):
                clock.t += 0.2
                store.update(frame(x, z, y=y))
                if not store.frozen:
                    deviated = True
                if deviated and store.frozen:
                    # Frozen only acceptable on the variant
                    # itself, never back on base/other.
                    self.assertFalse(courses.same_trail(
                        store.trail, base))
                    self.assertFalse(courses.same_trail(
                        store.trail, other))


class CombinedLayoutTest(unittest.TestCase):
    def test_individual_courses_not_adopted_on_combined(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "courses.json")
            clock = FakeClock()
            store = courses.CourseStore(path, clock=clock)
            a = loop_points(span=2 * math.pi)
            b = [(x + 650.0, z, y) for x, z, y in a]
            store.save_complete(a)
            store.save_complete(b)
            # Collected trail already covers sections of both
            # individual courses: neither may be adopted.
            store.rejected = {tuple(store.courses[0]["key"])}
            store.trail = a[::4] + b[::4]
            x, z, y = b[0]
            self.assertIsNone(store._try_adopt(x, z, y))
            self.assertFalse(store.frozen)


class OverlayServerTest(unittest.TestCase):
    def test_data_route_serves_json(self):
        import urllib.request
        store = SimpleNamespace(snapshot=lambda: SimpleNamespace(
            frame=None, last_packet_time=0.0))
        server = overlay.start_overlay(store, 0)
        try:
            port = server.server_address[1]
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/data", timeout=5) as r:
                data = json.load(r)
            self.assertTrue(data["waiting"])
        finally:
            server.shutdown()


class CaptureTailTest(unittest.TestCase):
    def test_truncated_tail_is_eof_and_writes_flush(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "x.gt7cap")
            writer = CaptureWriter(path).open()
            writer.write(b"a" * 344, ts=1000.0)
            writer.write(b"b" * 344, ts=1000.1)
            self.assertEqual(
                len(list(CaptureReader(path).records())), 2)
            writer.close()
            with open(path, "ab") as f:
                f.write(b"\x00" * 100)
            records = list(CaptureReader(path).records())
            self.assertEqual(len(records), 2)
            self.assertEqual(records[1].payload, b"b" * 344)


if __name__ == "__main__":
    unittest.main()
