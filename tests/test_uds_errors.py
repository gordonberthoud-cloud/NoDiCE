"""Honest P3/UDS error messaging: a refused command should tell the user the
real cause -- above all, when the ECU wants its security unlock (the PIN).

No adapter and no car: the UDS client is faked.
"""
import unittest

from nodice import operations
from nodice.logging_params import LogParameter
from nodice.protocols import uds as uds_proto
from nodice.protocols.uds import UdsError


class ErrorClassification(unittest.TestCase):
    def test_security_codes_flag_needs_unlock(self):
        for nrc in (0x33, 0x35, 0x36, 0x37):
            self.assertTrue(UdsError(0x23, nrc).needs_unlock, hex(nrc))

    def test_ordinary_codes_do_not_need_unlock(self):
        for nrc in (0x31, 0x22, 0x11, 0x7F):
            self.assertFalse(UdsError(0x23, nrc).needs_unlock, hex(nrc))

    def test_every_named_code_has_plain_advice(self):
        self.assertIn("PIN", UdsError(0x23, 0x33).advice)        # security access denied
        self.assertTrue(uds_proto.advice(0x31))                  # out of range
        self.assertEqual(uds_proto.advice(0x99), "")             # unknown -> no advice


class ReadRefusal(unittest.TestCase):
    def test_locked_ecu_read_names_the_pin(self):
        msg = operations._uds_read_refused(UdsError(0x23, 0x33), 0x20000)
        self.assertIn("security unlock", msg)
        self.assertIn("PIN", msg)
        self.assertIn("0x20000", msg)

    def test_out_of_range_read_does_not_claim_a_pin(self):
        msg = operations._uds_read_refused(UdsError(0x23, 0x31), 0x20000)
        self.assertNotIn("PIN", msg)
        self.assertIn("not readable", msg)


class _FakeClient:
    def __init__(self, nrc=None):
        self.nrc = nrc

    def read_memory_by_address(self, address, size, addr_bytes=4, size_bytes=2):
        if self.nrc is not None:
            raise UdsError(0x23, self.nrc)
        return bytes([0x12, 0x34][:size])


class _FakeLink:
    def __init__(self, client):
        self.client = client
        self.can = self

    def clear_rx(self):
        pass

    def clear_tx(self):
        pass


class LoggerMessaging(unittest.TestCase):
    def _session(self, params, client):
        s = operations.UdsLoggerSession(device=None, parameters=params, platform="P3")
        s.parameters = [p for p in params if p.enabled]
        s._refused = set()
        s._needs_unlock = False
        s._say = lambda m: None
        return s, _FakeLink(client)

    def test_security_refusal_is_explained_and_summary_names_pin(self):
        p = LogParameter(name="RPM", addr=0xD0000298, size=2)
        s, link = self._session([p], _FakeClient(nrc=0x33))
        said = []
        s._say = said.append
        with self.assertRaises(RuntimeError) as cm:
            s._poll(link)                       # every (one) channel refused
        self.assertIn("security unlock", str(cm.exception))
        self.assertIn("PIN", str(cm.exception))
        self.assertTrue(any("PIN" in m for m in said))
        self.assertTrue(s._needs_unlock)

    def test_plain_refusal_uses_the_generic_summary(self):
        p = LogParameter(name="X", addr=0xD0001504, size=2)
        s, link = self._session([p], _FakeClient(nrc=0x31))  # out of range, not security
        with self.assertRaises(RuntimeError) as cm:
            s._poll(link)
        self.assertNotIn("security unlock", str(cm.exception))
        self.assertIn("0x23", str(cm.exception))
        self.assertFalse(s._needs_unlock)

    def test_good_read_assembles_big_endian(self):
        p = LogParameter(name="RPM", addr=0xD0000298, size=2)
        s, link = self._session([p], _FakeClient())
        self.assertEqual(s._poll(link), [0x1234])   # UDS logger is big-endian


if __name__ == "__main__":
    unittest.main()
