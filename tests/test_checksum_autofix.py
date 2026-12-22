"""Correcting checksums as part of a flash: what is written, and what is refused."""

import os
import tempfile
import unittest

from nodice import checksums as cs
from nodice import fast_ops, operations
from nodice.platforms import p1
from tests.test_checksums import make_image

FULL_START = p1.me9_regions_for(0x020000)
BLOCK_ONLY = p1.me9_regions_for(0x1E0000)


class CorrectForFlash(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.good = make_image()

    def edited(self, *addresses):
        d = bytearray(self.good)
        for a in addresses:
            d[a] ^= 0x40
        return bytes(d)

    def test_good_file_comes_back_byte_for_byte(self):
        out, fixed = cs.correct_for_flash(self.good, FULL_START)
        self.assertEqual((out, fixed), (self.good, []))

    def test_edited_map_is_corrected_and_only_sum_fields_change(self):
        data = self.edited(0x1D5766)
        keep = bytes(data)
        out, fixed = cs.correct_for_flash(data, FULL_START)
        self.assertEqual(data, keep)                       # the file's own bytes never change
        self.assertTrue(cs.check(out)["ok"])
        self.assertIn((0x1D0000, 0x1D7FFF), [(b.start, b.end) for b in fixed])
        allowed = {i for b in fixed for i in range(b.where + 8, b.where + 16)}
        self.assertTrue({i for i in range(len(out)) if out[i] != data[i]} <= allowed)
        self.assertEqual(out, cs.correct(data))            # the same result as Save corrected copy

    def test_every_block_reported_was_really_wrong(self):
        data = self.edited(0x1D5766, 0x030000)
        out, fixed = cs.correct_for_flash(data, FULL_START)
        for b in fixed:
            self.assertNotEqual(out[b.where + 8:b.where + 16], data[b.where + 8:b.where + 16])
        self.assertEqual(len(cs.describe_fixed(fixed)), len(fixed))

    def test_unknown_files_are_refused_not_passed_off_as_fixed(self):
        for bad in (b"\xFF" * cs.IMAGE_SIZE, b"\x00" * 0x1000, b"\x00" * cs.IMAGE_SIZE):
            with self.assertRaises(ValueError):
                cs.correct_for_flash(bad, FULL_START)

    def test_missing_calibration_table_is_refused(self):
        d = bytearray(self.good)
        at, n = cs.find_cal_table(self.good)
        d[at:at + 16 * n] = b"\x00" * (16 * n)
        with self.assertRaises(ValueError):
            cs.correct_for_flash(bytes(d), FULL_START)

    def test_block_in_an_area_this_flash_does_not_write_is_refused(self):
        # 0x90000-0x9FFFF is never written by the normal flash: the ECU keeps its
        # own bytes there, so a sum made from the file's bytes proves nothing.
        data = self.edited(0x095000)
        for regions in (FULL_START, fast_ops.NORMAL_AREA):
            with self.assertRaises(ValueError) as cm:
                cs.correct_for_flash(data, regions)
            self.assertIn("0x090000-0x09FFFF", str(cm.exception))
        out, _fixed = cs.correct_for_flash(data, (fast_ops.FULL,))   # boot writes allowed
        self.assertTrue(cs.check(out)["ok"])

    def test_small_start_address_refuses_map_corrections(self):
        with self.assertRaises(ValueError):
            cs.correct_for_flash(self.edited(0x1D5766), BLOCK_ONLY)

    def test_unread_area_stays_unchecked_and_untouched(self):
        d = bytearray(self.edited(0x1D5766))
        d[0x000000:0x020000] = b"\xFF" * 0x20000
        d[0x090000:0x0A0000] = b"\xFF" * 0x10000
        out, fixed = cs.correct_for_flash(bytes(d), FULL_START)
        self.assertNotIn(0x090000, [b.start for b in fixed])
        self.assertTrue(cs.check(out)["ok"])

    def test_adjoining_regions_count_as_one(self):
        self.assertTrue(cs._all_written(10, 30, ((20, 40), (0, 20))))
        self.assertFalse(cs._all_written(10, 30, ((21, 40), (0, 20))))
        self.assertFalse(cs._all_written(10, 30, ((0, 20),)))


class CorrectedCopy(unittest.TestCase):
    def test_flash_plan_uses_the_corrected_bytes_and_the_original_is_untouched(self):
        d = bytearray(make_image())
        d[0x1C9000] ^= 1
        folder = tempfile.mkdtemp()
        original = os.path.join(folder, "tune.bin")
        with open(original, "wb") as fh:
            fh.write(d)
        stamp = os.stat(original).st_mtime_ns
        plan = operations.flash_plan(0x7A, original)
        self.assertFalse(plan["checksum"]["ok"])
        image, _fixed = cs.correct_for_flash(bytes(d), plan["regions"])
        copy = cs.CorrectedCopy(image, original)
        self.assertEqual(os.path.basename(copy.path), "tune.bin")
        again = operations.flash_plan(0x7A, copy.path)
        self.assertTrue(again["checksum"]["ok"])
        self.assertEqual(again["regions"], plan["regions"])
        # What would go to the ECU: the corrected image, cut the usual way.
        self.assertEqual(operations._me9_plan(copy.path, 0),
                         [(lo, image[lo:hi]) for lo, hi in plan["regions"]])
        self.assertEqual(fast_ops.load_full_image(copy.path), image)
        copy.remove()
        self.assertFalse(os.path.exists(copy.folder))
        with open(original, "rb") as fh:
            self.assertEqual(fh.read(), bytes(d))
        self.assertEqual(os.stat(original).st_mtime_ns, stamp)


if __name__ == "__main__":
    unittest.main()
