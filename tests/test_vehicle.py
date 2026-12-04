"""VIN decoding + platform rule (ported from the old getPlatfromFromVIN)."""

import unittest

from nodice.vehicle import decode_vin, platform_from_vin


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
