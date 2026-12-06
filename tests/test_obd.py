"""OBD-II (J1979 over ISO-TP) parsing and the tiny ISO-TP layer -- no adapter."""

import unittest

from nodice import obd


class _FakeCh:
    def __init__(self, replies, resp_id=obd.RESP_ID):
        self.sent, self.replies, self.resp_id = [], list(replies), resp_id

    def clear_rx_buffer(self):
        pass

    def write(self, can_id, data, extended=True, timeout=200):
        self.sent.append((can_id, bytes(data), extended))

    def read(self, max_msgs=1, timeout=50):
        return [(self.resp_id, self.replies.pop(0))] if self.replies else []


def _conn(replies, extended=False):
    c = obd.ObdConnection.__new__(obd.ObdConnection)
    c.extended = extended
    c.answered = False
    if extended:
        c.tx_id, c.func_id, c.reply_id = obd.EXT_REQ, obd.EXT_FUNC, obd.EXT_RESP
        c._ch = _FakeCh(replies, resp_id=obd.EXT_RESP)
    else:
        c.tx_id, c.func_id, c.reply_id = obd.REQ_ID, obd.FUNC_ID, obd.RESP_ID
        c._ch = _FakeCh(replies)
    return c


class Codes(unittest.TestCase):
    def test_decode(self):
        self.assertEqual(obd.decode_dtc(0x04, 0x20), "P0420")
        self.assertEqual(obd.decode_dtc(0x43, 0x00), "C0300")
        self.assertEqual(obd.decode_dtc(0xC1, 0x23), "U0123")

    def test_parse_mode03_with_count(self):
        self.assertEqual(obd.parse_dtcs(bytes([0x43, 0x02, 0x03, 0x00, 0x04, 0x20])), ["P0300", "P0420"])
        self.assertEqual(obd.parse_dtcs(bytes([0x43, 0x00])), [])

    def test_text(self):
        title, desc, _ = obd.describe("P0420")
        self.assertIn("Catalyst", title)
        self.assertEqual(obd.describe("P1234")[0], "Manufacturer-specific code")


class Readiness(unittest.TestCase):
    def test_spark(self):
        # MIL on, 2 codes; misfire+fuel+comp supported, all complete; catalyst+O2 supported, O2 not ready
        r = obd.parse_readiness(bytes([0x41, 0x01, 0x82, 0x07, 0x21, 0x20]))
        self.assertTrue(r["mil"]); self.assertEqual(r["count"], 2)
        mons = {n: (s, ok) for n, s, ok in r["monitors"]}
        self.assertEqual(mons["Catalyst"], (True, True))
        self.assertEqual(mons["Oxygen sensor"], (True, False))
        self.assertEqual(mons["EGR system"], (False, False))


class IsoTp(unittest.TestCase):
    def test_single_frame(self):
        c = _conn([bytes([0x06, 0x41, 0x01, 0x00, 0x07, 0x65, 0x00, 0x00])])
        self.assertEqual(c.request([0x01, 0x01]), bytes([0x41, 0x01, 0x00, 0x07, 0x65, 0x00]))
        self.assertEqual(c._ch.sent[0], (obd.REQ_ID, bytes([2, 1, 1, 0, 0, 0, 0, 0]), False))

    def test_multi_frame_sends_flow_control(self):
        c = _conn([bytes([0x10, 0x0A, 0x43, 0x04, 0x03, 0x00, 0x04, 0x20]),
                   bytes([0x21, 0x01, 0x71, 0x01, 0x72, 0x00, 0x00, 0x00])])
        data = c.request([0x03])
        self.assertEqual(obd.parse_dtcs(data), ["P0300", "P0420", "P0171", "P0172"])
        self.assertEqual(c._ch.sent[1][1][:1], b"\x30")

    def test_refusal(self):
        c = _conn([bytes([0x03, 0x7F, 0x0A, 0x11, 0, 0, 0, 0])])
        with self.assertRaises(obd.ObdError):
            c.request([0x0A])


