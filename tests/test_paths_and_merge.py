"""Error log lives in AppData-style folders; session CSVs merge like the old UI."""

import os
import sys
import tempfile
import unittest
from unittest import mock

from nodice import paths


class ErrorLogLocation(unittest.TestCase):
    def test_windows_uses_localappdata(self):
        with mock.patch.object(sys, "platform", "win32"), \
             mock.patch.dict(os.environ, {"LOCALAPPDATA": r"C:\Users\x\AppData\Local"}):
            p = paths.error_log_path()
        self.assertTrue(p.startswith(r"C:\Users\x\AppData\Local"))
        self.assertIn("NoDiCE", p)
        self.assertTrue(p.endswith("NoDiCE-errors.log"))

    def test_never_loose_in_home(self):
        self.assertNotEqual(os.path.dirname(paths.error_log_path()), os.path.expanduser("~"))


class MergeCsv(unittest.TestCase):
    def test_keeps_first_header_only(self):
        try:
            from nodice.ui.app import merge_csv_files
        except Exception as exc:  # no Tk/customtkinter here
            self.skipTest(f"UI not importable: {exc}")
        d = tempfile.mkdtemp()
        a, b = os.path.join(d, "a.csv"), os.path.join(d, "b.csv")
        open(a, "w").write("Time (sec),RPM,\n0,800,\n")
        open(b, "w").write("Time (sec),RPM,\n5,900,\n")
        out = os.path.join(d, "out.csv")
        merge_csv_files([a, os.path.join(d, "missing.csv"), b], out)
        self.assertEqual(open(out).read(), "Time (sec),RPM,\n0,800,\n5,900,\n")

    def test_new_header_when_parameters_changed(self):
        try:
            from nodice.ui.app import merge_csv_files
        except Exception as exc:  # no Tk/customtkinter here
            self.skipTest(f"UI not importable: {exc}")
        d = tempfile.mkdtemp()
        a, b = os.path.join(d, "a.csv"), os.path.join(d, "b.csv")
        open(a, "w").write("Time (sec),RPM,\n0,800,\n")
        open(b, "w").write("Time (sec),RPM,MAP,\n5,900,1.0,\n")
        out = os.path.join(d, "out.csv")
        merge_csv_files([a, b], out)
        self.assertEqual(open(out).read(),
                         "Time (sec),RPM,\n0,800,\n\nTime (sec),RPM,MAP,\n5,900,1.0,\n")


if __name__ == "__main__":
    unittest.main()
