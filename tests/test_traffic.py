"""CAN traffic recording during Read / Flash."""

import os
import tempfile
import unittest

from nodice.can import traffic
from nodice.can.channel import CanChannel
from nodice.can.frame import CanFrame


class Fake(CanChannel):
    def __init__(self):
        self.sent = []
        self.inbox = [CanFrame(0x00800021, bytes([0x7A, 0x9C]))]

    def send(self, frame, timeout_ms=200):
        self.sent.append(frame)

    def receive(self, max_frames=16, timeout_ms=100):
        out, self.inbox = self.inbox, []
        return out


class Traffic(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def test_records_tx_rx_and_notes(self):
        rec = traffic.TrafficRecorder("Flash", folder=self.dir)
        ch = traffic.RecordingChannel(Fake(), rec, "HS")
        status = []
        say = traffic.noting(rec, status.append)
        say("step 3/6: Erasing")
        ch.send(CanFrame(0x000FFFFE, bytes([0x7A, 0x9C, 0, 2, 0, 0])))
        self.assertEqual(len(ch.receive()), 1)
        rec.close(error=RuntimeError("ECU stopped answering"))
        rec.frame("TX", "HS", CanFrame(1, b""))       # after close: ignored, no crash
        text = open(rec.path, encoding="utf-8").read()
        self.assertEqual(status, ["step 3/6: Erasing"])
        self.assertIn("--  step 3/6: Erasing", text)
        self.assertRegex(text, r"TX  HS   000FFFFE  7A 9C 00 02 00 00")
        self.assertRegex(text, r"RX  HS   00800021  7A 9C")
        self.assertIn("ERROR: ECU stopped answering", text)
        self.assertTrue(os.path.basename(rec.path).startswith("Flash_"))

    def test_keeps_only_newest(self):
        for _ in range(5):
            traffic.TrafficRecorder("Read", folder=self.dir, keep=3).close()
        self.assertEqual(len([n for n in os.listdir(self.dir) if n.endswith(".log")]), 3)

    def test_tail_of_big_log(self):
        path = os.path.join(self.dir, "Read_x.log")
        with open(path, "w") as fh:
            for i in range(20000):
                fh.write(f"line {i}\n")
        lines, cut = traffic.tail(path, 100)
        self.assertTrue(cut)
        self.assertEqual(lines[-1], "line 19999")
        self.assertEqual(len(lines), 100)


if __name__ == "__main__":
    unittest.main()


class FrameText(unittest.TestCase):
    def test_parse(self):
        from nodice.operations import parse_frame_text
        self.assertEqual(parse_frame_text("0x000FFFFE", "7A 9C 00 02"), (0xFFFFE, bytes([0x7A, 0x9C, 0, 2])))
        self.assertEqual(parse_frame_text("7e0", "021003"), (0x7E0, bytes([2, 0x10, 3])))
        self.assertEqual(parse_frame_text("123", ""), (0x123, b""))
        for bad in (("", "00"), ("zz", "00"), ("123", "1 2 3 4 5 6 7 8 9"), ("123", "0g"), ("2FFFFFFF", "")):
            with self.assertRaises(ValueError):
                parse_frame_text(*bad)


class KeepAwake(unittest.TestCase):
    def test_noop_off_windows(self):
        import sys
        from nodice import power
        if sys.platform != "win32":
            self.assertFalse(power.keep_awake(True))
            self.assertFalse(power.keep_awake(False))
