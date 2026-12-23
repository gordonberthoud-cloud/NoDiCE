"""The list of supported adapters that ships with NoDiCE."""

import os
import tempfile
import unittest
from unittest import mock

from nodice import adapter_list


class List(unittest.TestCase):
    def test_it_is_complete_and_honest(self):
        lists = adapter_list.load()
        for name, rows in lists.items():
            self.assertTrue(rows, name)
            self.assertEqual(len({r["Adapter"] for r in rows}), len(rows))
            for r in rows:
                self.assertNotIn(None, r, "a comma too many")
                self.assertTrue(all(v for k, v in r.items() if k != "Notes"), r)
        by_name = {r["Adapter"]: r for r in lists[adapter_list.BY_NAME]}
        confirmed = {r["Adapter"] for r in lists[adapter_list.CONFIRMED]}
        self.assertEqual({n for n, r in by_name.items() if r["Tested on a car"] == "Yes"}, confirmed)
        for name, r in by_name.items():
            if name not in confirmed:
                self.assertNotIn("Yes", r.values(), name)

    def test_copy(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(adapter_list, "local_data_dir", lambda: tmp):
            path = adapter_list.copy_for_user()
            self.assertEqual(os.path.getsize(path), os.path.getsize(adapter_list.PATH))
            with mock.patch("shutil.copyfile", side_effect=PermissionError):
                self.assertEqual(adapter_list.copy_for_user(), path)

    def test_both_builds_take_it_along(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for spec in ("NoDiCE.spec", "NoDiCE-folder.spec"):
            with open(os.path.join(root, spec), encoding="utf-8") as fh:
                self.assertIn("supported_adapters.csv", fh.read())


if __name__ == "__main__":
    unittest.main()
