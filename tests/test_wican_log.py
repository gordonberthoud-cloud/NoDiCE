"""Logging over a WiCAN Pro: the real log script in the WiCAN's script
language, a pretend WiCAN behind its web API, and a pretend ECU that keeps a
list of addresses like the ME9.0 does.
"""

import csv
import os
import tempfile
import time
import unittest
from unittest import mock

from nodice import wican_link, wican_log
from nodice.can.frame import CanFrame
from nodice.logging_params import LogParameter
from nodice.protocols.d2.framing import encode_request

from tests.wican_host import build_host
from tests.wican_server import PretendDevice, Server

READY = build_host() is not None


class LogEcu:
    """An engine ECU in a car, asked for live values (D2 AA / A6)."""

    proc = None

    def __init__(self):
        self.rx, self.list, self.polls = [], [], 0
        self.ram = lambda addr, n: (addr & 0xFFFF).to_bytes(4, "big")[-n:]
        self.answers = lambda: True          # does it answer this poll?
        self.requests = []

    def _reply(self, service, data):
        for f in encode_request(0x7A, [service], data):
            self.rx.append(CanFrame(0x0110483C, bytes(8), extended=True))       # other traffic
            self.rx.append(CanFrame(0x00800021, bytes(f.data), extended=True))

    def send(self, frame, *a, **k):
        d = bytes(frame.data)
        self.requests.append(d)
        logical = d[1:1 + (d[0] & 0x0F) - 8]
        if logical == b"\x7A\xAA\x00":
            self.list = []
            self._reply(0xEA, b"\x00")
        elif logical[:3] == b"\x7A\xAA\x50":
            addr, n = int.from_bytes(logical[3:6], "big"), logical[6]
            if addr == 0x666666:
                self._reply(0x7F, b"\x31")
                return
            self.list.append((addr, n))
            self._reply(0xEA, b"\x50" + logical[3:7])
        elif logical == b"\x7A\xA6\xF0\x00\x01":
            self.polls += 1
            if self.answers():
                self._reply(0xE6, b"\xF0\x00" + b"".join(self.ram(a, n) for a, n in self.list))

    def receive(self, count, timeout_ms=0):
        out, self.rx = self.rx[:count], self.rx[count:]
        if not out:
            time.sleep(min(timeout_ms, 20) / 1000.0)
        return out

    def clear_rx(self):
        self.rx = []


class Adapter:
    label = "WiCAN Pro (test)"

    def __init__(self, host):
        self.host = host

    def open(self):
        return wican_link.Wican(wican_link.WifiLink(self.host, timeout=5))


class ScriptTextTest(unittest.TestCase):
    def test_fits(self):
        text = wican_log.script_text()
        self.assertLess(len(text), 4000)                 # the WiCAN takes 8 KB, the list included
        self.assertNotIn("#", text)

    def test_same_requests_as_the_wired_logger(self):
        with open(wican_log.wican.LOG_SCRIPT_PATH, encoding="utf-8") as fh:
            text = fh.read()
        for service, params in (([0xAA, 0x00], b""), ([0xA6, 0xF0, 0x00], b"\x01")):
            self.assertIn(encode_request(0x7A, service, params)[0].data.hex().upper(), text)
        self.assertIn(encode_request(0x7A, [0xAA, 0x50], bytes(4))[0].data[:4].hex().upper(), text)


