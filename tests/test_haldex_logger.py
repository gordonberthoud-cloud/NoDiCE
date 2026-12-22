"""Passive P1 Haldex (DEM / AWD) logger: channel catalogue, frame decode,
no-clash rule, routing and the listen-only poll.

No adapter and no car -- CAN frames are synthesised. Haldex logging is NEVER
TESTED on a car; these tests only pin the offline behaviour and the byte
layouts taken from OpenHaldex (MIT).
"""

import copy
import os
import tempfile
import unittest

from nodice import operations
from nodice.can.frame import CanFrame
from nodice.logging_params import clash, load_parameters, save_parameters
from nodice.platforms import haldex_p1, registry


class Catalogue(unittest.TestCase):
    def test_channels_build(self):
        params = haldex_p1.log_parameters()
        self.assertGreater(len(params), 8)
        ids = {s.name: s.can_id for s in haldex_p1.SIGNALS}
        for p in params:
            self.assertEqual(p.kind, "can")
            self.assertIn(p.match, ("confirmed", "estimate"))
            # addr holds the channel's CAN id, not a RAM address
            self.assertEqual(p.addr, ids[p.name])

    def test_confirmed_on_estimates_off(self):
        by = {p.name: p for p in haldex_p1.log_parameters()}
        self.assertTrue(by["Haldex clutch pressure"].enabled)
        self.assertTrue(by["Engine RPM"].enabled)
        # Unverified scalings are added switched off so they don't look authoritative
        self.assertFalse(by["Wheel speed RL (raw)"].enabled)
        self.assertFalse(by["Steering angle (est)"].enabled)

    def test_p1_only_capability(self):
        self.assertTrue(registry.has_cap("P1", "haldex"))
        self.assertFalse(registry.has_cap("P2", "haldex"))
        self.assertFalse(registry.has_cap("P3", "haldex"))


class Decode(unittest.TestCase):
    def test_clutch_pressure_10bit(self):
        # b6 bits 0-1 + b7 = 10-bit pressure; 0x03,0xFF = 0x3FF = 1023
        data = bytes([0, 0, 0, 0, 0, 0, 0x03, 0xFF])
        self.assertEqual(haldex_p1.extract_raw("Haldex clutch pressure", data), 0x3FF)
        data = bytes([0, 0, 0, 0, 0, 0, 0x02, 0x1C])  # 0x21C = 540, the sensor ceiling
        self.assertEqual(haldex_p1.extract_raw("Haldex clutch pressure", data), 540)

    def test_status_fields(self):
        # b5 = 0b00_11_10 -> authority 2, monitors 3, fault 0 ... build explicitly:
        # bits0-1 authority=2 (10), bits2-3 monitors=3 (11), bits4-5 fault=1 (01)
        b5 = (1 << 4) | (3 << 2) | 2
        data = bytes([0, 0, 0, 0, 0, b5, 0, 0])
        self.assertEqual(haldex_p1.extract_raw("Haldex authority", data), 2)
        self.assertEqual(haldex_p1.extract_raw("Haldex monitors OK", data), 3)
        self.assertEqual(haldex_p1.extract_raw("Haldex fault stored", data), 1)

    def test_engine_rpm_exact(self):
        # byte2 bits0-4 + byte3, 1 rpm/count: 0x07,0xD0 -> 0x7D0 = 2000
        data = bytes([0, 0, 0x07, 0xD0, 0, 0, 0, 0])
        self.assertEqual(haldex_p1.extract_raw("Engine RPM", data), 2000)
        # high bits above bit4 of byte2 are ignored
        data = bytes([0, 0, 0xE7, 0xD0, 0, 0, 0, 0])
        self.assertEqual(haldex_p1.extract_raw("Engine RPM", data), 2000)

    def test_pedal_and_brake(self):
        # pedal b6 bits1-0 + b7, 0.1 %: raw 0x100 = 256 -> 25.6 %
        data = bytes([0, 0, 0, 0, 0x10, 0, 0x01, 0x00])
        self.assertEqual(haldex_p1.extract_raw("Accelerator pedal", data), 0x100)
        self.assertEqual(haldex_p1.extract_raw("Brake switch", data), 1)  # b4 bit4 set

    def test_short_frame_is_none(self):
        self.assertIsNone(haldex_p1.extract_raw("Haldex clutch pressure", bytes([0, 0])))

    def test_scaling_applied_by_param(self):
        by = {p.name: p for p in haldex_p1.log_parameters()}
        # pedal raw 256 -> 25.6 %
        self.assertAlmostEqual(by["Accelerator pedal"].format_value(256), 25.6)
        # steering raw 2048 (straight) -> 0 deg with factor 0.25, offset -512
        self.assertAlmostEqual(by["Steering angle (est)"].format_value(2048), 0.0)
        # RPM is 1:1
        self.assertAlmostEqual(by["Engine RPM"].format_value(2000), 2000.0)


