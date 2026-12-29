"""LoggerSession loop behaves like the old Logger::logFunction() -- no adapter."""

import csv
import os
import tempfile
import unittest
from unittest import mock

from nodice import operations
from nodice.logging_params import LogParameter


class _FakeCan:
    def __init__(self):
        self.calls = []

    def clear_rx(self):
        self.calls.append("clear_rx")

    def clear_tx(self):
        self.calls.append("clear_tx")


class _FakeConn:
    def __init__(self, *a, **k):
        self.can = _FakeCan()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _session():
    params = [LogParameter(name="RPM", addr=0x1234, size=2, unit="rpm", description="Engine speed"),
              LogParameter(name="ECT", addr=0x1236, size=1, unit="C", description="Coolant",
                           factor=0.75, offset=-48)]
    s = operations.LoggerSession(device=None, parameters=params)
    s.POLL_PERIOD_S = 0  # don't actually wait in tests
    return s


class LoggerLoop(unittest.TestCase):
    def setUp(self):
        self.p_conn = mock.patch.object(operations, "D2Connection", _FakeConn)
        self.p_conn.start()

    def tearDown(self):
        self.p_conn.stop()

    def test_csv_matches_old_format_and_clears_buffers(self):
        s = _session()
        out = os.path.join(tempfile.mkdtemp(), "log.csv")
        polls = {"n": 0}
        seen_can = {}

        def poll(can):
            seen_can["can"] = can
            polls["n"] += 1
            return [800, 120]

        with mock.patch.object(s, "_register"), mock.patch.object(s, "_poll", side_effect=poll):
            s.run(csv_control=lambda: out, should_stop=lambda: polls["n"] >= 3)

        rows = list(csv.reader(open(out, newline="")))
        # Gordon's reference format: "Time (s)", "name (unit)", no trailing comma.
        self.assertEqual(rows[0], ["Time (s)", "RPM (rpm)", "ECT (C)"])
        self.assertEqual(rows[1][1:], ["800", "42"])           # 120*0.75-48 = 42
        self.assertRegex(rows[1][0], r"^\d+\.\d{4}$")         # 4-decimal time, e.g. 0.0012
        self.assertNotIn(b"\r\n", open(out, "rb").read())      # LF line endings
        self.assertEqual(len(rows), 4)
        self.assertEqual(seen_can["can"].calls[:2], ["clear_rx", "clear_tx"])

    def test_rides_out_a_few_failures(self):
        s = _session()
        results = iter([RuntimeError("t/o"), RuntimeError("t/o"), [1, 2], [3, 4]])
        got = []

        def poll(can):
            r = next(results)
            if isinstance(r, Exception):
                raise r
            return r

        with mock.patch.object(s, "_register"), mock.patch.object(s, "_poll", side_effect=poll):
            s.run(on_values=got.append, should_stop=lambda: len(got) >= 2)
        self.assertEqual(len(got), 2)

    def test_gives_up_after_ten_failures_in_a_row(self):
        s = _session()
        with mock.patch.object(s, "_register"), \
             mock.patch.object(s, "_poll", side_effect=RuntimeError("no reply")):
            with self.assertRaises(RuntimeError) as cm:
                s.run()
        self.assertIn("10 reads failed in a row", str(cm.exception))


if __name__ == "__main__":
    unittest.main()


class LiveReRegister(unittest.TestCase):
    """Toggling labels while connected re-registers between polls (no reconnect)."""

    def setUp(self):
        self.p_conn = mock.patch.object(operations, "D2Connection", _FakeConn)
        self.p_conn.start()

    def tearDown(self):
        self.p_conn.stop()

    def test_change_is_registered_before_next_poll(self):
        s = _session()
        registered = []
        polls = {"n": 0}
        seen = []
        new = [LogParameter(name="MAP", addr=0x2000, size=2)]

        def reg(can):
            registered.append([p.name for p in s.parameters])

        def poll(can):
            polls["n"] += 1
            if polls["n"] == 2:
                self.assertTrue(s.set_parameters(new))
            return [7] * len(s.parameters)

        with mock.patch.object(s, "_register", side_effect=reg), mock.patch.object(s, "_poll", side_effect=poll):
            s.run(on_values=seen.append, should_stop=lambda: polls["n"] >= 4)

        self.assertEqual(registered, [["RPM", "ECT"], ["MAP"]])
        self.assertEqual(list(seen[-1]), ["MAP"])
        self.assertEqual(s.polls, 4)

    def test_same_addresses_need_no_re_register(self):
        s = _session()
        same = [LogParameter(name=p.name, addr=p.addr, size=p.size, factor=2.0) for p in s.parameters]
        self.assertFalse(s.set_parameters(same))
        self.assertEqual(s.parameters[0].factor, 2.0)

    def test_disabled_ones_are_dropped(self):
        s = _session()
        ps = [LogParameter(name="A", addr=0x10, size=1), LogParameter(name="B", addr=0x11, size=1, enabled=False)]
        self.assertTrue(s.set_parameters(ps))
        self.assertEqual([p.name for p in s._take_pending()], ["A"])


class CsvFormat(unittest.TestCase):
    def test_header_and_row_match_reference(self):
        from nodice.operations import LoggerSession
        s = _session()
        s.parameters[1].unit = ""          # a unit-less column is just its name
        self.assertEqual(s.csv_header(), ["Time (s)", "RPM (rpm)", "ECT"])
        self.assertEqual(LoggerSession.csv_row(95.85, [8044.987, 2.29007e-07, 115835.0]),
                         ["95.8500", "8044.99", "2.29007e-07", "115835"])


class UdsLogger(unittest.TestCase):
    def test_uds_platform_uses_the_uds_logger_not_d2(self):
        # A UDS platform must get the UDS logger (0x23 reads), NOT the D2 logger.
        params = [LogParameter(name="RPM", addr=0x1234, size=2)]
        s = operations.logger_session(None, params, pins=None, platform="P3")
        self.assertIsInstance(s, operations.UdsLoggerSession)

    def test_d2_platform_still_uses_the_d2_logger(self):
        params = [LogParameter(name="RPM", addr=0x1234, size=2)]
        s = operations.logger_session(None, params, pins=None, platform="P1")
        self.assertIsInstance(s, operations.LoggerSession)
        self.assertNotIsInstance(s, operations.UdsLoggerSession)

    def test_uds_poll_reads_each_channel_by_address_big_endian(self):
        # _poll must call read_memory_by_address per channel and assemble the
        # bytes big-endian; a refused address is skipped, not fatal.
        from nodice.protocols import uds as uds_proto

        class FakeClient:
            def __init__(self):
                self.calls = []
            def read_memory_by_address(self, addr, size, addr_bytes=4, size_bytes=2):
                self.calls.append((addr, size))
                if addr == 0x2000:
                    raise uds_proto.UdsError(0x23, 0x31)   # request out of range
                return bytes([0x12, 0x34][:size])

        class FakeCan:
            def __init__(self):
                self.client = FakeClient()

        params = [LogParameter(name="A", addr=0x1000, size=2),
                  LogParameter(name="B", addr=0x2000, size=1)]
        s = operations.UdsLoggerSession(None, params, platform="P3")
        can = FakeCan()
        s._register(can)
        vals = s._poll(can)
        self.assertEqual(vals, [0x1234, 0])                 # big-endian; refused -> 0
        self.assertEqual(can.client.calls[0], (0x1000, 2))
        # Refused address is now skipped on the next poll.
        can.client.calls.clear()
        self.assertEqual(s._poll(can), [0x1234, 0])
        self.assertNotIn((0x2000, 1), can.client.calls)
