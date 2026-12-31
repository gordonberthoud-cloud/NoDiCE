"""Meanings of Volvo's own fault codes (nodice/volvo_dtc.py)."""

import gzip
import os
import re
import unittest
from unittest import mock

from nodice import obd, operations, volvo_dtc


class Meanings(unittest.TestCase):
    def test_codes_seen_on_gordons_car(self):
        # His other scan tool showed the first three as U0301, P0141 and P0089.
        self.assertIn("central electronics (CEM)", volvo_dtc.title("ECM-740C"))
        self.assertEqual(volvo_dtc.meanings("ECM-2200"), ["Oxygen sensor after the catalytic converter"])
        self.assertEqual(volvo_dtc.meanings("ECM-2900"), ["Valve that regulates fuel pressure"])
        self.assertIn("immobilizer", volvo_dtc.title("ECM-710B"))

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
                text = fh.read()
            for name in (r"data/volvo_dtc\.tsv", r"data/me9_volvo_pcodes\.tsv"):
                self.assertTrue(re.search(name, text), (spec, name))


class PCodes(unittest.TestCase):
    """The P-code the P1 engine ECU pairs with each of its Volvo codes."""

    def test_codes_seen_on_gordons_car(self):
        # U0301, P0141 and P0089 are what his other scan tool showed for the first three.
        for volvo, sae in (("740C", "U0301"), ("2200", "P0141"), ("2900", "P0089"), ("710B", "U0167")):
            self.assertEqual(volvo_dtc.pcode(f"ECM-{volvo}", p1_ecm=True), sae)
            self.assertTrue(volvo_dtc.title(f"ECM-{volvo}", p1_ecm=True).startswith(f"{sae}  "))
            self.assertIn(f"ECM-{volvo} = {sae}", volvo_dtc.detail(f"ECM-{volvo}", p1_ecm=True))

    def test_the_list_is_exactly_what_the_ecu_software_holds(self):
        path = os.path.join(os.path.dirname(volvo_dtc.PATH), "xref", "volvo_P010BC00.bin.gz")
        with gzip.open(path, "rb") as fh:
            image = fh.read()
        want = {}
        for i in range(4, 0x33C):       # the range the ECU's own code walks: 4 codes a fault, faults 1-206
            volvo, sae = (image[base + 2 * i:base + 2 * i + 2] for base in (0x1D54FE, 0x1D4E7E))
            if volvo != b"\xff\xff":
                self.assertNotIn(f"ECM-{volvo.hex().upper()}", want)
                want[f"ECM-{volvo.hex().upper()}"] = obd.decode_dtc(*sae)
        volvo_dtc.pcode("", True)       # load the list
        self.assertEqual(volvo_dtc._pcodes, want)
        self.assertEqual(len(want), 386)

    def test_only_for_a_p1_engine_ecu(self):
        self.assertIsNone(volvo_dtc.pcode("ECM-2200", p1_ecm=False))
        self.assertEqual(volvo_dtc.title("ECM-2200"), "Oxygen sensor after the catalytic converter")
        self.assertIsNone(volvo_dtc.pcode("CEM-2200", p1_ecm=True))
        self.assertEqual(volvo_dtc.title("ECM-0ABC", p1_ecm=True), volvo_dtc.UNKNOWN)

    def test_the_makers_own_pcodes_show_the_volvo_text(self):
        self.assertEqual(volvo_dtc.title("ECM-2450", p1_ecm=True), "P1646  Oxygen sensor before the catalytic converter (bank 1)")
        self.assertEqual(volvo_dtc.title("ECM-2140", p1_ecm=True), "P1179")


if __name__ == "__main__":
    unittest.main()
