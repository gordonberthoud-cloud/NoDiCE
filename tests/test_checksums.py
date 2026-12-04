"""P1 ME9.0 checksum tables: check, find by shape, correct without side effects."""

import os
import random
import struct
import tempfile
import unittest

from nodice import checksums as cs
from nodice import operations

CAL_AT = 0x1CA9E0
CODE_BLOCKS = [(0x020000, 0x08FFFF), (0x090000, 0x09FFFF), (0x0A0000, 0x1BFFFF), (0x1F0000, 0x1FFFFF)]
CAL_BLOCKS = [(0x1CA540, 0x1CA9DF), (0x1C2000, 0x1C34FF), (0x1C4320, 0x1C7FFF),
              (0x1C8000, 0x1CFFFF), (0x1D0000, 0x1D7FFF), (0x1D8000, 0x1DFFFF)]


def reference_sum(data, start, end):
    """Straightforward restatement of the published rule, for cross-checking."""
    total = 0
    for a in range(start, end + 1, 2):
        total += (data[a] << 8) | data[a + 1]
    return total & 0xFFFFFFFF


def make_image(seed=1, cal_at=CAL_AT):
    rnd = random.Random(seed)
    d = bytearray(rnd.getrandbits(8) for _ in range(cs.IMAGE_SIZE))
    d[0x0A0000:0x0A0400] = b"\xFF" * 0x400
    for k, (s, e) in enumerate(CODE_BLOCKS):
        struct.pack_into(">IIII", d, 0x0A0000 + 16 * k, s, e, 0, 0xFFFFFFFF)
    for k, (s, e) in enumerate(CAL_BLOCKS):
        struct.pack_into(">IIII", d, cal_at + 16 * k, s + cs.CAL_CPU_BASE, e + cs.CAL_CPU_BASE, 0, 0xFFFFFFFF)
    # Write correct sums the slow, obvious way (several passes: blocks overlap tables).
    for _ in range(6):
        for k, (s, e) in enumerate(CODE_BLOCKS):
            c = reference_sum(d, s, e)
            struct.pack_into(">II", d, 0x0A0000 + 16 * k + 8, c, ~c & 0xFFFFFFFF)
        for k, (s, e) in enumerate(CAL_BLOCKS):
            c = reference_sum(d, s, e)
            struct.pack_into(">II", d, cal_at + 16 * k + 8, c, ~c & 0xFFFFFFFF)
    return bytes(d)


