"""Faster ME9 read (running B4 sums) and the bounded read CAN log."""

import os
import random
import tempfile
import unittest

from nodice.can.frame import CanFrame
from nodice.can.traffic import TrafficRecorder
from nodice.protocols.d2 import bootloader as bl
from tests.test_me9_flash import FakeMe9


def _ecu_with(data, base=0x40000):
    ecu = FakeMe9()
    ecu.mem = {base + i: b for i, b in enumerate(data)}
    return ecu


def _sample(n, seed=1):
    rnd = random.Random(seed)
    out = bytearray()
    while len(out) < n:
        kind = rnd.random()
        run = rnd.randint(1, 300)
        if kind < 0.3:
            out += b"\xFF" * run
        elif kind < 0.45:
            out += b"\x00" * run
        elif kind < 0.55:
            out += bytes(rnd.choice((0, 0xFF)) for _ in range(run))
        else:
            out += bytes(rnd.randrange(256) for _ in range(run))
    return bytes(out[:n])


class Counting(FakeMe9):
    def __init__(self):
        super().__init__()
        self.requests = 0

    def send(self, frame, timeout_ms=200):
        self.requests += 1
        super().send(frame, timeout_ms)


class SumMaths(unittest.TestCase):
    def test_byte_from_sums_matches_sbl_for_every_case(self):
        for before in range(256):
            for b in range(256):
                after = bl.sbl_sum_add(before, b)
                got = bl.byte_from_sums(before, after)
                if got is None:
                    self.assertIn(b, (0, 0xFF))
                    self.assertGreaterEqual(before, 1)
                else:
                    self.assertEqual(got, b, (before, b))

    def test_single_byte_sum_is_the_byte(self):
        for b in range(256):
            self.assertEqual(bl.sbl_sum([b]), b)


class FastRead(unittest.TestCase):
    def test_reads_exactly(self):
        data = _sample(0x3000)
        ecu = _ecu_with(data)
        self.assertEqual(bl.read_memory_fast(ecu, 0x7A, 0x40000, len(data)), data)

    def test_unaligned_start_and_size(self):
        data = _sample(0x1234, seed=5)
        ecu = _ecu_with(data, base=0x40007)
        self.assertEqual(bl.read_memory_fast(ecu, 0x7A, 0x40007, len(data)), data)

    def test_needs_fewer_requests_than_the_old_way(self):
        data = _sample(0x2000, seed=3)
        fast, slow = _ecu_with(data), _ecu_with(data)
        fast.__class__ = slow.__class__ = Counting
        fast.requests = slow.requests = 0
        bl.read_memory_fast(fast, 0x7A, 0x40000, len(data))
        bl.read_memory_checksum(slow, 0x7A, 0x40000, len(data))
        self.assertLess(fast.requests, slow.requests * 0.8)

    def test_lost_answers_fall_back_and_stay_correct(self):
        data = _sample(0x2000, seed=7)
        ecu = _ecu_with(data)
        real_send = ecu.send
        n = {"i": 0}

        def flaky(frame, timeout_ms=200):
            n["i"] += 1
            real_send(frame, timeout_ms)
            if n["i"] % 997 == 0 and ecu.queue:
                ecu.queue.pop()            # an answer lost on the way
        ecu.send = flaky
        retries = []
        self.assertEqual(bl.read_memory_fast(ecu, 0x7A, 0x40000, len(data), on_retry=retries.append), data)
        self.assertTrue(retries)

    def test_wrong_answer_is_caught_by_the_block_check(self):
        data = bytes(range(256)) * 16
        ecu = _ecu_with(data)
        real_send = ecu.send
        state = {"done": False}

        def corrupt(frame, timeout_ms=200):
            real_send(frame, timeout_ms)
            d = bytes(frame.data)
            if not state["done"] and d[1] == 0xB4 and int.from_bytes(d[2:6], "big") == 0x40100 and ecu.queue:
                q = bytearray(ecu.queue[-1]); q[2] ^= 0x10; ecu.queue[-1] = bytes(q)
                state["done"] = True
        ecu.send = corrupt
        retries = []
        self.assertEqual(bl.read_memory_fast(ecu, 0x7A, 0x40000, len(data), on_retry=retries.append), data)
        self.assertEqual(len(retries), 1)

    def test_stop(self):
        data = _sample(0x3000)
        got = bl.read_memory_fast(_ecu_with(data), 0x7A, 0x40000, len(data), should_stop=lambda: True)
        self.assertEqual(got, b"")


class BoundedLog(unittest.TestCase):
    def test_keeps_start_and_end(self):
        with tempfile.TemporaryDirectory() as d:
            rec = TrafficRecorder("Read", folder=d, max_frames=10)
            for i in range(100):
                rec.frame("TX", "HS", CanFrame(0xFFFFE, bytes([i]), extended=True))
            rec.note("finished")
            rec.close()
            text = open(rec.path, encoding="utf-8").read()
            frames = [l for l in text.splitlines() if " TX " in l]
            self.assertIn(len(frames), (9, 10))     # the note takes one of the kept slots
            self.assertTrue(frames[0].endswith(" 00") and frames[-1].endswith(" 63"))
            self.assertIn("frames in the middle not kept", text)
            self.assertLess(text.index("not kept"), text.index("finished"))

    def test_unbounded_by_default(self):
        with tempfile.TemporaryDirectory() as d:
            rec = TrafficRecorder("Flash", folder=d)
            for i in range(100):
                rec.frame("TX", "HS", CanFrame(0xFFFFE, bytes([i]), extended=True))
            rec.close()
            self.assertEqual(sum(" TX " in l for l in open(rec.path, encoding="utf-8")), 100)


if __name__ == "__main__":
    unittest.main()
