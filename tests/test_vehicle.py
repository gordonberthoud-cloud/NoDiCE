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
