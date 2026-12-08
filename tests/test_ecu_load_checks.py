import unittest

from nodice import a2l as a2l_mod
from nodice.logging_params import LogParameter, a2l_corrections, duplicates


def P(name, addr, size=2, signed=False, factor=1.0, match="high", bitmask=0, unit="%"):
    return LogParameter(name=name, addr=addr, size=size, is_signed=signed, factor=factor,
                        match=match, bitmask=bitmask, unit=unit)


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


class FollowA2LUnlessEdited(unittest.TestCase):
    def setUp(self):
        self.a2l = a2l_mod.parse(A2L_TEXT)

    def test_hand_edited_field_wins_others_follow_a2l(self):
        p = P("misopl1_w", 0x7FAFC8, signed=True, factor=0.5, unit="")
        p.edited = frozenset({"factor"})          # Gordon changed the factor himself
        changes = a2l_corrections([p], self.a2l)
        self.assertEqual([c[1] for c in changes], ["Signed", "Unit"])
        self.assertFalse(p.is_signed)             # followed the A2L
        self.assertEqual(p.factor, 0.5)           # kept his own
        self.assertEqual(p.unit, "%")

    def test_address_edited_row_still_follows_a2l_properties(self):
        p = P("misopl1_w", 0x7FAFC8, signed=True, factor=100 / 65536, match="edited")
        p.unit = "%"
        self.assertEqual(a2l_corrections([p], self.a2l), [("misopl1_w", "Signed", "yes", "no")])


class OneFile(unittest.TestCase):
    def test_edited_and_plot_layout_round_trip_in_the_ecu(self):
        import json
        import os
        import tempfile
        from nodice.logging_params import load_parameters, load_plot_layout, save_parameters
        d = tempfile.mkdtemp()
        path = os.path.join(d, "x.ecu")
        a = P("misopl1_w", 0x7FAFC8)
        a.edited = frozenset({"factor", "is_signed"})
        layout = {"window": "30 s", "plots": [{"y1": ["rpm_w"], "y1_range": [0, 7000]}],
                  "hide_unselected": True}
        save_parameters(path, [a, P("rl_w", 0x7FB992)], layout)
        back = load_parameters(path)
        self.assertEqual([p.name for p in back], ["misopl1_w", "rl_w"])   # layout isn't a row
        self.assertEqual(back[0].edited, frozenset({"factor", "is_signed"}))
        self.assertEqual(load_plot_layout(path), layout)
        self.assertFalse(os.path.exists(path + ".plot.json"))

    def test_old_sidecar_still_read(self):
        import json
        import os
        import tempfile
        from nodice.logging_params import load_plot_layout, save_parameters
        d = tempfile.mkdtemp()
        path = os.path.join(d, "old.ecu")
        save_parameters(path, [P("rl_w", 0x7FB992)])
        with open(path + ".plot.json", "w") as fh:
            json.dump({"window": "10 s"}, fh)
        self.assertEqual(load_plot_layout(path), {"window": "10 s"})

    def test_older_versions_column_set_still_loads(self):
        import os
        import tempfile
        from nodice.logging_params import load_parameters
        d = tempfile.mkdtemp()
        path = os.path.join(d, "v1.ecu")
        with open(path, "w") as fh:
            fh.write("Name,Address,Size,DataType,Bitmask,Unit,Signed,I,Factor,Offset,Comment\n"
                     "rpm,0x7FB1C4,2,,0x0,rpm,0,0,0.25,0,engine speed\n")
        p = load_parameters(path)[0]
        self.assertEqual((p.name, p.edited), ("rpm", frozenset()))
