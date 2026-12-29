"""Meanings of Volvo's own fault codes (nodice/volvo_dtc.py)."""

import os
import re
import unittest
from unittest import mock

from nodice import operations, volvo_dtc


class Meanings(unittest.TestCase):
    def test_codes_seen_on_gordons_car(self):
        # His other scan tool showed the first three as U0301, P0141 and P0089.
        self.assertIn("central module (CEM)", volvo_dtc.title("ECM-740C"))
        self.assertEqual(volvo_dtc.meanings("ECM-2200"), ["Rear oxygen sensor"])
        self.assertEqual(volvo_dtc.meanings("ECM-2900"), ["Fuel pressure control valve"])
        self.assertIn("Immobilizer", volvo_dtc.title("ECM-710B"))

    def test_every_meaning_is_shown(self):
        found = volvo_dtc.meanings("ECM-7110")
        self.assertEqual(len(found), 2)
        for text in (volvo_dtc.title("ECM-7110"), volvo_dtc.detail("ECM-7110")):
            self.assertTrue(all(m in text for m in found))
        self.assertIn("isn't confirmed for your car", volvo_dtc.detail("ECM-7110"))

    def test_a_code_that_isnt_listed_says_so(self):
        self.assertEqual((volvo_dtc.meanings("ECM-0ABC"), volvo_dtc.title("ECM-0ABC")), ([], volvo_dtc.UNKNOWN))
        self.assertIn("no description", volvo_dtc.detail("ECM-0ABC"))

    def test_a_missing_list_isnt_an_error(self):
        with mock.patch.object(volvo_dtc, "_table", None), mock.patch.object(volvo_dtc, "PATH", "nowhere.tsv"):
            self.assertEqual(volvo_dtc.title("ECM-2200"), volvo_dtc.UNKNOWN)

    def test_the_list_fits_what_nodice_reads(self):
        table = volvo_dtc._codes()
        self.assertEqual({k.split("-")[0] for k in table}, set(operations._DTC_PREFIX.values()))
        for code, found in table.items():
            self.assertRegex(code, r"^[A-Z]{3}-[0-9A-F]{4}$")
            self.assertTrue(found and all(m == m.strip() and m for m in found) and len(set(found)) == len(found), code)

    def test_it_is_in_both_builds(self):
        for spec in ("NoDiCE.spec", "NoDiCE-folder.spec"):
            with open(os.path.join(os.path.dirname(os.path.dirname(__file__)), spec), encoding="utf-8") as fh:
                self.assertTrue(re.search(r"data/volvo_dtc\.tsv", fh.read()), spec)


if __name__ == "__main__":
    unittest.main()
