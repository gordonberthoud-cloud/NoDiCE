"""Which files would write an ECU's boot area (operations.boot_area_in)."""

import unittest

from nodice.operations import boot_area_in


class BootArea(unittest.TestCase):
    def test_p1_is_known(self):
        self.assertIsNone(boot_area_in("P1", 0x7A, [(0x20000, 0x90000), (0xA0000, 0x200000)]))
        self.assertEqual(boot_area_in("P1", 0x7A, [(0x10000, 0x90000)]), (0x10000, 0x20000))
        self.assertEqual(boot_area_in("P1", 0x7A, [(0x20000, 0x200000)]), (0x90000, 0xA0000))

    def test_others_are_a_careful_guess(self):
        self.assertEqual(boot_area_in("P2", 0x7A, [(0, 0x100000)]), (0, 0x8000))
        self.assertIsNone(boot_area_in("P2", 0x7A, [(0x8000, 0x100000)]))
        for base in (0x80000000, 0xA0000000):
            self.assertEqual(boot_area_in("VAG", 1, [(base, base + 0x400000)]), (base, base + 0x20000))
            self.assertIsNone(boot_area_in("VAG", 1, [(base + 0x20000, base + 0x400000)]))


if __name__ == "__main__":
    unittest.main()