class Extended29Bit(unittest.TestCase):
    def test_fc_target_math(self):
        c = _conn([], extended=True)
        # A reply from the engine ECU (0x18DAF110) -> flow control to 0x18DA10F1.
        self.assertEqual(c._fc_target(0x18DAF110), 0x18DA10F1)
        # A reply from another module (source 0x28) -> 0x18DA28F1.
        self.assertEqual(c._fc_target(0x18DAF128), 0x18DA28F1)

    def test_accepts_only_tester_addressed(self):
        c = _conn([], extended=True)
        self.assertTrue(c._accepts(0x18DAF110))   # ...F1<source>, to the tester
        self.assertTrue(c._accepts(0x18DAF128))
        self.assertFalse(c._accepts(0x18DA10F1))  # a request, not a reply
        self.assertFalse(c._accepts(0x7E8))

    def test_single_frame_29bit(self):
        c = _conn([bytes([0x06, 0x41, 0x01, 0x00, 0x07, 0x65, 0x00, 0x00])], extended=True)
        self.assertEqual(c.request([0x01, 0x01]), bytes([0x41, 0x01, 0x00, 0x07, 0x65, 0x00]))
        self.assertEqual(c._ch.sent[0], (obd.EXT_REQ, bytes([2, 1, 1, 0, 0, 0, 0, 0]), True))

    def test_multi_frame_flow_control_target_29bit(self):
        c = _conn([bytes([0x10, 0x0A, 0x43, 0x04, 0x03, 0x00, 0x04, 0x20]),
                   bytes([0x21, 0x01, 0x71, 0x01, 0x72, 0x00, 0x00, 0x00])], extended=True)
        self.assertEqual(obd.parse_dtcs(c.request([0x03])), ["P0300", "P0420", "P0171", "P0172"])
        # The flow-control frame must go to the engine ECU's request id, 29-bit.
        self.assertEqual(c._ch.sent[1][0], 0x18DA10F1)
        self.assertEqual(c._ch.sent[1][2], True)


if __name__ == "__main__":
    unittest.main()


def test_volvo_ae11_reply_trimmed_and_parsed():
    """D2 AE 11 reply: the low nibble of each frame's first byte (minus 8) is
    the number of valid bytes; the rest is padding."""
    from nodice.protocols.d2 import request
    from nodice.can.frame import CanFrame
    from nodice.operations import parse_volvo_dtcs

    class Ch:
        def __init__(self, frames):
            self.f = [CanFrame(0xFFFFE, bytes(b), extended=True) for b in frames]

        def send(self, *_a):
            pass

        def receive_one(self, timeout_ms=0):
            return self.f.pop(0) if self.f else None

    # Gordon's car (v0.4.3 showed the untrimmed 74 0C 22 00 29 00 00 00 00 00 00)
    raw = request.process(Ch([[0x8F, 0x7A, 0xEE, 0x11, 0x74, 0x0C, 0x22, 0x00],
                              [0x4A, 0x29, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00]]),
                          0x7A, [0xAE, 0x11], trim=True)
    assert raw == bytes([0x74, 0x0C, 0x22, 0x00, 0x29, 0x00])
    assert parse_volvo_dtcs(raw) == ["ECM-740C", "ECM-2200", "ECM-2900"]
    # No codes: only ECU + EE 11 are valid, the rest is junk padding.
    raw = request.process(Ch([[0xCB, 0x7A, 0xEE, 0x11, 0x48, 0x07, 0xA7, 0xAF]]), 0x7A, [0xAE, 0x11], trim=True)
    assert raw == b"" and parse_volvo_dtcs(raw) == []


class AddressingWidthMemory(unittest.TestCase):
    """read_all / clear_codes remember which width answered, so a 29-bit car
    isn't held up by a dead 11-bit attempt on every single read and clear."""

    def setUp(self):
        self._saved = obd._LAST_EXT
        obd._LAST_EXT = None

    def tearDown(self):
        obd._LAST_EXT = self._saved

    def test_order_defaults_to_11bit_first(self):
        obd._LAST_EXT = None
        self.assertEqual(obd._probe_order(), (False, True))

    def test_order_follows_last_success(self):
        obd._remember(True)
        self.assertEqual(obd._probe_order(), (True, False))
        obd._remember(False)
        self.assertEqual(obd._probe_order(), (False, True))

    def test_read_all_skips_dead_width_after_a_success(self):
        tried = []

        def fake_read(device, pins, say, extended):
            tried.append(extended)
            if extended:                       # only 29-bit answers (Gordon's car)
                return {"can_bits": 29}
            return {"obd_error": obd.NO_OBD}

        orig = obd._read_all_on
        obd._read_all_on = fake_read
        try:
            obd.read_all(object())             # first read: 11-bit then 29-bit
            self.assertEqual(tried, [False, True])
            tried.clear()
            obd.read_all(object())             # now 29-bit is tried first, alone
            self.assertEqual(tried, [True])
        finally:
            obd._read_all_on = orig
