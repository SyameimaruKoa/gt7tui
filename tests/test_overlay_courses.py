from __future__ import annotations

import math
import os
import tempfile
import unittest

from gt7tui import overlay
from gt7tui.core.capture import CaptureReader, CaptureWriter


class CourseFileLocationTest(unittest.TestCase):
    def test_course_file_inside_project_folder(self):
        project = os.path.dirname(os.path.dirname(
            os.path.abspath(overlay.__file__)))
        self.assertEqual(os.path.dirname(overlay._COURSE_FILE), project)
        self.assertNotEqual(os.path.dirname(overlay._COURSE_FILE),
                            os.path.expanduser("~"))


class CloseLoopTest(unittest.TestCase):
    def test_rejoin_past_first_point_trims_head(self):
        # Lap collected starting mid-curve; it rejoins its head
        # 20 points in, so end->first is a long chord. The
        # closed loop must start at the rejoin point instead.
        pts = [(500 * math.cos(a), 500 * math.sin(a))
               for a in [i * 0.05 for i in range(140)]]
        # pts[-1] angle 6.95 rad == 0.67 rad, near pts[13]
        closed = overlay._close_loop(pts)
        chord = math.hypot(closed[-1][0] - closed[0][0],
                           closed[-1][1] - closed[0][1])
        self.assertLess(chord, 30)
        self.assertLess(len(closed), len(pts))

    def test_open_trail_unchanged(self):
        pts = [(i * 20.0, 0.0) for i in range(50)]
        self.assertEqual(overlay._close_loop(pts), pts)


class CaptureTailTest(unittest.TestCase):
    def test_truncated_tail_is_eof_and_writes_flush(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "x.gt7cap")
            writer = CaptureWriter(path).open()
            writer.write(b"a" * 344, ts=1000.0)
            writer.write(b"b" * 344, ts=1000.1)
            # Flushed before close: readable while still open.
            self.assertEqual(
                len(list(CaptureReader(path).records())), 2)
            writer.close()
            with open(path, "ab") as f:
                f.write(b"\x00" * 100)  # killed mid-record
            records = list(CaptureReader(path).records())
            self.assertEqual(len(records), 2)
            self.assertEqual(records[1].payload, b"b" * 344)


if __name__ == "__main__":
    unittest.main()
