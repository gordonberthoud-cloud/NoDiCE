"""Ford S197 (Mustang) step 1: mode 09 identify parsing + Read/Flash guard. No adapter."""

import unittest

from nodice import obd, operations
from nodice.platforms import ford_s197 as fs, registry


VIN = b"1ZVHT82H495123456"



class _FakeConn:
    """Stands in for ObdConnection: answers mode 09 PIDs from a table."""

    def __init__(self, answers):
        self.answers, self.asked = answers, []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def request(self, payload, timeout=1.0):
        self.asked.append(bytes(payload))
        ans = self.answers.get(payload[1])
        if isinstance(ans, Exception):
            raise ans
        return ans


class Mode09(unittest.TestCase):
    def test_vin(self):
        self.assertEqual(fs.parse_vin(b"\x49\x02\x01" + VIN), VIN.decode())

    def test_calid_two_items(self):
        data = b"\x49\x04\x02" + b"9R3A-AB".ljust(16, b"\x00") + b"QXAB4".ljust(16, b"\x00")
        self.assertEqual(fs.parse_calids(data), ["9R3A-AB", "QXAB4"])

    def test_cvn(self):
        self.assertEqual(fs.parse_cvns(b"\x49\x06\x01\xDE\xAD\xBE\xEF"), ["DEADBEEF"])

    def test_wrong_pid_ignored(self):
        self.assertEqual(fs.parse_calids(b"\x49\x02\x01" + VIN), [])
        self.assertIsNone(fs.parse_vin(b"\x7F\x09\x12"))

    def test_describe_vin(self):
        car = fs.describe_vin(VIN.decode())
        self.assertTrue(car["s197"])
        self.assertEqual(car["year"], 2009)
        self.assertEqual(car["engine_code"], "H")
        self.assertEqual(fs.describe_vin("1ZVBP8AM2A5123456")["year"], 2010)


class Identify(unittest.TestCase):
    def test_all_answer(self):
        conn = _FakeConn({0x02: b"\x49\x02\x01" + VIN,
                          0x04: b"\x49\x04\x01" + b"QXAB4".ljust(16, b"\x00"),
                          0x06: b"\x49\x06\x01\x12\x34\x56\x78",
                          0x0A: b"\x49\x0A\x01" + b"ECM-EngineControl".ljust(20, b"\x00")})
        res = fs.read_identity(None, conn_factory=lambda: conn)
        self.assertEqual(res["vin"], VIN.decode())
        self.assertEqual(res["calids"], ["QXAB4"])
        self.assertEqual(res["cvns"], ["12345678"])
        self.assertEqual(res["ecu_name"], "ECM-EngineControl")
        self.assertTrue(res["untested"])
        # Only mode 09 was used: nothing that unlocks or writes.
        self.assertTrue(all(p[0] == 0x09 for p in conn.asked))
        self.assertTrue(any("QXAB4" in line for line in res["lines"]))

    def test_one_fails_rest_run(self):
        conn = _FakeConn({0x02: b"\x49\x02\x01" + VIN,
                          0x04: obd.ObdError("the ECU refused: x"),
                          0x06: b"\x49\x06\x01\x12\x34\x56\x78",
                          0x0A: obd.ObdError("the ECU refused: x")})
        res = fs.read_identity(None, conn_factory=lambda: conn)
        self.assertIn("calids_error", res)
        self.assertEqual(res["cvns"], ["12345678"])

    def test_nothing_answers_stops_early(self):
        conn = _FakeConn({0x02: obd.ObdError(obd.NO_OBD)})
        res = fs.read_identity(None, conn_factory=lambda: conn)
        self.assertEqual(len(conn.asked), 1)
        self.assertTrue(any("ignition" in line for line in res["lines"]))


class Gating(unittest.TestCase):
    def test_registry(self):
        self.assertIn("Ford_S197", registry.PLATFORMS)
        self.assertEqual(registry.protocol("Ford_S197"), "ford")
        self.assertTrue(registry.has_cap("Ford_S197", "obd"))
        for cap in ("read", "flash", "logger", "pin", "d2dtc"):
            self.assertFalse(registry.has_cap("Ford_S197", cap))
        self.assertNotIn("Ford_S197", registry.TESTED)

    def test_read_and_flash_refuse_before_car(self):
        # device=None: if anything tried to open the adapter it would crash
        # with AttributeError, not NotBuiltYet.
        with self.assertRaises(fs.NotBuiltYet):
            operations.dump_regions(None, 0x7E0, [(0, 0x100)], "x.bin", platform="Ford_S197")
        with self.assertRaises(fs.NotBuiltYet):
            operations.flash_firmware(None, 0x7E0, "x.bin", platform="Ford_S197")


if __name__ == "__main__":
    unittest.main()
