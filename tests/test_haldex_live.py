"""Haldex (DEM, 0x1A) read-only D2 reads: live data (A6 local ids) and software
identification (B9 F0).

No adapter and no car -- a fake CAN channel frames D2 replies the way the real
module would. These reads are NEVER TESTED on a car; the tests pin the offline
framing, parsing and error handling.
"""

import unittest

from nodice import operations
from nodice.platforms import haldex_live
from nodice.protocols.d2.framing import encode_request


class Parsers(unittest.TestCase):
    def test_oil_temp_signed(self):
        self.assertEqual(haldex_live._oil_temp(bytes([13])), [("Oil temperature", 13.0, "\u00b0C")])
        self.assertEqual(haldex_live._oil_temp(bytes([0xF6])), [("Oil temperature", -10.0, "\u00b0C")])
        self.assertEqual(haldex_live._oil_temp(b""), [])

    def test_wheel_speeds_order_and_scale(self):
        # four 16-bit values; raw 64 -> ~1.0 km/h (x0.0156); order FR/FL/RR/RL
        payload = bytes([0x00, 64, 0x00, 128, 0x00, 0, 0x00, 192])
        out = haldex_live._wheel_speeds(payload)
        self.assertEqual([lbl for lbl, _v, _u in out], ["Wheel FR", "Wheel FL", "Wheel RR", "Wheel RL"])
        self.assertAlmostEqual(out[0][1], 64 * 0.0156)
        self.assertAlmostEqual(out[3][1], 192 * 0.0156)
        self.assertTrue(all(u == "km/h" for _l, _v, u in out))

    def test_wheel_speeds_short_frame(self):
        self.assertEqual(len(haldex_live._wheel_speeds(bytes([0, 64, 0, 128]))), 2)

    def test_requests(self):
        rid, params = haldex_live.live_request(0x0002)
        self.assertEqual(rid, [0xA6, 0x00, 0x02])
        self.assertEqual(params, [0x01])
        self.assertEqual(haldex_live.software_request(), ([0xB9, 0xF0], []))


def _reply_frames(module, service, echoed, payload):
    """A D2 positive-response frame list (multi-frame when needed), built with
    the same framing the reassembler expects: logical = module, service+0x40,
    echoed bytes, then the payload."""
    return encode_request(module, [(service + 0x40) & 0xFF, *echoed], payload)


class _FakeChannel:
    """Answers each D2 request with a canned reply built from `table`:
    {local_id_or_'sw': payload_bytes}. An id missing from the table gets no
    reply (the request times out), which read_haldex_live treats as an error."""

    def __init__(self, table):
        self.table = table
        self._queue = []

    def send(self, frame, timeout_ms=200):
        data = frame.data
        if data[0] & 0x80 == 0:
            return
        module, service = data[1], data[2]
        if service == 0xA6:
            local_id = (data[3] << 8) | data[4]
            payload = self.table.get(local_id)
            if payload is not None:
                self._queue.extend(_reply_frames(module, 0xA6, [data[3], data[4]], payload))
        elif service == 0xB9:
            payload = self.table.get("sw")
            if payload is not None:
                self._queue.extend(_reply_frames(module, 0xB9, [data[3]], payload))

    def send_many(self, frames, timeout_ms=200):
        for f in frames:
            self.send(f, timeout_ms)

    def receive_one(self, timeout_ms=1000):
        return self._queue.pop(0) if self._queue else None

    def clear_rx(self):
        pass

    def clear_tx(self):
        pass


