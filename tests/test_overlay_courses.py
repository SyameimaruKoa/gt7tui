from __future__ import annotations

import json
import os
import tempfile
import unittest

from gt7tui import overlay


class CourseFileLocationTest(unittest.TestCase):
    def test_course_file_inside_project_folder(self):
        project = os.path.dirname(os.path.dirname(
            os.path.abspath(overlay.__file__)))
        self.assertEqual(os.path.dirname(overlay._COURSE_FILE), project)
        self.assertNotEqual(os.path.dirname(overlay._COURSE_FILE),
                            os.path.expanduser("~"))

    def test_legacy_home_file_migrates_into_project(self):
        with tempfile.TemporaryDirectory() as home, \
                tempfile.TemporaryDirectory() as project:
            legacy = os.path.join(home, ".gt7tui_courses.json")
            dest = os.path.join(project, "gt7tui_courses.json")
            data = [{"key": [1, 2, 3], "trail": [[0, 0]]}]
            with open(legacy, "w", encoding="utf-8") as f:
                json.dump(data, f)
            with open(legacy + ".bak", "w", encoding="utf-8") as f:
                f.write("[]")
            old = (overlay._COURSE_FILE, overlay._LEGACY_COURSE_FILE,
                   overlay._SAVED)
            overlay._COURSE_FILE = dest
            overlay._LEGACY_COURSE_FILE = legacy
            overlay._SAVED = None
            try:
                self.assertEqual(overlay._load_courses(), data)
            finally:
                (overlay._COURSE_FILE, overlay._LEGACY_COURSE_FILE,
                 overlay._SAVED) = old
            self.assertFalse(os.path.exists(legacy))
            self.assertFalse(os.path.exists(legacy + ".bak"))
            self.assertTrue(os.path.exists(dest))
            self.assertTrue(os.path.exists(dest + ".bak"))


if __name__ == "__main__":
    unittest.main()
