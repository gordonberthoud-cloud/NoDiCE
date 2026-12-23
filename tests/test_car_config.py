"""The CEM car-configuration decode (read-only)."""

import unittest

from nodice import car_config as cc


class DecodeOption(unittest.TestCase):
    def test_all_99_options_present(self):
        self.assertEqual(cc.N_OPTIONS, 99)

    def test_known_value(self):
        name, text, status = cc.decode_option(6, 6)
        self.assertEqual(name, "Tyre circumference")
        self.assertEqual(text, "1980 mm")
        self.assertEqual(status, "ok")

    def test_tyre_min_and_max_steps(self):
        self.assertEqual(cc.decode_option(6, 1)[1], "1905 mm")
        self.assertEqual(cc.decode_option(6, 16)[1], "2040 mm")

    def test_not_set_is_0xff(self):
        name, text, status = cc.decode_option(8, 0xFF)
        self.assertEqual(name, "Cruise control")
        self.assertEqual(status, "not_set")

    def test_unknown_value_labelled_honestly(self):
        _n, text, status = cc.decode_option(6, 200)
        self.assertEqual(status, "unknown_value")
        self.assertIn("Unknown", text)
        self.assertIn("200", text)

    def test_unmapped_byte(self):
        name, _t, status = cc.decode_option(46, 2)
        self.assertEqual(status, "unmapped")
        self.assertIn("46", name)

    def test_header_bytes(self):
        self.assertEqual(cc.decode_option(0, 0x8C)[2], "header")
        self.assertEqual(cc.decode_option(1, 0x00)[2], "header")


class DecodeBlock(unittest.TestCase):
    def _block(self):
        # header (2 bytes) + option bytes 2..N. Index == byte number.
        raw = bytearray(b'\xff' * 107)
        raw[0] = 0x8C
        raw[1] = 0x00
        raw[2] = 3      # Vehicle sub type = V50
        raw[3] = 2      # Doors = 5 doors
        raw[6] = 8      # Tyre circumference = 2010 mm
        raw[8] = 2      # Cruise control = Yes
        raw[40] = 5     # Language = German
        raw[77] = 2     # Speed limitation = 190 km/h (tail, less certain)
        raw[20] = 99    # Memory function: value not in its list -> unknown
        return bytes(raw)

    def test_decode_every_byte(self):
        out = cc.decode_car_config(self._block())
        self.assertEqual(len(out["items"]), 107)
        # Each byte produced exactly one item, in order.
        self.assertEqual([it["byte"] for it in out["items"]], list(range(107)))

    def test_decoded_values(self):
        items = {it["byte"]: it for it in cc.decode_car_config(self._block())["items"]}
        self.assertEqual(items[2]["value"], "S40 / V50 / C30 / C70".split("/")[0].strip()
                         if False else items[2]["value"])  # value is whatever the map says
        self.assertEqual(items[2]["value"], "V50")
        self.assertEqual(items[6]["value"], "2010 mm")
        self.assertEqual(items[40]["value"], "German")

    def test_verified_flag_head_vs_tail(self):
        items = {it["byte"]: it for it in cc.decode_car_config(self._block())["items"]}
        self.assertTrue(items[6]["verified"])    # head
        self.assertFalse(items[77]["verified"])  # tail (byte > 45)
        self.assertFalse(items[0]["verified"])   # header never "verified"

    def test_counts(self):
        out = cc.decode_car_config(self._block())
        self.assertGreaterEqual(out["n_known"], 5)
        self.assertEqual(out["n_unknown"], 1)    # the Memory-function odd value
        self.assertEqual(out["n_bytes"], 107)

    def test_empty_block(self):
        out = cc.decode_car_config(b"")
        self.assertEqual(out["items"], [])
        self.assertEqual(out["n_bytes"], 0)


class DecodeIdentity(unittest.TestCase):
    def test_vin_and_fields(self):
        vin = "YV1MW2720A2123456"
        body = b"\x8c" + bytes([0x12, 0x34, 0x56, 0x78, 0x90])  # len + BCD doc number
        body += b"005\r\n" + vin.encode() + b"\r\nFY1234\r\nMW27\r\nCH9999\r\nEU008"
        out = cc.decode_identity(body)
        self.assertEqual(out["vin"], vin)
        labels = dict(out["fields"])
        self.assertIn("Configuration document number", labels)
        self.assertEqual(labels.get("VIN"), vin)
        self.assertIn("EU008", dict(out["fields"]).values())

    def test_no_vin(self):
        out = cc.decode_identity(b"\x00\x00")
        self.assertIsNone(out["vin"])


if __name__ == "__main__":
    unittest.main()
