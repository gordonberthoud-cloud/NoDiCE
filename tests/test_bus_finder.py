"""Find body bus: tries each way of opening the MS bus and reports which hears traffic."""

import unittest
from unittest import mock

from nodice import bus_finder
from nodice.j2534 import constants as c


class _Ch:
    def __init__(self, proto, flags, alive, baud=0, ms_id=0x12404002):
        self.proto, self.flags, self.alive, self.pins = proto, flags, alive, None
        self.protocol_id, self.baud, self.ms_id = proto, baud, ms_id
        self.reads = 0

    def get_config(self, param):
        return self.pins

    def set_config(self, params):
        for k, v in params:
            if k == c.J1962_PINS:
                self.pins = v

    def start_pass_filter(self, mask, pattern):
        pass

    def clear_rx_buffer(self):
        pass

    def write(self, *a, **kw):
        pass

    def read(self, max_msgs=16, timeout=100):
        self.reads += 1
        if self.alive(self) and self.reads < 3:
            cid = 0x00800006 if self.proto == c.CAN and not self.flags & c.PHYSICAL_CHANNEL else self.ms_id
            if self.proto == c.CAN_PS and self.baud == 500000:
                cid = 0x00800006           # the 'pins ignored' case hears engine ids
            return [(cid, bytes(8))] * 20
        return []

    def disconnect(self):
        pass


class _Lib:
    def __init__(self, alive):
        self.alive = alive

    def connect(self, proto, flags, baud):
        if proto == c.CAN and flags & c.PHYSICAL_CHANNEL:
            raise RuntimeError("ERR_INVALID_FLAGS")
        return _Ch(proto, flags, self.alive, baud)


def _run(alive):
    lines = []
    lib = _Lib(alive)
    with mock.patch.object(bus_finder.j2534.shared, "acquire", return_value=lib), \
         mock.patch.object(bus_finder.j2534.shared, "release"):
        dev = mock.Mock(function_library="x.dll")
        res = bus_finder.find_body_bus(dev, None, lines.append, listen_s=0.01)
    return res, lines


class BusFinder(unittest.TestCase):
    def test_reports_ms_silent_when_only_hs_hears(self):
        res, lines = _run(lambda ch: ch.proto == c.CAN)        # only plain CAN (HS) hears
        self.assertEqual(len(res), 13)
        self.assertTrue(res[0]["frames"])
        self.assertTrue(any("PHYSICAL_CHANNEL" in ln and "couldn't open" in ln for ln in lines))
        self.assertIn("no way of opening the body bus heard real traffic", lines[-1])

    def test_names_the_way_that_works(self):
        res, lines = _run(lambda ch: ch.proto == c.CAN or ch.flags == bus_finder.CAN_ID_BOTH)
        self.assertIn("11-bit and 29-bit", lines[-1])

    def test_pins_ignored_is_called_out(self):
        _res, lines = _run(lambda ch: ch.proto == c.CAN or (ch.proto == c.CAN_PS and ch.baud == 500000))
        self.assertIn("ignoring the pin switch", lines[-1])
        self.assertTrue(any("ENGINE-bus ids" in ln and "adapter says pins = 0x030b" in ln for ln in lines), lines)

    def test_a_stray_frame_is_not_a_working_bus(self):
        def alive(ch):
            return ch.proto == c.CAN or ch.flags == bus_finder.CAN_ID_BOTH
        lib = _Lib(alive)
        orig = _Ch.read
        def few(self, max_msgs=16, timeout=100):
            out = orig(self, max_msgs, timeout)
            return out[:1] if self.flags == bus_finder.CAN_ID_BOTH else out
        with mock.patch.object(_Ch, "read", few):
            _res, lines = _run(alive)
        self.assertIn("no way of opening the body bus heard real traffic", lines[-1])

    def test_hs_silent_means_check_key(self):
        _res, lines = _run(lambda ch: False)
        self.assertIn("key in position II", lines[-1])


if __name__ == "__main__":
    unittest.main()


class SleepTest(unittest.TestCase):
    def _run(self, which):
        sent = {"HS": [], "MS": []}

        class Bus:
            def __init__(self, name):
                self.name = name

            def send(self, frame, timeout_ms=200):
                sent[self.name].append(bytes(frame.data[:2]))

        class Conn:
            def __init__(self, *a, **kw):
                self.can, self.ms, self.ms_error = Bus("HS"), Bus("MS"), None

            @property
            def buses(self):
                return [self.can, self.ms]

            def __enter__(self):
                return self

            def __exit__(self, *e):
                return False

        from nodice import operations
        with mock.patch.object(operations, "D2Connection", Conn):
            bus_finder.sleep_test(object(), None, which, seconds=0.02)
        return sent

    def test_body_only_sleeps_only_ms_then_wakes_both(self):
        sent = self._run("ms")
        self.assertIn(bytes([0xFF, 0x86]), sent["MS"])
        self.assertNotIn(bytes([0xFF, 0x86]), sent["HS"])
        self.assertEqual(sent["HS"], [bytes([0xFF, 0xC8])])
        self.assertEqual(sent["MS"][-1], bytes([0xFF, 0xC8]))

    def test_engine_only(self):
        sent = self._run("hs")
        self.assertNotIn(bytes([0xFF, 0x86]), sent["MS"])
        self.assertIn(bytes([0xFF, 0x86]), sent["HS"])
