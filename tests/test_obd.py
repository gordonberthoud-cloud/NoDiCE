"""OBD-II (J1979 over ISO-TP) parsing and the tiny ISO-TP layer -- no adapter."""

import unittest

from nodice import obd


class _FakeCh:
    def __init__(self, replies):
        self.sent, self.replies = [], list(replies)

    def clear_rx_buffer(self):
        pass

    def write(self, can_id, data, extended=True, timeout=200):
        self.sent.append((can_id, bytes(data), extended))

    def read(self, max_msgs=1, timeout=50):
        return [(obd.RESP_ID, self.replies.pop(0))] if self.replies else []


def _conn(replies):
    c = obd.ObdConnection.__new__(obd.ObdConnection)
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


if __name__ == "__main__":
    unittest.main()
