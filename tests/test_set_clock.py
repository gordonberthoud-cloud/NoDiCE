"""Set clock: listens on the MS bus and reports what the DIM said."""

import unittest
from unittest import mock

from nodice import operations
from nodice.can.frame import CanFrame


class _Bus:
    def __init__(self, script=None):
        self.sent = []
        self.script = script or (lambda data: [])
        self.pending = []

    def send(self, frame, timeout_ms=200):
        self.sent.append(bytes(frame.data))
        self.pending.extend(self.script(bytes(frame.data)))

    def send_many(self, frames, timeout_ms=200):
        for f in frames:
            self.send(f, timeout_ms)

    def receive(self, max_frames=16, timeout_ms=100):
        out, self.pending = self.pending[:max_frames], self.pending[max_frames:]
        return out


def _conn_factory(ms):
    class Conn:
        def __init__(self, *a, **kw):
            assert kw.get("ms_pass_all") is True
            self.can, self.ms, self.ms_error = _Bus(), ms, None

        @property
        def buses(self):
            return [self.can, self.ms]

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False
    return Conn


def _run(script):
    ms = _Bus(script)
    notes = []
    with mock.patch.object(operations, "D2Connection", _conn_factory(ms)), \
         mock.patch.object(operations, "MS_LISTEN_S", 0.01), \
         mock.patch.object(operations, "CLOCK_SETTLE_S", 0.01), \
         mock.patch.object(operations, "DIM_REPLY_S", 0.01), \
         mock.patch.object(operations, "CLOCK_GAP_S", 0.01), \
         mock.patch.object(operations, "RECORD_TRAFFIC", False):
        diag = operations.set_clock(object(), None, notes.append)
    return ms, diag, notes


def _f(*b):
    return CanFrame(0x00400003, bytes(b), extended=True)


class SetClock(unittest.TestCase):
    def test_sends_same_bytes_as_old_tool_after_wake(self):
        ms, diag, notes = _run(lambda d: [])
        wake = bytes([0xFF, 0xC8, 0, 0, 0, 0, 0, 0])
        self.assertEqual(ms.sent[0], wake)
        clocks = [d for d in ms.sent if d[1:6] == bytes([0x51, 0xB0, 0x07, 0x01, 0xFF])]
        self.assertEqual(len(clocks), operations.CLOCK_REPEATS)
        self.assertEqual(diag["time_replies"][0][0], "silent")
        self.assertTrue(any("heard NOTHING" in n for n in notes), notes)
        self.assertTrue(any("NO reply" in n for n in notes), notes)

    def test_dim_ident_and_time_accepted(self):
        def script(d):
            if d[1:4] == bytes([0x51, 0xB9, 0xF0]):
                return [_f(0xCE, 0x51, 0xF9, 0xF0, 1, 2, 3, 4)]
            if d[1:3] == bytes([0x51, 0xB0]):
                return [_f(0x19, 0x22, 0x33, 0, 0, 0, 0, 0), _f(0xCB, 0x51, 0xF0, 0x07)]
            return [_f(0x00, 0x11, 0x22, 0, 0, 0, 0, 0)]
        _ms, diag, notes = _run(script)
        self.assertEqual(diag["dim_ident"][0], "ok")
        self.assertTrue(any("ACCEPTED" in n for n in notes), notes)
        self.assertTrue(any("MS bus is alive" in n for n in notes), notes)

    def test_dim_refusal_reported(self):
        def script(d):
            if d[1:3] == bytes([0x51, 0xB0]):
                return [_f(0xCC, 0x51, 0x7F, 0xB0, 0x12)]
            return []
        _ms, diag, notes = _run(script)
        self.assertTrue(any("REFUSED" in n and "7F B0 12" in n for n in notes), notes)

    def test_broadcast_with_0x51_is_not_mistaken_for_dim(self):
        _ms, diag, _ = _run(lambda d: [_f(0x81, 0x51, 0x00, 0x00)])
        self.assertEqual(diag["dim_ident"][0], "silent")

    def test_log_has_rx_frames_and_is_closed(self):
        import tempfile, os
        from nodice.can import traffic
        from nodice.can.traffic import RecordingChannel
        with tempfile.TemporaryDirectory() as tmp:
            ms = _Bus(lambda d: [_f(0xCB, 0x51, 0xF0, 0x07)] if d[1:3] == bytes([0x51, 0xB0]) else [])

            class Conn(_conn_factory(ms)):
                def __init__(self, *a, recorder=None, **kw):
                    super().__init__(*a, **kw)
                    self.ms = RecordingChannel(ms, recorder, "MS")

            with mock.patch.object(traffic, "can_log_dir", lambda: tmp), \
                 mock.patch.object(operations, "D2Connection", Conn), \
                 mock.patch.object(operations, "MS_LISTEN_S", 0.01), \
                 mock.patch.object(operations, "CLOCK_SETTLE_S", 0.01), \
                 mock.patch.object(operations, "DIM_REPLY_S", 0.01), \
                 mock.patch.object(operations, "CLOCK_GAP_S", 0.01), \
                 mock.patch.object(operations, "RECORD_TRAFFIC", True):
                operations.set_clock(object(), None, lambda m: None)
            (name,) = os.listdir(tmp)
            text = open(os.path.join(tmp, name)).read()
        self.assertIn("RX  MS", text)
        self.assertIn("CB 51 F0 07", text)
        self.assertIn("ACCEPTED", text)
        self.assertIn("log closed", text)


if __name__ == "__main__":
    unittest.main()
