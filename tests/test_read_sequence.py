"""Read ECU memory: right bootloader for P1 ME9.0, bounded waits, always wake up."""

import time
import unittest
from unittest import mock

from nodice import operations
from nodice.formats import load_firmware
from nodice.j2534 import constants as c
from nodice.platforms import p1
from nodice.protocols.d2 import bootloader as bl


class _QuietBus:
    """A CAN channel where nothing ever answers."""

    def __init__(self):
        self.sent = []

    def send(self, frame, timeout_ms=200):
        self.sent.append(bytes(frame.data))

    def send_many(self, frames, timeout_ms=200):
        for f in frames:
            self.send(f, timeout_ms)

    def receive_one(self, timeout_ms=1000):
        time.sleep(min(timeout_ms, 5) / 1000.0)  # pretend to wait, but fast
        return None

    def clear_rx(self):
        pass


class BuiltInSbl(unittest.TestCase):
    def test_engine_ecu_gets_the_me9_sbl(self):
        path = operations.resolve_sbl(p1.ECM_ADDRESS, None)
        sbl = load_firmware(path)
        self.assertEqual(sbl.call, 0x7F81D0)
        self.assertEqual([a for a, _ in sbl.chunks], [0x7F81D0])
        self.assertNotEqual(sbl.call, 0x31C000)  # the P2 ME7 address the old CLI used

    def test_user_choice_wins(self):
        self.assertEqual(operations.resolve_sbl(0x7A, "mine.vbf"), "mine.vbf")

    def test_other_modules_have_none(self):
        self.assertIsNone(operations.resolve_sbl(0x6E, None))


class BoundedWaits(unittest.TestCase):
    def test_one_try_waits_one_window_not_ten(self):
        bus = _QuietBus()
        t0 = time.monotonic()
        self.assertFalse(bl.write_and_check(bus, bl._frame(0x7A, [0x9C]), [0x9C], timeout_ms=60))
        self.assertLess(time.monotonic() - t0, 0.5)

    def test_set_address_reports_each_try_and_gives_up(self):
        bus, notes = _QuietBus(), []
        with mock.patch.object(bl, "write_and_check", return_value=False), \
             mock.patch.object(bl.time, "sleep"):
            with self.assertRaises(RuntimeError) as cm:
                bl.set_address(bus, 0x7A, 0x7F81D0, notes.append)
        self.assertEqual(len(notes), bl.SET_ADDRESS_TRIES)
        self.assertIn("0x7F81D0", str(cm.exception))


class _FakeConn:
    def __init__(self, *a, **k):
        self.can, self.ms, self.ms_error = _QuietBus(), _QuietBus(), None

    @property
    def buses(self):
        return [self.can, self.ms]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


WAKE = bytes([0xFF, 0xC8, 0, 0, 0, 0, 0, 0])


class AlwaysWakes(unittest.TestCase):
    def test_wakes_both_buses_after_a_failure(self):
        conns = []

        def make(*a, **k):
            conns.append(_FakeConn())
            return conns[-1]

        with mock.patch.object(operations, "D2Connection", side_effect=make), \
             mock.patch.object(bl, "fall_asleep"), \
             mock.patch.object(bl, "start_pbl"), \
             mock.patch.object(bl, "transfer_data", side_effect=RuntimeError("no 0x9C")):
            with self.assertRaises(RuntimeError):
                operations.dump_memory(object(), 0x7A, 0x20000, 16, "/nonexistent/x.bin")
        self.assertIn(WAKE, conns[0].can.sent)
        self.assertIn(WAKE, conns[0].ms.sent)
        # then the DIM clock, on the MS bus only (old tool: SetDIMTime)
        ms_after_wake = conns[0].ms.sent[conns[0].ms.sent.index(WAKE) + 1:]
        self.assertTrue(any(f[0] & 0x0F and f[1] == 0x51 and f[2:6] == bytes([0xB0, 0x07, 0x01, 0xFF])
                            for f in ms_after_wake), ms_after_wake)
        self.assertNotIn(0x51, [f[1] for f in conns[0].can.sent])

    def test_status_shows_steps(self):
        notes = []
        with mock.patch.object(operations, "D2Connection", _FakeConn), \
             mock.patch.object(bl, "fall_asleep"), \
             mock.patch.object(bl, "start_pbl", side_effect=RuntimeError("no 0xC6")):
            with self.assertRaises(RuntimeError):
                operations.dump_memory(object(), 0x7A, 0x20000, 16, "/nonexistent/x.bin", on_status=notes.append)
        self.assertTrue(notes[0].startswith("Step 1/5"))
        self.assertTrue(any("Waking the network" in n for n in notes))


class _Ch:
    def __init__(self, log):
        self.log = log

    def set_config(self, params):
        self.log.append(("set_config", list(params)))

    def start_pass_filter(self, mask, pattern):
        self.log.append(("filter", list(mask)))

    def clear_rx_buffer(self):
        pass


class MsBus(unittest.TestCase):
    def test_ms_channel_matches_old_low_speed_setup(self):
        log = []

        class Lib:
            def connect(self, proto, flags, baud):
                log.append(("connect", proto, flags, baud))
                return _Ch(log)

        p1.open_ms_channel(Lib())
        self.assertEqual(log[0], ("connect", c.CAN_PS, c.CAN_29BIT_ID, 125000))
        self.assertEqual(log[1], ("set_config", [(c.J1962_PINS, 0x030B)]))
        self.assertEqual(log[2], ("set_config", [(c.DATA_RATE, 125000), (c.LOOPBACK, 0),
                                                 (c.BIT_SAMPLE_POINT, 68)]))
        self.assertEqual([e[1] for e in log if e[0] == "filter"], [[0, 0, 0, 1], [0, 0, 7, 0]])

    def test_ms_pass_all_for_set_clock(self):
        log = []

        class Lib:
            def connect(self, proto, flags, baud):
                return _Ch(log)

        p1.open_ms_channel(Lib(), pass_all=True)
        self.assertEqual([e[1] for e in log if e[0] == "filter"], [[0, 0, 0, 0]])

    def test_ms_skipped_when_hs_uses_its_pins(self):
        self.assertFalse(p1.ms_bus_possible(p1.PINS_3_11))
        self.assertTrue(p1.ms_bus_possible(None))


if __name__ == "__main__":
    unittest.main()
