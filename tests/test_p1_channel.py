"""P1 channel setup sends exactly the old tool's settings -- no real adapter."""

import unittest

from nodice.j2534 import constants as c
from nodice.platforms import p1


class _FakeChannel:
    def __init__(self, log, protocol):
        self.log, self.protocol = log, protocol

    def set_config(self, params):
        self.log.append(("set_config", list(params)))

    def start_pass_filter(self, mask, pattern):
        self.log.append(("filter", list(mask), list(pattern)))

    def clear_rx_buffer(self):
        self.log.append(("clear_rx",))

    # J2534CanChannel only stores the channel; nothing else is touched here.


class _FakeLib:
    def __init__(self):
        self.log = []

    def connect(self, protocol, flags, baud):
        self.log.append(("connect", protocol, flags, baud))
        return _FakeChannel(self.log, protocol)


def _config_ids(log):
    return [pid for entry in log if entry[0] == "set_config" for pid, _ in entry[1]]


class P1Channel(unittest.TestCase):
    def test_default_pins_match_old_tool(self):
        lib = _FakeLib()
        p1.open_d2_channel(lib)
        self.assertEqual(lib.log[0], ("connect", c.CAN, c.CAN_29BIT_ID, 500000))
        self.assertEqual(lib.log[1], ("set_config", [(0x01, 500000), (0x03, 0), (0x17, 80)]))
        self.assertEqual(lib.log[2], ("filter", [0, 0, 0, 1], [0, 0, 0, 1]))

    def test_never_sends_kline_params_on_can(self):
        for pins in (None, p1.PINS_6_14, p1.PINS_3_11):
            lib = _FakeLib()
            p1.open_d2_channel(lib, pins=pins)
            ids = _config_ids(lib.log)
            self.assertNotIn(c.TIDLE, ids)
            self.assertNotIn(c.TINIL, ids)

    def test_chosen_pins_use_pin_switched_can(self):
        lib = _FakeLib()
        p1.open_d2_channel(lib, pins=p1.PINS_3_11)
        self.assertEqual(lib.log[0], ("connect", c.CAN_PS, c.CAN_29BIT_ID, 500000))
        self.assertEqual(lib.log[1], ("set_config", [(0x8001, 0x030B)]))

    def test_spec_values(self):
        self.assertEqual(c.BIT_SAMPLE_POINT, 0x17)
        self.assertEqual(c.SYNC_JUMP_WIDTH, 0x18)
        self.assertEqual(c.J1962_PINS, 0x8001)
        self.assertEqual(c.CAN_PS, 0x8004)


if __name__ == "__main__":
    unittest.main()
