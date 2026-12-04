"""Reading through the P1 ME9.0 SBL, modelled on its disassembled command handler."""

import unittest

from nodice import operations
from nodice.can.frame import CanFrame
from nodice.formats import load_firmware
from nodice.platforms import p1
from nodice.protocols.d2 import bootloader as bl


class FakeMe9Sbl:
    """Answers like the SBL: 0x9C echoed only for allowed addresses, 0xB4 -> 0xB1 sum,
    and NO answer to 0xBC."""

    def __init__(self, memory):
        self.memory, self.addr, self.queue, self.sent = memory, None, [], []

    def send(self, frame, timeout_ms=200):
        d = bytes(frame.data)
        self.sent.append(d)
        if d[0] != 0x7A:
            return
        cmd, arg = d[1], int.from_bytes(d[2:6], "big")
        if cmd == 0x9C:
            if p1.me9_sbl_range_problem(arg, 1) is None:
                self.addr = arg
                self.queue.append(d)                       # echo
        elif cmd == 0xB4 and self.addr is not None and self.addr < arg:
            total = 0
            for a in range(self.addr, arg):
                total += self.memory[a]
                if total & 0xFFFF > 0xFF:
                    total = (total & 0xFF) + 1
            self.queue.append(bytes([0x7A, 0xB1, total & 0xFF, 0, 0, 0, 0, 0]))

    def send_many(self, frames, timeout_ms=200):
        for f in frames:
            self.send(f, timeout_ms)

    def receive_one(self, timeout_ms=1000):
        if self.queue:
            return CanFrame(0x1, self.queue.pop(0), extended=True)
        return None

    def clear_rx(self):
        self.queue.clear()


class Me9Read(unittest.TestCase):
    def setUp(self):
        self.mem = {a: (a * 7 + 3) & 0xFF for a in range(0x20000, 0x20040)}
        self.mem[0x20005] = 0xFF
        self.mem[0x20006] = 0x00

    def test_checksum_read_returns_the_bytes(self):
        ecu = FakeMe9Sbl(self.mem)
        data = bl.read_memory_checksum(ecu, 0x7A, 0x20000, 0x20)
        self.assertEqual(data, bytes(self.mem[a] for a in range(0x20000, 0x20020)))

    def test_me9_sbl_has_no_0xbc(self):
        ecu = FakeMe9Sbl(self.mem)
        with self.assertRaises(RuntimeError):
            bl.read_memory_me7(ecu, 0x7A, 0x20000, 1)

    def test_operations_picks_checksum_for_me9_sbl(self):
        sbl = load_firmware(p1.ME9_SBL_PATH)
        ecu = FakeMe9Sbl(self.mem)
        data = operations._sbl_read(ecu, 0x7A, sbl, 0x20010, 4, lambda n: None, lambda: False, None)
        self.assertEqual(data, bytes(self.mem[a] for a in range(0x20010, 0x20014)))
        self.assertFalse(any(f[1] == 0xBC for f in ecu.sent))


class Me9Ranges(unittest.TestCase):
    def test_boot_area_refused(self):
        self.assertIn("0x20000", p1.me9_sbl_range_problem(0x0, 0x1000))

    def test_blocked_window_refused(self):
        self.assertIsNotNone(p1.me9_sbl_range_problem(0x8F000, 0x2000))

    def test_good_ranges(self):
        self.assertIsNone(p1.me9_sbl_range_problem(0x20000, 0x70000))
        self.assertIsNone(p1.me9_sbl_range_problem(0xA0000, 0x160000))

    def test_read_refuses_before_touching_the_car(self):
        with self.assertRaises(ValueError):
            operations.dump_memory(object(), 0x7A, 0x0, 0x1000, "/nonexistent")


if __name__ == "__main__":
    unittest.main()
