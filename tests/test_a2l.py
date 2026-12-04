"""A2L reading: RAM labels, sizes, signedness and linear scaling."""

import unittest

from nodice import a2l

SAMPLE = r'''
ASAP2_VERSION 1 3
/begin PROJECT P050F100 "ME90"
  /begin MODULE DIM ""
  /begin A2ML
    block "IF_DATA" taggedunion if_data { "X" struct { char [101]; }; };
  /end A2ML
  /begin MOD_PAR "ME90"
    EPK "54/1/ME90C/2/I525PFO3//P050F100/"
    ECU "ME90C"
  /end MOD_PAR
  /begin MOD_COMMON ""
    BYTE_ORDER MSB_FIRST
  /end MOD_COMMON
/begin MEASUREMENT
    nmot_w
    "engine speed"
    UWORD
    nmot_uw_q0p25
    1
    100
    0.00
    16383.75
    FORMAT "%8.2"
    ECU_ADDRESS 0x7FB79E
    /begin IF_DATA ETK  KP_BLOB 0x7FB79E INTERN 0x2 /end IF_DATA
/end MEASUREMENT
/begin MEASUREMENT
    tmot
    "engine temperature ""coolant"""
    UBYTE
    tmot_q0p75_m48
    1 100 -48 143.25
    ECU_ADDRESS 0x804576
/end MEASUREMENT
/begin MEASUREMENT
    zwout
    "ignition angle"
    SBYTE
    lin_kw
    1 100 -96 95.25
    ECU_ADDRESS 0x7FBC50
    ARRAY_SIZE 4
/end MEASUREMENT
/begin MEASUREMENT
    B_kl15
    "terminal 15"
    UBYTE
    B_TRUE
    1 100 0 1
    BIT_MASK 0x4
    ECU_ADDRESS 0x7FB405
/end MEASUREMENT
/begin MEASUREMENT
    noaddr
    "no address"
    UBYTE
    B_TRUE
    1 100 0 1
/end MEASUREMENT
/begin COMPU_METHOD
    nmot_uw_q0p25
    ""
    RAT_FUNC
    "%8.2"
    "1/min"
    COEFFS 0 4 0 0 0 1
/end COMPU_METHOD
/begin COMPU_METHOD
    tmot_q0p75_m48
    ""
    RAT_FUNC
    "%6.2"
    "Grad C"
    COEFFS 0 1.333333333 64 0 0 1
/end COMPU_METHOD
/begin COMPU_METHOD
    lin_kw
    ""
    LINEAR
    "%6.2"
    "Grad KW"
    COEFFS_LINEAR 0.75 0
/end COMPU_METHOD
/begin COMPU_METHOD
    B_TRUE
    ""
    TAB_VERB
    "%6.3"
    ""
    COMPU_TAB_REF B_TRUE
/end COMPU_METHOD
  /end MODULE
/end PROJECT
'''


class A2L(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.a = a2l.parse(SAMPLE)

    def test_header(self):
        self.assertEqual(self.a.project, "P050F100")
        self.assertEqual(self.a.ecu, "ME90C")
        self.assertEqual(self.a.byte_order, "MSB_FIRST")
        self.assertIn("P050F100", self.a.epk)

    def test_labels_with_addresses_only(self):
        self.assertEqual([m.name for m in self.a.measurements], ["B_kl15", "nmot_w", "tmot", "zwout"])

    def test_scaling_and_types(self):
        n = self.a.get("nmot_w")
        self.assertEqual((n.address, n.size, n.signed, n.unit), (0x7FB79E, 2, False, "1/min"))
        self.assertAlmostEqual(n.factor, 0.25)
        t = self.a.get("tmot")
        self.assertAlmostEqual(t.factor, 0.75, places=6)
        self.assertAlmostEqual(t.offset, -48.0, places=4)
        self.assertEqual(t.description, 'engine temperature "coolant"')
        z = self.a.get("zwout")
        self.assertTrue(z.signed); self.assertEqual(z.array_size, 4); self.assertAlmostEqual(z.factor, 0.75)
        b = self.a.get("B_kl15")
        self.assertEqual(b.bitmask, 0x4); self.assertEqual(b.factor, 1.0)

    def test_to_parameter_fills_logger_fields(self):
        p = self.a.get("tmot").to_parameter()
        self.assertEqual((p.name, p.addr, p.size, p.is_signed, p.unit), ("tmot", 0x804576, 1, False, "Grad C"))
        self.assertAlmostEqual(p.format_value(100), 27.0, places=3)
        self.assertIn("first of 4", self.a.get("zwout").to_parameter().description)

    def test_search(self):
        self.assertEqual(self.a.search("nmot")[0].name, "nmot_w")
        self.assertEqual([m.name for m in self.a.search("coolant")], ["tmot"])


if __name__ == "__main__":
    unittest.main()


class SourceColumns(unittest.TestCase):
    def test_save_load_keeps_source_and_match(self):
        import os, tempfile
        from nodice.logging_params import load_parameters, save_parameters, LogParameter
        p = a2l.parse(SAMPLE).get("nmot_w").to_parameter()
        self.assertEqual((p.source_addr, p.match), (0x7FB79E, "as A2L"))
        p.addr, p.match = 0x7FB3AA, "high"
        hand = LogParameter(name="manual", addr=0x7FA000)
        path = os.path.join(tempfile.mkdtemp(), "x.ecu")
        save_parameters(path, [p, hand])
        back = load_parameters(path)
        self.assertEqual((back[0].addr, back[0].source_addr, back[0].match), (0x7FB3AA, 0x7FB79E, "high"))
        self.assertEqual((back[1].source_addr, back[1].match), (None, ""))


class ArrayLabels(unittest.TestCase):
    TEXT = """
/begin MEASUREMENT
    wkr "cylinder individual ignition retard" UBYTE zw 1 100 -191.3 0.00
    ARRAY_SIZE 5
    ECU_ADDRESS 0x804549
/end MEASUREMENT
/begin MEASUREMENT
    tab "a 2-D table" UWORD dez 1 100 0 65535
    MATRIX_DIM 4 2 1
    ECU_ADDRESS 0x800000
/end MEASUREMENT
"""

    def test_array_size_and_elements(self):
        from nodice import a2l
        A = a2l.parse(self.TEXT)
        wkr = A.get("wkr")
        self.assertEqual(wkr.array_size, 5)
        p = wkr.to_parameter(3)
        self.assertEqual((p.name, p.addr, p.source_addr), ("wkr[3]", 0x80454C, 0x80454C))
        self.assertEqual(A.get("tab").array_size, 8)
        self.assertEqual(A.get("tab").to_parameter(2).addr, 0x800004)

    def test_split_index(self):
        from nodice.a2l import split_index
        self.assertEqual(split_index("wkr[4]"), ("wkr", 4))
        self.assertEqual(split_index("nmot_w"), ("nmot_w", None))


class CylinderNotes(unittest.TestCase):
    def test_five_cylinder_firing_order(self):
        from nodice import a2l
        A = a2l.parse(ArrayLabels.TEXT)
        wkr = A.get("wkr")
        self.assertEqual([a2l.cylinder_for(wkr, i) for i in range(5)], [1, 2, 4, 5, 3])
        self.assertIn("wkr[2]: cylinder 4 (firing order 1-2-4-5-3, assumed)", wkr.to_parameter(2).description)
        self.assertIsNone(a2l.cylinder_for(A.get("tab"), 0))   # not per-cylinder
