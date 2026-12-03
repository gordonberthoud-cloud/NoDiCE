"""Remembered connection settings + list sorting."""

import os
import tempfile
import unittest

from nodice.settings import Settings, SORT_AZ, SORT_USED


class SettingsFile(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "NoDiCE", "settings.json")

    def test_round_trip(self):
        s = Settings(self.path)
        s.set("ecu", "CEM 0x50"); s.set("pins", "CAN pins 6 + 14 (standard HS-CAN)")
        s.count_use("ecu", "CEM 0x50"); s.save()
        t = Settings(self.path)
        self.assertEqual(t.get("ecu"), "CEM 0x50")
        self.assertEqual(t.data["usage"]["ecu"], {"CEM 0x50": 1})

    def test_damaged_file_means_defaults(self):
        os.makedirs(os.path.dirname(self.path))
        open(self.path, "w").write("{not json")
        self.assertEqual(Settings(self.path).get("sort"), SORT_USED)

    def test_sorting(self):
        s = Settings(self.path)
        labels = ["TCM 0x6E", "Engine ECM (petrol) 0x7A", "CEM 0x50"]
        s.count_use("ecu", "TCM 0x6E"); s.count_use("ecu", "TCM 0x6E"); s.count_use("ecu", "CEM 0x50")
        self.assertEqual(s.sort_labels("ecu", labels), ["TCM 0x6E", "CEM 0x50", "Engine ECM (petrol) 0x7A"])
        s.set("sort", SORT_AZ)
        self.assertEqual(s.sort_labels("ecu", labels), ["CEM 0x50", "Engine ECM (petrol) 0x7A", "TCM 0x6E"])


if __name__ == "__main__":
    unittest.main()
