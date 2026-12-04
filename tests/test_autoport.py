"""Built-in masters + opt-in sharing."""

import io
import json
import unittest
import zipfile

from nodice import autoport, share, xref


class Builtin(unittest.TestCase):
    def test_files_are_bundled_and_load(self):
        self.assertTrue(autoport.available())
        a = autoport.builtin_a2l()
        self.assertGreater(len(a.measurements), 10000)
        self.assertIsNotNone(a.get("rpm_w"))
        binary, labels = autoport.volvo_master()
        self.assertEqual(labels["rpm_w"], (0x7FB1C4, "confirmed"))
        self.assertEqual(labels["cluana"], (0x7FB196, "confirmed"))
        self.assertEqual(len(autoport.ford_master().data), 0x200000)

    def test_ford_software_itself_gives_a2l_addresses(self):
        ap = autoport.AutoPorter(autoport.ford_master())
        ap.prepare()
        m = autoport.builtin_a2l().get("nmot_w")
        self.assertEqual(ap.port(m), {"address": m.address, "match": "as A2L",
                                      "how": "same software as the A2L"})

    def test_proven_wins(self):
        ap = autoport.AutoPorter(autoport.ford_master(), {"nmot_w": 0x7F0000})
        self.assertEqual(ap.port(autoport.builtin_a2l().get("nmot_w"))["match"], "confirmed")


class Sharing(unittest.TestCase):
    def test_off_until_set_up(self):
        self.assertFalse(share.enabled(""))
        self.assertTrue(share.enabled("https://example.invalid/upload"))
        ok, msg = share.upload(b"PK", url="")
        self.assertFalse(ok)

    def test_package_contents(self):
        pkg = share.build_package("my.bin", b"\x01\x02" * 10,
                                  {"rpm_w": {"address": 0x7FB1C4, "match": "confirmed", "how": "proven"},
                                   "x": {"address": None, "match": "not found", "how": ""}})
        z = zipfile.ZipFile(io.BytesIO(pkg))
        self.assertEqual(sorted(z.namelist()), ["binary.bin", "info.json", "labels.csv"])
        self.assertIn("rpm_w,0x7FB1C4,confirmed", z.read("labels.csv").decode())
        self.assertEqual(json.loads(z.read("info.json"))["file_name"], "my.bin")


if __name__ == "__main__":
    unittest.main()