@unittest.skipUnless(READY, "needs a C compiler and the script language (make -C firmware/wican)")
class LogTest(unittest.TestCase):
    def setUp(self):
        self.ecu = LogEcu()
        self.device = PretendDevice(self.ecu)
        self.device.set_up()
        self.device.hook = lambda w: setattr(w, "real_time", True)
        self.device.card = False                         # logging needs no memory card
        self.server = Server(self.device)
        self.addCleanup(self.server.close)
        self.said, self.values = [], []
        self.params = [LogParameter("rpm", 0x7FB1C4, 2, factor=0.25), LogParameter("flag", 0x7FB029, 1),
                       LogParameter("load", 0x7FAAAA, 2)]

    def session(self, params=None, **kw):
        s = wican_log.WicanLoggerSession(Adapter(self.server.host), params or self.params,
                                         on_status=self.said.append, **kw)
        s.LINK_POLL_S = 0.02
        return s

    def run_for(self, s, n, csv_control=None, during=lambda: None, limit=40):
        end = time.monotonic() + limit

        def stop():
            during()
            return len(self.values) >= n or time.monotonic() > end
        s.run(self.values.append, self.said.append, stop, csv_control)
        self.assertGreaterEqual(len(self.values), n, self.said)

    def test_values(self):
        s = self.session()
        self.run_for(s, 25)
        self.assertEqual(self.values[-1], {"rpm": 0xB1C4 * 0.25, "flag": 0x29, "load": 0xAAAA})
        self.assertEqual(self.ecu.list, [(0x7FB1C4, 2), (0x7FB029, 1), (0x7FAAAA, 2)])
        self.assertIn("Connected. Reading live values.", self.said)
        self.assertFalse(self.device.running)            # the script was stopped
        self.assertGreater(self.device.awake_s, 0)

    def test_many_labels_and_the_csv(self):
        params = [LogParameter(f"p{i}", 0x7F0000 + i * 4, 4) for i in range(60)]     # 240 bytes: 3 lines
        fd, path = tempfile.mkstemp(suffix=".csv")
        os.close(fd)
        self.addCleanup(os.unlink, path)
        self.run_for(self.session(params), 20, csv_control=lambda: path)
        self.assertEqual(self.values[-1], {f"p{i}": float(i * 4) for i in range(60)})
        with open(path, encoding="utf-8") as fh:
            rows = list(csv.reader(fh))
        times = [float(r[0]) for r in rows[1:]]
        self.assertEqual(times[0], 0.0)
        steps = [round(b - a, 3) for a, b in zip(times, times[1:])]
        self.assertTrue(all(0 < d < 0.2 for d in steps), steps)      # the WiCAN's clock, not ours

    def test_changing_the_list_while_connected(self):
        s = self.session()

        def during():
            if len(self.values) == 5:
                s.set_parameters([LogParameter("other", 0x7F1234, 2)])
        self.run_for(s, 12, during=during)
        self.assertEqual(self.values[-1], {"other": 0x1234})

    def test_ecu_misses_a_few(self):
        n = [0]

        def answers():
            n[0] += 1
            return n[0] not in (6, 7)
        self.ecu.answers = answers
        self.run_for(self.session(), 15)
        self.assertTrue(any("Read failed (2/10): no answer from the ECU" in m for m in self.said), self.said)

    def test_ecu_gone(self):
        self.ecu.answers = lambda: self.ecu.polls < 5
        with self.assertRaisesRegex(RuntimeError, "Lost contact with the ECU"):
            self.run_for(self.session(), 100, limit=60)

    def test_ecu_refuses_an_address(self):
        with self.assertRaisesRegex(wican_link.WicanError, "refused"):
            self.run_for(self.session([LogParameter("x", 0x666666, 2)]), 1)

    def test_its_time_is_up(self):
        old, wican_log.MINUTES = wican_log.MINUTES, 0.005               # 0.3 s
        self.addCleanup(setattr, wican_log, "MINUTES", old)
        self.run_for(self.session(), 25)
        self.assertGreater(self.device.run, 2)                          # started again, unnoticed
        self.assertFalse([m for m in self.said if "failed" in m], self.said)

    def test_connection_drops_for_a_moment(self):
        n = [0]

        def cut(_m, path):
            n[0] += "status" in path
            return "status" in path and 20 < n[0] < 23
        self.server.cut = cut
        s = self.session()
        self.run_for(s, 30)
        self.assertEqual(s.missed, 0)
        self.assertIn("Connected. Reading live values.", self.said[-3:])

    def test_too_slow_a_connection_is_mentioned(self):
        s = self.session()
        s.LINK_POLL_S = 0.02
        real = self.device._status

        def few(since):                                  # keeps only the last 2 lines
            st = real(since)
            st["log"] = st["log"][-2:]
            return st

        def during():
            if len(self.values) == 5:
                self.device._status, s.LINK_POLL_S = few, 0.6
        self.run_for(s, 12, during=during)
        self.assertGreater(s.missed, 0)
        self.assertEqual(len([m for m in self.said if "too slow" in m]), 1)

    def test_busy_with_something_else(self):
        with mock.patch.object(PretendDevice, "_status", lambda s, since: {"running": True, "run": 7}), \
                self.assertRaisesRegex(wican_link.WicanError, "busy"):
            self.run_for(self.session(), 1)


if __name__ == "__main__":
    unittest.main()
