from __future__ import annotations

import os
import unittest

from gt7tui import overlay


class CourseFileLocationTest(unittest.TestCase):
    def test_course_file_inside_project_folder(self):
        project = os.path.dirname(os.path.dirname(
            os.path.abspath(overlay.__file__)))
        self.assertEqual(os.path.dirname(overlay._COURSE_FILE), project)
        self.assertNotEqual(os.path.dirname(overlay._COURSE_FILE),
                            os.path.expanduser("~"))


if __name__ == "__main__":
    unittest.main()
