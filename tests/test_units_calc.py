"""Logger "Show as" units, the Convert tab's converter and calculator,
and body-bus round 3 (listen only)."""

import os
import tempfile
import unittest

from nodice import units
from nodice.calc import CalcError, evaluate, fmt
from nodice.logging_params import LogParameter, load_parameters, save_parameters


class UnitsTest(unittest.TestCase):
    def test_a2l_spellings(self):
        self.assertEqual(units.targets("s", "tef_w")[:3], ["s", "ms", "µs"])
        self.assertIn("°F", units.targets("Grad C", "tmot"))
        self.assertIn("ft·lb", units.targets("Nm", "mi_w"))
        self.assertEqual(units.targets("us", "x")[0], "µs")
        self.assertEqual(units.targets("-", "lamsoni_w"), ["λ", "AFR"])
        self.assertEqual(units.targets("-", "B_ll"), [])        # a flag, not lambda
        self.assertEqual(units.targets("%", "rl_w"), [])
        self.assertEqual(units.targets("1/min", "nmot_w"), [])

    def test_values(self):
        self.assertAlmostEqual(units.convert(0.0129, "s", "ms"), 12.9)
        self.assertAlmostEqual(units.convert(0.0129, "s", "µs"), 12900)
        self.assertAlmostEqual(units.convert(90, "Grad C", "°F"), 194)
        self.assertAlmostEqual(units.convert(-40, "Grad C", "°F"), -40)
        self.assertAlmostEqual(units.convert(1.0, "-", "AFR", "lamsbg_w"), 14.7)
        self.assertAlmostEqual(units.convert(0.87, "-", "AFR", "lamsoni_w"), 12.789)
        self.assertAlmostEqual(units.convert(100, "Nm", "ft·lb"), 73.7562149, places=5)
        self.assertAlmostEqual(units.convert(1013.25, "hPa", "psi"), 14.6959, places=3)
        self.assertAlmostEqual(units.convert(100, "km/h", "mph"), 62.1371192, places=5)
        self.assertAlmostEqual(units.convert(36, "kg/h", "g/s"), 10)
        self.assertAlmostEqual(units.convert(100, "kW", "hp"), 134.102209, places=4)
        # unknown / empty target: unchanged
        self.assertEqual(units.convert(5, "%", "ms"), 5)
        self.assertEqual(units.convert(5, "s", ""), 5)

    def test_converter_groups_round_trip(self):
        for g, rows in units.GROUPS.items():
            for u, _a, _b in rows:
                for v, _c, _d in rows:
                    back = units.convert_in(g, units.convert_in(g, 123.4, u, v), v, u)
                    self.assertAlmostEqual(back, 123.4, places=6, msg=f"{g} {u}->{v}")


class LoggerDisplayUnitTest(unittest.TestCase):
    def test_value_and_header(self):
        from nodice.operations import LoggerSession
        p = LogParameter("tef_w", 0x7FB000, 2, unit="s", factor=1.6e-05)
        self.assertAlmostEqual(p.format_value(1000), 0.016)
        p.display_unit = "ms"
        self.assertAlmostEqual(p.format_value(1000), 16.0)
        self.assertAlmostEqual(p.native_value(1000), 0.016)
        self.assertEqual(p.shown_unit, "ms")
        t = LogParameter("tmot", 1, 1, unit="Grad C", factor=0.75, offset=-48, display_unit="°F")
        lam = LogParameter("lamsoni_w", 2, 2, unit="-", factor=1 / 4096, display_unit="AFR")
        s = LoggerSession.__new__(LoggerSession)
        s.parameters = [p, t, lam]
        self.assertEqual(s.csv_header(), ["Time (s)", "tef_w (ms)", "tmot (°F)", "lamsoni_w (AFR)"])

    def test_bad_display_unit_falls_back(self):
        p = LogParameter("rl_w", 1, 2, unit="%", factor=0.1, display_unit="ms")
        self.assertEqual(p.shown_unit, "%")
        self.assertAlmostEqual(p.format_value(10), 1.0)

    def test_saved_in_ecu(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "x.ecu")
            save_parameters(path, [LogParameter("tef_w", 0x10, 2, unit="s", display_unit="µs"),
                                   LogParameter("rl_w", 0x20, 2, unit="%")])
            a, b = load_parameters(path)
            self.assertEqual(a.display_unit, "µs")
            self.assertEqual(b.display_unit, "")

    def test_a2l_check_leaves_display_unit(self):
        from nodice.logging_params import a2l_corrections

        class M:
            def to_parameter(self):
                return LogParameter("tef_w", 0, 2, unit="s", factor=1.6e-05)

        p = LogParameter("tef_w", 0x10, 2, unit="s", factor=1.6e-05, display_unit="ms", match="as A2L")
        self.assertEqual(a2l_corrections([p], {"tef_w": M()}), [])
        self.assertEqual(p.display_unit, "ms")


class CalcTest(unittest.TestCase):
    def test_sums(self):
        self.assertAlmostEqual(evaluate("12.9 * 6520 / 1200"), 70.09)
        self.assertEqual(evaluate("2^10"), 1024)
        self.assertEqual(evaluate("sqrt(16) + ans", ans=1), 5)
        self.assertEqual(fmt(evaluate("7 // 2")), "3")
        self.assertEqual(fmt(1 / 3), "0.3333333333")

    def test_refuses_anything_else(self):
        for bad in ('__import__("os")', "().__class__", "open('x')", "a", "1/0",
                    "(9**999)**999", "10**300*10**300", "(-8)^0.5", "", "lambda: 1"):
            with self.assertRaises(CalcError, msg=bad):
                evaluate(bad)


class BodyBusRound3Test(unittest.TestCase):
    def test_round3_listen_only(self):
        from nodice import bus_finder
        from nodice.j2534 import constants as c
        attempts = bus_finder._attempts(0x060E)
        quiet = [a for a in attempts if len(a) > 3 and a[3] is False]
        self.assertEqual(len(quiet), 4)
        self.assertEqual(c.CAN_CH1, 0x9000)
        self.assertEqual(c.ISO15765_CH1, 0x9400)

    def test_listen_only_sends_nothing(self):
        from nodice import bus_finder

        sent = []

        class Ch:
            protocol_id = 0x9000
            def get_config(self, _p): return 0
            def disconnect(self): pass

        class Can:
            def __init__(self, _ch): pass
            def clear_rx(self): pass
            def receive(self, max_frames=64, timeout_ms=100): return []
            def send(self, f): sent.append(f)

        lib = object()
        orig = (bus_finder._attempts, bus_finder.J2534CanChannel,
                bus_finder.j2534.shared.acquire, bus_finder.j2534.shared.release)
        try:
            bus_finder._attempts = lambda pins: [("quiet", lambda l: (Ch(), []), "HS", False)]
            bus_finder.J2534CanChannel = Can
            bus_finder.j2534.shared.acquire = lambda _p: lib
            bus_finder.j2534.shared.release = lambda _l: None

            class Dev:
                function_library = "x"
            bus_finder.find_body_bus(Dev(), listen_s=0.01)
        finally:
            (bus_finder._attempts, bus_finder.J2534CanChannel,
             bus_finder.j2534.shared.acquire, bus_finder.j2534.shared.release) = orig
        self.assertEqual(sent, [])


if __name__ == "__main__":
    unittest.main()
