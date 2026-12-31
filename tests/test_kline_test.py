"""The K-line adapter capability probe (nodice/kline_test.py)."""
import unittest
from unittest import mock

from nodice import kline_test
from nodice.j2534 import constants as c


class _Ch:
    def __init__(self):
        self.disconnected = False

    def disconnect(self):
        self.disconnected = True


class _Lib:
    """A fake J2534 library that opens only the protocols in `supports`."""

    def __init__(self, supports):
        self.supports = set(supports)
        self.opened = []
        self.channels = []

    def connect(self, proto, flags, baud):
        self.opened.append((proto, flags, baud))
        if proto not in self.supports:
            raise RuntimeError("ERR_INVALID_PROTOCOL_ID")
        ch = _Ch()
        self.channels.append(ch)
        return ch


class Probe(unittest.TestCase):
    def test_capable_adapter_opens_kline_at_10400(self):
        lib = _Lib({c.ISO14230, c.ISO9141})
        result = kline_test.probe(lib)
        self.assertTrue(result["ISO14230 (KWP2000)"] is True)
        self.assertTrue(result["ISO9141"] is True)
        self.assertTrue(kline_test.capable(result))
        # every probe channel was closed again; every open used 10400
        self.assertTrue(all(ch.disconnected for ch in lib.channels))
        self.assertTrue(all(baud == 10400 for _, _, baud in lib.opened))

    def test_can_only_adapter_reports_not_capable_with_reason(self):
        lib = _Lib(set())            # CAN-only: no K-line protocol opens
        result = kline_test.probe(lib)
        self.assertFalse(kline_test.capable(result))
        self.assertIn("ERR_INVALID_PROTOCOL_ID", result["ISO9141"])
        text = kline_test.describe(result)
        self.assertIn("could not open", text)
        self.assertIn("K-line", text)

    def test_describe_names_what_opened(self):
        lib = _Lib({c.ISO14230})     # KWP only
        text = kline_test.describe(kline_test.probe(lib))
        self.assertIn("ISO14230", text)
        self.assertIn("P2/P80", text)

    def test_test_acquires_and_releases_the_library(self):
        lib = _Lib({c.ISO9141})
        with mock.patch.object(kline_test.j2534.shared, "acquire", return_value=lib) as acq, \
             mock.patch.object(kline_test.j2534.shared, "release") as rel:
            dev = mock.Mock(function_library="x.dll")
            result, summary = kline_test.test(dev)
        acq.assert_called_once_with("x.dll")
        rel.assert_called_once_with(lib)
        self.assertTrue(kline_test.capable(result))
        self.assertIn("K-line", summary)


if __name__ == "__main__":
    unittest.main()
