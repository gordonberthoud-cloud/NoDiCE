"""Find body bus: tries each way of opening the MS bus and reports which hears traffic."""

import unittest
from unittest import mock

from nodice import bus_finder
from nodice.j2534 import constants as c


class _Ch:
    def __init__(self, proto, flags, alive):
        self.proto, self.flags, self.alive, self.pins = proto, flags, alive, None
        self.reads = 0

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
            return [(0x12404002, bytes(8))]
        return []

    def disconnect(self):
        pass


class _Lib:
    def __init__(self, alive):
        self.alive = alive

    def connect(self, proto, flags, baud):
        if proto == c.CAN and flags & c.PHYSICAL_CHANNEL:
            raise RuntimeError("ERR_INVALID_FLAGS")
        return _Ch(proto, flags, self.alive)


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
        self.assertEqual(len(res), 6)
        self.assertTrue(res[0]["frames"])
        self.assertIn("couldn't open", lines[-2])               # PHYSICAL_CHANNEL refused
        self.assertIn("no way of opening the body bus heard anything", lines[-1])

    def test_names_the_way_that_works(self):
        res, lines = _run(lambda ch: ch.proto == c.CAN or ch.flags == bus_finder.CAN_ID_BOTH)
        self.assertIn("11-bit and 29-bit", lines[-1])

    def test_hs_silent_means_check_key(self):
        _res, lines = _run(lambda ch: False)
        self.assertIn("key in position II", lines[-1])


if __name__ == "__main__":
    unittest.main()
