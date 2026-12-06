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
        for cap in ("read", "flash", "pin", "d2dtc"):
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


class _FakeObd:
    """ObdConnection stand-in for logging/scan: answers from a dict of
    request-bytes -> reply (or exception)."""

    def __init__(self, answers):
        self.answers, self.asked = answers, []

        class _Ch:
            def clear_rx_buffer(self_inner):
                pass
        self._ch = _Ch()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def request(self, payload, timeout=1.0):
        payload = bytes(payload)
        self.asked.append(payload)
        ans = self.answers.get(payload, obd.ObdError("the ECU refused: request out of range"))
        if isinstance(ans, Exception):
            raise ans
        return ans


class Logging(unittest.TestCase):
    def test_request_encoding(self):
        self.assertEqual(fs.param_request(0x01000C), b"\x01\x0C")
        self.assertEqual(fs.param_request(0x221172), b"\x22\x11\x72")
        with self.assertRaises(ValueError):
            fs.param_request(0x7FB1C4)       # a Volvo RAM address isn't a Ford request

    def test_value_and_scaling(self):
        rpm = [p for p in fs.standard_parameters() if p.name == "rpm"][0]
        raw = fs.param_value(rpm.addr, rpm.size, b"\x41\x0C\x1A\xF8")
        self.assertEqual(rpm.format_value(raw), 1726.0)
        ect = [p for p in fs.standard_parameters() if p.name == "ect"][0]
        self.assertEqual(ect.format_value(fs.param_value(ect.addr, 1, b"\x41\x05\x7B")), 83.0)
        self.assertEqual(fs.param_value(0x221172, 2, b"\x62\x11\x72\x01\x02"), 0x0102)

    def test_standard_set_passes_logger_checks(self):
        for p in fs.standard_parameters():
            self.assertTrue(0 < p.addr <= 0xFFFFFF)
            self.assertIn(p.size, (1, 2, 4))

    def test_session_polls_and_skips_refused(self):
        params = fs.standard_parameters()[:2]          # rpm, vss
        params.append(fs.scan_parameters([(0x1172, b"\x00\x10")])[0])
        params[-1].enabled = True
        fake = _FakeObd({b"\x01\x0C": b"\x41\x0C\x0F\xA0", b"\x01\x0D": b"\x41\x0D\x32"})
        s = operations.FordLoggerSession(None, params, pins=None, obd_factory=lambda: fake)
        with s._open() as conn:
            s._register(conn.can)
            self.assertEqual(s._poll(conn.can), [0x0FA0, 0x32, 0])
            n = len(fake.asked)
            s._poll(conn.can)
            self.assertEqual(len(fake.asked) - n, 2)    # refused DID not asked again

    def test_session_raises_when_nothing_answers(self):
        params = fs.standard_parameters()[:2]
        fake = _FakeObd({b"\x01\x0C": obd.ObdError(obd.NO_OBD), b"\x01\x0D": obd.ObdError(obd.NO_OBD)})
        s = operations.FordLoggerSession(None, params, pins=None, obd_factory=lambda: fake)
        with s._open() as conn:
            with self.assertRaises(obd.ObdError):
                s._poll(conn.can)

    def test_factory_picks_by_platform(self):
        self.assertIsInstance(operations.logger_session(None, [], None, platform="Ford_S197"),
                              operations.FordLoggerSession)
        self.assertIs(type(operations.logger_session(None, [], None, platform="P1")),
                      operations.LoggerSession)
        self.assertTrue(registry.has_cap("Ford_S197", "logger"))


class Scan(unittest.TestCase):
    def test_scan_finds_answers(self):
        fake = _FakeObd({b"\x22\x11\x01": b"\x62\x11\x01\x05",
                         b"\x22\x11\x03": b"\x62\x11\x03" + b"ABCDEFGH"})
        found = fs.scan_mode22(fake, ranges=((0x1100, 0x1104),))
        self.assertEqual(found, [(0x1101, b"\x05"), (0x1103, b"ABCDEFGH")])
        self.assertTrue(all(p[0] == 0x22 for p in fake.asked))
        params = fs.scan_parameters(found)
        self.assertEqual([p.name for p in params], ["DID_1101"])   # 8-byte record not a value
        self.assertFalse(params[0].enabled)

    def test_scan_gives_up_when_silent(self):
        class Silent(_FakeObd):
            def request(self, payload, timeout=1.0):
                raise obd.ObdError("no answer from the engine ECU")
        with self.assertRaises(obd.ObdError):
            fs.scan_mode22(Silent({}), ranges=((0x1100, 0x11FF),), max_silent=5)
