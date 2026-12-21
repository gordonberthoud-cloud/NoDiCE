"""EDC17 (VAG TP2.0) logger: channel list, little-endian poll, routing.

No adapter and no car -- the KWP client is faked. EDC17 logging is NEVER
TESTED on a car; these tests only pin the offline behaviour.
"""

import unittest

import copy

from nodice import operations
from nodice.logging_params import LogParameter, clash
from nodice.platforms import edc17, registry
from nodice.protocols.kwp import KwpError


class ChannelList(unittest.TestCase):
    def test_bundled_channels_load(self):
        self.assertTrue(edc17.channels_available())
        ch = edc17.load_channels()
        self.assertGreater(len(ch), 5000)
        # every channel has a real RAM address, a known size, and a valid tier
        for p in ch:
            self.assertIsInstance(p.addr, int)
            self.assertIn(p.size, (1, 2, 4))
            self.assertIn(p.match, edc17.CHANNEL_TIERS)
            self.assertIn(p.data_type, ("int", "float"))

    def test_key_signals_present_with_scaling(self):
        by = {p.name: p for p in edc17.load_channels()}
        eng = by["Epm_nEng"]
        self.assertEqual(eng.addr, 0xD0000298)
        self.assertEqual(eng.match, "confirmed")
        self.assertAlmostEqual(eng.factor, 0.5)
        self.assertEqual(eng.unit, "rpm")
        # vehicle speed was recovered by interpolation, so it's "likely"
        self.assertEqual(by["VehV_v"].match, "likely")
        # rail pressure could not be pinned from the files -> not bundled
        self.assertNotIn("RailP_pFlt", by)

    def test_no_duplicate_rule(self):
        by = {p.name: p for p in edc17.load_channels()}
        eng = by["Epm_nEng"]
        # a copy at the same RAM clashes (what the picker checks); a different
        # channel does not
        self.assertIsNotNone(clash(copy.copy(eng), [by["VehV_v"], eng]))
        self.assertIsNone(clash(copy.copy(eng), [by["VehV_v"]]))


class _FakeClient:
    """Returns memory bytes in address order (little-endian), or refuses."""

    def __init__(self, refuse=()):
        self.refuse = set(refuse)
        self.reads = 0

    def start_session(self):
        pass

    def read_memory_by_address(self, address, size):
        if address in self.refuse:
            raise KwpError(0x23, 0x11)           # serviceNotSupported (negative response)
        self.reads += 1
        return [0x34, 0x12, 0x00, 0x00][:size]   # 0x1234 for size 2


class _FakeLink:
    def __init__(self, client):
        self.client = client
        self.can = self

    def clear_rx(self):
        pass

    def clear_tx(self):
        pass


class Poll(unittest.TestCase):
    def _session(self, params, client):
        s = operations.Edc17LoggerSession(device=None, parameters=params)
        s.parameters = [p for p in params if p.enabled]
        s._refused = set()
        s._say = lambda m: None
        return s, _FakeLink(client)

    def test_little_endian_assembly_and_scaling(self):
        p = LogParameter(name="RPM", addr=0xD0000298, size=2, unit="rpm", factor=0.5)
        s, link = self._session([p], _FakeClient())
        raw = s._poll(link)
        self.assertEqual(raw, [0x1234])              # low byte first
        self.assertEqual(p.format_value(raw[0]), 0x1234 * 0.5)

    def test_refused_address_is_skipped_then_cached(self):
        good = LogParameter(name="RPM", addr=0xD0000298, size=2)
        bad = LogParameter(name="X", addr=0xD0001504, size=2)
        client = _FakeClient(refuse={0xD0001504})
        s, link = self._session([good, bad], client)
        said = []
        s._say = said.append
        v1 = s._poll(link)
        self.assertEqual(v1[1], 0)                   # refused -> 0
        self.assertEqual(len(said), 1)               # reported once
        s._poll(link)
        self.assertEqual(len(said), 1)               # not reported again (cached in _refused)

    def test_all_refused_raises(self):
        bad = LogParameter(name="X", addr=0xD0001504, size=2)
        s, link = self._session([bad], _FakeClient(refuse={0xD0001504}))
        with self.assertRaises(RuntimeError):     # 0x23 fully refused -> clear end
            s._poll(link)

    def test_transient_error_not_cached(self):
        class Flaky:
            def __init__(self): self.n = 0
            def read_memory_by_address(self, a, size):
                self.n += 1
                if self.n == 1:
                    raise TimeoutError("bus hiccup")   # transient, not a KwpError
                return [0x01, 0x00][:size]
        p = LogParameter(name="RPM", addr=0xD0000298, size=2)
        s, link = self._session([p], Flaky())
        with self.assertRaises(TimeoutError):          # first poll: all failed transiently
            s._poll(link)
        self.assertEqual(s._refused, set())            # NOT permanently dropped
        self.assertEqual(s._poll(link), [1])           # recovers next poll


class Routing(unittest.TestCase):
    def test_logger_session_picks_edc17_for_tp20(self):
        s = operations.logger_session(None, [], None, platform="VAG")
        self.assertIsInstance(s, operations.Edc17LoggerSession)

    def test_logger_session_p1_unchanged(self):
        s = operations.logger_session(None, [], None, platform="P1")
        self.assertIs(type(s), operations.LoggerSession)

    def test_vag_has_logger_capability(self):
        self.assertTrue(registry.has_cap("VAG", "logger"))
        self.assertEqual(registry.protocol("VAG"), "tp20")


if __name__ == "__main__":
    unittest.main()