class _FakeD2Connection:
    def __init__(self, channel):
        self.can = channel

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class LiveRead(unittest.TestCase):
    def _patch(self, channel):
        self._orig = operations.D2Connection
        operations.D2Connection = lambda *a, **k: _FakeD2Connection(channel)
        self.addCleanup(lambda: setattr(operations, "D2Connection", self._orig))

    def test_reads_oil_temp_and_shows_wheels_raw(self):
        # Oil temp is confirmed -> a value. Wheel speeds are unconfirmed on P1 ->
        # the raw bytes are returned, NOT decoded into FR/FL/RR/RL.
        wheels = bytes([0x00, 64, 0x00, 64, 0x00, 64, 0x00, 64])
        chan = _FakeChannel({0x0002: bytes([13]), 0x0006: wheels})
        self._patch(chan)
        out = operations.read_haldex_live(None, None)
        labels = {lbl: val for lbl, val, _u in out["readings"]}
        self.assertEqual(labels["Oil temperature"], 13.0)
        self.assertNotIn("Wheel FR", labels)          # not guessed anymore
        self.assertIn((0x06, wheels), out["unconfirmed"])
        self.assertEqual(out["errors"], [])

    def test_missing_id_becomes_an_error_not_a_crash(self):
        chan = _FakeChannel({0x0002: bytes([20])})   # no 0x0006 -> that read times out
        self._patch(chan)
        out = operations.read_haldex_live(None, None)
        self.assertEqual([v for lbl, v, _u in out["readings"] if lbl == "Oil temperature"], [20.0])
        self.assertTrue(any("wheel_speeds" in e for e in out["errors"]))


class Sweep(unittest.TestCase):
    def _patch(self, channel):
        self._orig = operations.D2Connection
        operations.D2Connection = lambda *a, **k: _FakeD2Connection(channel)
        self.addCleanup(lambda: setattr(operations, "D2Connection", self._orig))

    def test_sweep_reports_answered_and_empty(self):
        # Two ids answer, the rest of the small range time out.
        chan = _FakeChannel({
            0x0002: bytes([13]),
            0x0006: bytes([0, 64, 0, 64, 0, 64, 0, 64]),
        })
        self._patch(chan)
        out = operations.sweep_haldex_ids(None, None, ids=[0x00, 0x02, 0x06, 0x07])
        answered = {lid: raw for lid, raw, _known in out["found"]}
        self.assertEqual(set(answered), {0x02, 0x06})
        self.assertEqual(answered[0x02], bytes([13]))
        self.assertIn(0x00, out["empty"])
        self.assertIn(0x07, out["empty"])
        self.assertEqual(out["tried"], 4)

    def test_sweep_annotates_known_ids_only(self):
        chan = _FakeChannel({0x0002: bytes([13]), 0x0003: bytes([1, 2])})
        self._patch(chan)
        out = operations.sweep_haldex_ids(None, None, ids=[0x02, 0x03])
        known = {lid: lbl for lid, _raw, lbl in out["found"]}
        self.assertIsNotNone(known[0x0002])          # 0x02 has a proven meaning
        self.assertIsNone(known[0x0003])             # 0x03 is live but unconfirmed

    def test_sweep_default_range_is_read_only_and_bounded(self):
        # No table -> nothing answers; the default range is probed and all empty.
        chan = _FakeChannel({})
        self._patch(chan)
        out = operations.sweep_haldex_ids(None, None)
        self.assertEqual(out["found"], [])
        self.assertEqual(out["tried"], len(haldex_live.SWEEP_IDS))
        self.assertEqual(len(out["empty"]), len(haldex_live.SWEEP_IDS))


class Software(unittest.TestCase):
    def test_read_module_software_decodes_part_numbers(self):
        chan = _FakeChannel({"sw": bytes([0x30, 0x64, 0x17, 0x55])})
        orig = operations.D2Connection
        operations.D2Connection = lambda *a, **k: _FakeD2Connection(chan)
        try:
            out = operations.read_module_software(None, None, (0x1A, "AWD / Haldex (DEM)", "hs"))
        finally:
            operations.D2Connection = orig
        self.assertEqual(out["label"], "AWD / Haldex (DEM)")
        self.assertIn("30641755", out["parts"])


if __name__ == "__main__":
    unittest.main()
