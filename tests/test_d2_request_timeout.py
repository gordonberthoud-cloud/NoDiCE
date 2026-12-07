"""A D2 request gives up on time even when other modules keep chattering."""

import time
import unittest

from nodice.can.channel import CanChannel
from nodice.can.frame import CanFrame
from nodice.protocols.d2 import request


class _ChattyBus(CanChannel):
    """Never answers, but delivers a body-bus broadcast frame every 10 ms."""

    def __init__(self, reply=None):
        self.reply = reply

    def send(self, frame, timeout_ms=200):
        pass

    def receive(self, max_frames=16, timeout_ms=100):
        time.sleep(min(timeout_ms, 10) / 1000.0)
        if self.reply:
            return [self.reply.pop(0)]
        return [CanFrame(0x12404002, bytes([0x00, 0x1A, 0x00, 1, 2, 3, 4, 5]), extended=True)]


class Timeout(unittest.TestCase):
    def test_chatter_does_not_keep_the_request_waiting(self):
        t0 = time.monotonic()
        with self.assertRaises(RuntimeError) as cm:
            request.process(_ChattyBus(), 0x1A, [0xAE, 0x11], timeout_ms=300, trim=True)
        self.assertIn("timeout", str(cm.exception))
        self.assertLess(time.monotonic() - t0, 1.5)

    def test_normal_answer_still_read(self):
        bus = _ChattyBus([CanFrame(0x00800021, bytes([0xCD, 0x1A, 0xEE, 0x11, 0x12, 0x34, 0, 0]))])
        self.assertEqual(request.process(bus, 0x1A, [0xAE, 0x11], timeout_ms=300, trim=True),
                         bytes([0x12, 0x34]))


if __name__ == "__main__":
    unittest.main()
