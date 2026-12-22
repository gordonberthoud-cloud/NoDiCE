import unittest

from nodice.progress_addr import track_address


class TrackAddressTest(unittest.TestCase):
    def test_no_address_callback_returns_plain_progress(self):
        seen = []
        cb = track_address([(0x20000, 0x100)], seen.append, None)
        cb(6)
        self.assertEqual(seen, [6])

    def test_follows_bytes_across_regions(self):
        prog, addrs = [], []
        cb = track_address([(0x20000, 0x200), (0xA0000, 0x200)], prog.append, addrs.append, step=0x100)
        self.assertEqual(addrs, [0x20000])          # shown before the first byte
        for _ in range(0x200 // 0x40):
            cb(0x40)
        cb(0x40)
        self.assertEqual(sum(prog), 0x240)
        self.assertEqual(addrs, [0x20000, 0x20100, 0xA0000])
        cb(0x1C0)
        self.assertEqual(addrs[-1], 0xA01FF)        # end: last byte of last region

    def test_throttled_to_one_update_per_step(self):
        addrs = []
        cb = track_address([(0x20000, 0x1000)], None, addrs.append, step=0x400)
        for _ in range(0x1000 // 6):
            cb(6)
        self.assertEqual([a // 0x400 for a in addrs], [0x80, 0x81, 0x82, 0x83])
        self.assertEqual(len(addrs), 4)

    def test_write_me9_reports_addresses(self):
        from nodice.protocols.d2 import bootloader
        calls = []
        orig = (bootloader.set_address, bootloader._drain_flow, bootloader.verify_me9)
        bootloader.set_address = lambda *a, **k: None
        bootloader._drain_flow = lambda *a, **k: None
        bootloader.verify_me9 = lambda *a, **k: None

        class Ch:
            def send_many(self, *a): pass
            def clear_rx(self): pass
        try:
            data = bytes(range(256)) * 8          # 2 KB, nothing blank
            cb = track_address([(0x20000, len(data))], None, calls.append, step=0x400)
            bootloader.write_me9(Ch(), 0x7A, [(0x20000, data)], cb)
        finally:
            bootloader.set_address, bootloader._drain_flow, bootloader.verify_me9 = orig
        self.assertEqual([a // 0x400 for a in calls], [0x80, 0x81])
        self.assertEqual(calls[0], 0x20000)


if __name__ == "__main__":
    unittest.main()
