import unittest

from nodice import a2l as a2l_mod
from nodice.logging_params import LogParameter, a2l_corrections, duplicates


def P(name, addr, size=2, signed=False, factor=1.0, match="high", bitmask=0):
    return LogParameter(name=name, addr=addr, size=size, is_signed=signed, factor=factor,
                        match=match, bitmask=bitmask)


A2L_TEXT = """
/begin MEASUREMENT misopl1_w "nominal air torque" UWORD rel_uw_b100 1 100 0 99.99
  ECU_ADDRESS 0x7FB3D6
/end MEASUREMENT
/begin MEASUREMENT ldtv_w "Boost control duty cycle" SWORD tv_sw_q0p005 1 100 -163 163
  ECU_ADDRESS 0x80350C
/end MEASUREMENT
/begin COMPU_METHOD rel_uw_b100 "" RAT_FUNC "%6.2" "%" COEFFS 0 65536 0 0 0 100 /end COMPU_METHOD
/begin COMPU_METHOD tv_sw_q0p005 "" RAT_FUNC "%6.4" "%" COEFFS 0 1 0 0 0 0.005 /end COMPU_METHOD
"""


class Duplicates(unittest.TestCase):
    def test_same_label_twice_is_dropped(self):
        a, b = P("mifa_w", 0x7FAEF0, signed=True), P("mifa_w", 0x7FAEF0)
        kept, dropped, clashes = duplicates([a, P("x", 0x100), b])
        self.assertEqual([p.name for p in kept], ["mifa_w", "x"])
        self.assertIs(dropped[0], b)
        self.assertEqual(clashes, [])

    def test_different_names_same_ram_kept_but_flagged(self):
        a, b = P("one", 0x100), P("two", 0x101, size=1)
        kept, dropped, clashes = duplicates([a, b])
        self.assertEqual(len(kept), 2)
        self.assertEqual(clashes, [(b, a)])

    def test_bit_flags_are_fine(self):
        kept, dropped, clashes = duplicates([P("B_a", 0x200, 1, bitmask=1), P("B_b", 0x200, 1, bitmask=2)])
        self.assertEqual((len(kept), dropped, clashes), (2, [], []))


class A2LCorrections(unittest.TestCase):
    def setUp(self):
        self.a2l = a2l_mod.parse(A2L_TEXT)

    def test_misopl1_signed_is_flagged_and_fixed(self):
        p = P("misopl1_w", 0x7FAFC8, signed=True, factor=100 / 65536)
        diffs = a2l_corrections([p], self.a2l, apply=False)
        self.assertEqual(diffs, [("misopl1_w", "Signed", "yes", "no")])
        self.assertTrue(p.is_signed)                      # preview changes nothing
        a2l_corrections([p], self.a2l)
        self.assertFalse(p.is_signed)
        self.assertAlmostEqual(p.format_value(0xFFFF), 99.998, places=2)   # full range again

    def test_matching_rows_unchanged(self):
        p = P("ldtv_w", 0x8034A8, signed=True, factor=0.005)
        self.assertEqual(a2l_corrections([p], self.a2l), [])

    def test_hand_typed_rows_left_alone(self):
        p = P("misopl1_w", 0x7FAFC8, signed=True, factor=100 / 65536, match="manual")
        self.assertEqual(a2l_corrections([p], self.a2l, keep=("manual", "edited")), [])
        self.assertTrue(p.is_signed)

    def test_factor_mismatch_reported(self):
        p = P("ldtv_w", 0x8034A8, signed=True, factor=0.05)
        self.assertEqual(a2l_corrections([p], self.a2l, apply=False)[0][1], "Factor")


if __name__ == "__main__":
    unittest.main()
