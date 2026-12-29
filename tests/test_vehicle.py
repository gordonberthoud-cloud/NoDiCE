"""VIN decoding + platform rule (ported from the old getPlatfromFromVIN)."""

import unittest

from nodice.vehicle import (decode_vehicle_config, decode_vin, platform_from_vin,
                            tyre_circumference_mm)


class Vin(unittest.TestCase):
    def test_finds_vin_in_reply_bytes(self):
        raw = b"\x01\x02" + b"YV1MS382572123456" + b"\x00"
        self.assertEqual(decode_vin(raw), "YV1MS382572123456")

    def test_no_vin(self):
        self.assertIsNone(decode_vin(b"\x00\x01\x02 hello"))

    def test_platforms_match_old_tool(self):
        self.assertEqual(platform_from_vin("YV1MS382572123456"), "P1")
        self.assertEqual(platform_from_vin("YV1RS592162123456"), "P2")
        self.assertEqual(platform_from_vin("YV1LS55A0X1234567"), "P80")
        self.assertEqual(platform_from_vin("YV1AS982581234567"), "P3")
        self.assertIsNone(platform_from_vin("WF0XXXGCDX1234567"))
        self.assertIsNone(platform_from_vin(None))


class VehicleConfig(unittest.TestCase):
    def test_tyre_circumference_steps(self):
        self.assertEqual(tyre_circumference_mm(1), 1905)
        self.assertEqual(tyre_circumference_mm(9), 2025)
        self.assertEqual(tyre_circumference_mm(16), 2040)
        self.assertIsNone(tyre_circumference_mm(10))

    def test_decode_keeps_raw_and_reads_tyre_byte(self):
        raw = bytes([0x50, 0xFC, 0, 0, 0, 0, 5, 0, 0])  # byte 6 = 5 -> 1965 mm
        cfg = decode_vehicle_config(raw)
        self.assertEqual(cfg["raw"], raw)
        self.assertTrue(cfg["hex"].startswith("50 FC"))
        self.assertEqual(cfg["tyre"], {"index": 5, "mm": 1965})

    def test_decode_short_reply_has_no_tyre(self):
        self.assertIsNone(decode_vehicle_config(b"\x50\xFC")["tyre"])


if __name__ == "__main__":
    unittest.main()


class DescribeVin(unittest.TestCase):
    def test_p1_s40(self):
        from nodice.vehicle import describe_vin
        car = describe_vin("YV1MS382572123456")
        self.assertEqual((car["make"], car["model"], car["year"], car["platform"]), ("Volvo", "S40", 2007, "P1"))
        self.assertIn("B5244S4", car["engine"])
        self.assertTrue(car["me9"])

    def test_c30_t5(self):
        from nodice.vehicle import describe_vin
        car = describe_vin("YV1MK672282123456")
        self.assertEqual((car["model"], car["year"]), ("C30", 2008))
        self.assertIn("B5254T7", car["engine"])

    def test_us_2010_layout(self):
        from nodice.vehicle import describe_vin
        car = describe_vin("YV1612FS5C2123456")
        self.assertEqual((car["platform"], car["year"]), ("P3", 2012))
        self.assertIsNone(car["engine"])

    def test_bcd_part_numbers(self):
        from nodice.vehicle import decode_ecu_ident
        parts, _ = decode_ecu_ident(bytes([0xF0, 0x30, 0x72, 0x98, 0x26, 0x00, 0x00, 0x00, 0x00]))
        self.assertEqual(parts, ["30729826"])


class ModuleIdent(unittest.TestCase):
    def test_haldex_part_numbers_with_revision(self):
        # The real Haldex DEM B9 F0 reply (read off a P1 car): two part numbers,
        # each a run of BCD digits then an ASCII revision letter after spaces.
        from nodice.vehicle import decode_module_ident
        raw = bytes([0x00, 0x08, 0x66, 0x74, 0x61, 0x20, 0x20, 0x41,
                     0x30, 0x64, 0x64, 0x81, 0x20, 0x20, 0x41])
        parts, _ = decode_module_ident(raw)
        self.assertEqual(parts, ["8667461 A", "30646481 A"])

    def test_falls_back_to_engine_rule_without_revision(self):
        # No revision letter -> identical to the engine ECU decode.
        from nodice.vehicle import decode_ecu_ident, decode_module_ident
        raw = bytes([0xF0, 0x30, 0x72, 0x98, 0x26, 0x00, 0x00, 0x00, 0x00])
        self.assertEqual(decode_module_ident(raw), decode_ecu_ident(raw))