class Checksums(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.img = make_image()

    def test_sum_matches_rule(self):
        self.assertEqual(cs.word_sum(self.img, 0x1C2000, 0x1C34FF), reference_sum(self.img, 0x1C2000, 0x1C34FF))
        self.assertEqual(cs.word_sum(b"\x12\x34\xFF\xFF", 0, 3), 0x1234 + 0xFFFF)

    def test_good_image_is_all_ok(self):
        res = cs.check(self.img)
        self.assertIsNone(res["problem"])
        self.assertTrue(res["ok"])
        self.assertEqual(sum(b.table == "code" for b in res["blocks"]), len(CODE_BLOCKS))
        self.assertEqual(sum(b.table == "calibration" for b in res["blocks"]), len(CAL_BLOCKS))

    def test_cal_table_found_by_shape_anywhere(self):
        self.assertEqual(cs.find_cal_table(self.img), (CAL_AT, 6))
        other = make_image(seed=2, cal_at=0x1C8F20)
        self.assertEqual(cs.find_cal_table(other), (0x1C8F20, 6))
        self.assertTrue(cs.check(other)["ok"])

    def test_edited_map_is_caught_and_corrected(self):
        d = bytearray(self.img)
        d[0x1D5766] ^= 0x40  # a map value
        res = cs.check(bytes(d))
        self.assertFalse(res["ok"])
        wrong = [b for b in res["blocks"] if not b.ok]
        self.assertTrue(all(b.table == "calibration" for b in wrong))
        self.assertEqual(cs.find_cal_table(bytes(d)), (CAL_AT, 6))  # still found after the edit

        fixed = cs.correct(bytes(d))
        self.assertTrue(cs.check(fixed)["ok"])
        changed = [i for i in range(len(d)) if d[i] != fixed[i]]
        self.assertTrue(changed)
        fields = set()
        for b in cs.blocks(fixed):
            fields.update(range(b.where + 8, b.where + 16))
        self.assertTrue(set(changed) <= fields)
        self.assertEqual(fixed[0x1D5766], d[0x1D5766])

    def test_edited_code_is_corrected(self):
        d = bytearray(self.img)
        d[0x050000] ^= 0xFF
        self.assertFalse(cs.check(bytes(d))["ok"])
        self.assertTrue(cs.check(cs.correct(bytes(d)))["ok"])

    def test_original_untouched(self):
        d = bytearray(self.img)
        d[0x1C2010] ^= 1
        before = bytes(d)
        cs.correct(before)
        self.assertEqual(before, bytes(d))

    def test_wrong_size_refused(self):
        self.assertIn("2 MB", cs.check(b"\x00" * 0x1000)["problem"])
        with self.assertRaises(ValueError):
            cs.correct(b"\x00" * 0x1000)

    def test_unknown_layout_refused(self):
        blank = b"\xFF" * cs.IMAGE_SIZE
        self.assertIn("code checksum table", cs.check(blank)["problem"])
        no_cal = bytearray(self.img)
        no_cal[CAL_AT:CAL_AT + 96] = b"\x00" * 96
        self.assertIn("calibration", cs.check(bytes(no_cal))["problem"])
        with self.assertRaises(ValueError):
            cs.correct(bytes(no_cal))


class WholeFlashRead(unittest.TestCase):
    """A NoDiCE whole-flash read has 0xFF where the bootloader can't read."""

    def _read_like(self):
        d = bytearray(make_image())
        d[0x000000:0x020000] = b"\xFF" * 0x20000
        d[0x090000:0x0A0000] = b"\xFF" * 0x10000
        return bytes(d)

    def test_blocks_over_the_gap_are_not_checked_and_rest_is_ok(self):
        res = cs.check(self._read_like())
        self.assertTrue(res["ok"])
        self.assertEqual(res["unchecked"], 1)   # the 0x90000-0x9FFFF block
        gap = [b for b in res["blocks"] if b.unknown][0]
        self.assertEqual((gap.start, gap.end), (0x090000, 0x09FFFF))

    def test_correct_never_touches_unchecked_sums(self):
        d = bytearray(self._read_like())
        d[0x1D0000] ^= 1
        fixed = cs.correct(bytes(d))
        gap = [b for b in cs.blocks(fixed) if b.unknown][0]
        self.assertEqual(fixed[gap.where + 8:gap.where + 16], d[gap.where + 8:gap.where + 16])
        self.assertTrue(cs.check(fixed)["ok"])


class FlashPlanChecksPlan(unittest.TestCase):
    def _write(self, data):
        path = os.path.join(tempfile.mkdtemp(), "fw.bin")
        with open(path, "wb") as fh:
            fh.write(data)
        return path

    def test_good_file_reports_ok(self):
        plan = operations.flash_plan(0x7A, self._write(make_image()))
        self.assertTrue(plan["checksum"]["ok"])

    def test_bad_file_reports_wrong(self):
        d = bytearray(make_image())
        d[0x1C9000] ^= 1
        plan = operations.flash_plan(0x7A, self._write(bytes(d)))
        self.assertFalse(plan["checksum"]["ok"])
        self.assertIsNone(plan["checksum"]["problem"])


class Ui(unittest.TestCase):
    def test_warning_text_and_buttons(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        src = open(os.path.join(root, "nodice", "ui", "flash_warning.py"), encoding="utf-8").read()
        self.assertIn("Flashing failures can happen. It is recommended to have a recovery method "
                      "and in the very least a backup read before flashing.", src.replace('"\n           "', ""))
        for text in ("Go to Read", "Acknowledge and Proceed", "Don't show again"):
            self.assertIn(text, src)

    def test_setting_defaults_on(self):
        from nodice.settings import DEFAULTS
        self.assertTrue(DEFAULTS["flash_warning"])


if __name__ == "__main__":
    unittest.main()



class UncheckedBlocks(unittest.TestCase):
    """A NoDiCE read has FF over 0x000000-0x01FFFF and 0x090000-0x09FFFF; the two
    code entries over 0x090700-0x09FFFF must read "not checked", never "WRONG",
    must never be corrected, and must not stop a flash."""

    def _nodice_read(self):
        import gzip
        import os
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "nodice", "data", "xref", "volvo_P010BC00.bin.gz")
        if not os.path.exists(path):
            self.skipTest("bundled Volvo image not available")
        data = bytearray(gzip.open(path).read())
        data[0x000000:0x020000] = b"\xFF" * 0x20000
        data[0x090000:0x0A0000] = b"\xFF" * 0x10000
        return bytes(data)

    def test_unread_area_is_not_checked_not_wrong(self):
        from nodice import checksums as cs
        data = self._nodice_read()
        res = cs.check(data)
        self.assertIsNone(res["problem"])
        self.assertTrue(res["ok"])
        self.assertEqual(res["unchecked"], 2)
        text = cs.summary(res)
        self.assertIn("ALL OK", text)
        self.assertNotIn("WRONG", text)
        self.assertIn("2 not checked", text)

    def test_correct_leaves_unread_entries_alone(self):
        from nodice import checksums as cs
        data = self._nodice_read()
        self.assertEqual(cs.correct(data), data)