class NoClash(unittest.TestCase):
    def test_channels_sharing_a_frame_dont_clash(self):
        by = {p.name: p for p in haldex_p1.log_parameters()}
        # four channels share the Haldex broadcast id; they must not be
        # treated as "the same RAM logged twice"
        press = by["Haldex clutch pressure"]
        auth = by["Haldex authority"]
        self.assertEqual(press.addr, auth.addr)
        self.assertIsNone(clash(copy.copy(press), [auth]))
        self.assertIsNone(clash(copy.copy(auth), list(by.values())))


class _FakeChannel:
    """Hands out one batch of frames, then nothing (like a quiet bus)."""

    def __init__(self, frames):
        self._frames = list(frames)

    def receive(self, max_frames=16, timeout_ms=100):
        out, self._frames = self._frames, []
        return out

    def clear_rx(self):
        pass

    def clear_tx(self):
        pass


class Routing(unittest.TestCase):
    def test_logger_session_routes_to_haldex(self):
        params = haldex_p1.log_parameters()
        session = operations.logger_session(None, params, None, platform="P1")
        self.assertIsInstance(session, operations.HaldexLoggerSession)

    def test_memory_params_do_not_route_to_haldex(self):
        from nodice.logging_params import LogParameter
        mem = [LogParameter(name="x", addr=0x19AA00, size=1, enabled=True)]
        session = operations.logger_session(None, mem, None, platform="P1")
        self.assertNotIsInstance(session, operations.HaldexLoggerSession)


class Poll(unittest.TestCase):
    def test_poll_decodes_and_holds_last_value(self):
        params = [p for p in haldex_p1.log_parameters() if p.enabled]
        session = operations.HaldexLoggerSession(None, params)
        names = [p.name for p in session.parameters]

        rpm_i = names.index("Engine RPM")
        press_i = names.index("Haldex clutch pressure")

        # First poll: both frames present
        chan = _FakeChannel([
            CanFrame(0x0090411E, bytes([0, 0, 0x07, 0xD0, 0, 0, 0, 0])),
            CanFrame(0x1960000A, bytes([0, 0, 0, 0, 0, 0, 0x02, 0x1C])),
        ])
        raw = session._poll(chan)
        self.assertEqual(raw[rpm_i], 2000)
        self.assertEqual(raw[press_i], 540)

        # Second poll: no frames arrive -> last values are held, not zeroed
        raw2 = session._poll(_FakeChannel([]))
        self.assertEqual(raw2[rpm_i], 2000)
        self.assertEqual(raw2[press_i], 540)


class Persistence(unittest.TestCase):
    def test_kind_round_trips_through_ecu(self):
        params = haldex_p1.log_parameters()
        fd, path = tempfile.mkstemp(suffix=".ecu")
        os.close(fd)
        try:
            save_parameters(path, params)
            back = {p.name: p for p in load_parameters(path)}
            self.assertEqual(back["Haldex clutch pressure"].kind, "can")
            self.assertEqual(back["Haldex clutch pressure"].addr, 0x1960000A)
        finally:
            os.remove(path)


if __name__ == "__main__":
    unittest.main()
