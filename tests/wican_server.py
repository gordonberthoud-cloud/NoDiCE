"""A pretend WiCAN Pro on the network: its web API in front of PretendWican.

`handle()` is the web API, `Server` serves it over HTTP (the Wi-Fi side) and
`BlePipe` over the Bluetooth framing. Written from MeatPi's documentation.
"""

import json
import os
import re
import struct
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from nodice import ble_http as bh
from nodice.can.frame import CanFrame
from nodice.wican_link import RULE, TIMER, WAKE_SCRIPT
from tests.wican_host import PretendWican

DEVICE_ID = "14c19f44e349"
FILE_LIMIT = 2 * 1024 * 1024


class PretendDevice:
    def __init__(self, ecu=None):
        self.ecu = ecu
        self.files, self.uploads = {}, []
        self.card = True
        self.password = None
        self.boots = 1
        self.applied = {
            "script_engine": {"enabled": False, "allow_reflash": False, "max_runtime_ms": 10000,
                              "exclusive": True, "cli": True},
            "can_manager": {"enabled": False, "baud": "500", "silent": False, "cli": True},
            "event_manager": {"enabled": True, "timers": [{"name": "beat", "period_s": 15}],
                              "rules": [{"name": "mine", "on": "timer.tick", "do": "log.note"}]}}
        self.applied["j2534_server"] = {"enabled": False, "port": 6809, "allow_lan": False, "exclusive": True}
        self.stored = json.loads(json.dumps(self.applied))
        self.wican = None
        self.run, self.running, self.thread, self.result = 0, False, None, None
        self.lock_at_boot = "idle"
        self.volts, self.awake_s = 13.6, 0
        self.can_sent, self.bus_ok = [], True

    def set_up(self):
        for page in (self.stored, self.applied):
            page["script_engine"].update(enabled=True, allow_reflash=True, max_runtime_ms=3600000)
            page["can_manager"].update(enabled=True)
            page["event_manager"].update(timers=[TIMER], rules=[RULE])
            page["j2534_server"].update(enabled=True, allow_lan=True)

    def restart(self):
        self.applied = json.loads(json.dumps(self.stored))
        self.boots += 1
        self.lock_at_boot = "idle" if self.lock() == "idle" else "recovery"
        self.wican, self.run, self.running, self.result = None, 0, False, None

    def handle(self, method, target, body=b"", cookie=""):
        """(status, answer bytes, cookie to set)"""
        url = urlparse(target)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path == "/api/auth/login":
            if json.loads(body)["password"] != self.password:
                return 401, b'{"error":"wrong password"}', None
            return 200, b"{}", f"wican_session={self.boots}abc; Path=/"
        if self.password and cookie != f"wican_session={self.boots}abc":
            return 401, b'{"error":"login"}', None
        committed = self.running and self.wican.committed
        if committed and method != "GET" and url.path != "/api/scripts/stop":
            return 423, b'{"error":"an ECU is being flashed"}', None
        status, doc = self._route(method, url.path, query, body)
        return status, doc if isinstance(doc, bytes) else json.dumps(doc).encode(), None

    def _route(self, method, path, query, body):
        if path == "/api/info":
            return 200, {"device_type": "wican_pro", "model": "WiCAN Pro", "fw_version": "6.0.0",
                         "device_id": DEVICE_ID}
        if path == "/api/status":
            return 200, {"bits": {"sdcard_mounted": self.card}}
        m = re.fullmatch(r"/api/settings/(\w+)", path)
        if m and m[1] in self.stored:
            if method == "GET":
                return 200, dict(self.stored[m[1]], degraded=False,
                                 pending_reboot=self.stored[m[1]] != self.applied[m[1]])
            new = {k: v for k, v in json.loads(body).items() if k not in ("degraded", "pending_reboot")}
            assert set(new) == set(self.stored[m[1]]), "a PUT replaces the whole page"
            self.stored[m[1]] = new
            return 200, {"changed": True}
        if path == "/api/settings/submit":
            changed = self.stored != self.applied
            if changed:
                self.restart()
            return 200, {"reboot": changed}
        if path == "/api/fs/upload":
            if len(body) > FILE_LIMIT:
                return 413, {"error": "too large"}
            self.files[query["path"]] = body
            self.uploads.append(query["path"])
            return 200, {"ok": True, "size": len(body), "path": query["path"]}
        if path == "/api/fs/download":
            f = self.files.get(query["path"])
            return (404, {"error": "not found"}) if f is None else (200, f)
        if path == "/api/can/send":
            assert not self.running, "the script has the bus"
            if self.lock() != "idle":
                return 409, {"error": "an ECU flash holds the bus"}
            frames = json.loads(body)["frames"]
            for f in frames:
                assert f["id"] == "000FFFFE" and f["ext"] is True
                self.can_sent.append((json.loads(body)["bus"], bytes.fromhex(f["data"])))
                car = getattr(self.ecu, "car", None)
                if json.loads(body)["bus"] == "ms" and car is not None:
                    car.body(bytes.fromhex(f["data"]))
                if json.loads(body)["bus"] == "can" and self.ecu is not None:
                    self.ecu.send(CanFrame(0xFFFFE, bytes.fromhex(f["data"]), extended=True))
            return 200, {"ok": self.bus_ok, "sent": len(frames)}
        if path == "/api/sleep":
            return 200, {"enabled": True, "voltage": self.volts, "keep_awake_s": self.awake_s}
        if path == "/api/sleep/keep_awake" and method == "POST":
            assert 1 <= json.loads(body)["seconds"] <= 86400
            self.awake_s = json.loads(body)["seconds"]
            return 200, {"keep_awake_s": self.awake_s}
        if path == "/api/scripts/run":
            return self._start(json.loads(body))
        if path == "/api/scripts/stop":
            if self.running:
                self.wican.stop()
            return 200, {"ok": True}
        if path == "/api/scripts/release":
            assert json.loads(body)["ack"] is True
            if self.running or self.lock() == "idle":
                return 409, {"error": "nothing to release"}
            self.lock_at_boot = "idle"
            if self.wican:
                self.wican.lock = "idle"
            return 200, {"ok": True}
        if path == "/api/scripts/status":
            return 200, self._status(int(query.get("since", 0)))
        return 404, {"error": "not found"}

    def _start(self, doc):
        if self.running or not self.applied["script_engine"]["enabled"]:
            return 409, {"error": "busy or script_engine disabled"}
        assert doc["async"] is True
        if "src" in doc:
            assert len(json.dumps(doc)) <= 8192, "the WiCAN takes no more"
            source = doc["src"].encode()
        else:
            source = self.files[doc["path"]]
        with tempfile.NamedTemporaryFile(suffix=".be", delete=False) as fh:
            fh.write(source)
        lock = self.lock()
        self.wican = w = PretendWican(self.ecu, b"")
        w.lock, w.sd = lock, self.files
        w.committed, w.log, w.phases, w.progress = False, [], [], (0, 0)
        self.hook(w)
        self.run += 1
        self.running, self.result = True, None

        def work():
            ok = w.run(fh.name, **doc["params"])
            os.unlink(fh.name)
            if self.wican is w:             # else: it restarted meanwhile
                self.result = {"run": self.run, "ok": ok,
                               "error": "" if ok else ("killed: " if w.killed else "job_error: ") + w.error.strip()[-150:]}
                self.running = False
        self.thread = threading.Thread(target=work, daemon=True)
        self.thread.start()
        return 202, {"ok": True, "async": True, "run": self.run}

    def lock(self):
        return self.wican.lock if self.wican else self.lock_at_boot

    def tick(self):
        """Ten seconds have passed: what the WiCAN's rule does."""
        if self.running or RULE not in self.applied["event_manager"]["rules"]:
            return False
        w = self.wican or PretendWican(self.ecu, b"")
        w.lock, w.sd = self.lock(), self.files
        with tempfile.NamedTemporaryFile(suffix=".be", delete=False) as fh:
            fh.write(self.files[WAKE_SCRIPT])
        try:
            return w.tick(fh.name)
        finally:
            os.unlink(fh.name)

    def hook(self, w):
        """A test may change the pretend WiCAN before a run."""

    def _status(self, since):
        w = self.wican
        log = list(w.log) if w else []
        out = {"lock": self.lock(), "running": self.running, "async": self.running, "run": self.run,
               "phase": w.phases[-1] if w and w.phases else "", "abort_requested": bool(w and w.abort),
               "progress": {"done": w.progress[0], "total": w.progress[1]} if w else {"done": 0, "total": 0},
               "log": [{"n": n, "ms": 0, "msg": t} for n, t in enumerate(log, 1) if n > since][-96:],
               "next": len(log) + 1}
        if self.result:
            out["result"] = self.result
        return out


class Server:
    """The device on http://127.0.0.1:<port>. `cut(method, path)` True = drop
    the request before it's handled, "after" = handle it but lose the answer."""

    def __init__(self, device):
        self.device, self.cut = device, lambda method, path: False
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _do(self):
                if self.path == "/ws/obd":
                    outer.web_socket(self); return
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                cut = outer.cut(self.command, self.path)
                if cut is True:
                    self.close_connection = True
                    return
                status, out, cookie = outer.device.handle(self.command, self.path, body,
                                                          self.headers.get("Cookie", ""))
                if cut == "after":
                    self.close_connection = True
                    return
                self.send_response(status)
                self.send_header("Content-Length", str(len(out)))
                if cookie:
                    self.send_header("Set-Cookie", cookie)
                self.end_headers()
                self.wfile.write(out)
            do_GET = do_POST = do_PUT = do_DELETE = _do

            def log_message(self, *a):
                pass
        self._srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.host = f"127.0.0.1:{self._srv.server_port}"
        threading.Thread(target=self._srv.serve_forever, daemon=True).start()

    def web_socket(self, handler):
        """tests/wican_adapter_host.py puts the second CAN chip here."""
        handler.send_error(404)

    def close(self):
        self._srv.shutdown()
        self._srv.server_close()


class BlePipe:
    """The device's end of the Bluetooth framing (protocol version 2)."""

    BUFFER = 32 * 1024

    def __init__(self, device, unit=490):
        self.device, self.unit = device, unit
        self.deframe = bh.Deframer()
        self.notify = lambda chunk: None
        self.lose = lambda kind, n: False       # drop the body frame with this counter?
        self.pay_every = 8192
        self.stall = False                      # keep the credits for ourselves
        self.head = None
        self.waiting = self.most = 0
        self.credit = 0

    async def write(self, chunk):
        assert len(chunk) <= self.unit
        for f in self.deframe.feed(chunk):
            self._frame(*f)

    def _send(self, kind, flags, seq, payload=b""):
        data = bh.frame(kind, flags, seq, payload)
        for i in range(0, len(data), self.unit):
            self.notify(data[i:i + self.unit])

    def _frame(self, kind, flags, seq, payload):
        if kind == bh.T_REQ:
            self.head, self.body, self.n, self.seq = json.loads(payload), bytearray(), 0, seq
            assert self.head["p"].startswith("/api/")
            self.unpaid = 0
            if not self.head["len"]:
                self._answer()
        elif kind == bh.T_REQ_BODY and self.head is not None:
            if self.lose(kind, flags >> 4):
                return
            if flags >> 4 != self.n & 15:
                self._reply(400, b"", err="hole")
                return
            self.n += 1
            self.body += payload
            self.unpaid += len(payload)
            self.most = max(self.most, self.unpaid)
            assert self.unpaid <= bh.WINDOW, "sent more than the WiCAN can hold"
            if flags & bh.LAST:
                self._answer()
            elif self.unpaid >= self.pay_every and not self.stall:
                self.unpaid = 0
                self._send(bh.T_CREDIT, 0, seq, struct.pack("<I", len(self.body)))
        elif kind == bh.T_CREDIT:
            self.credit = struct.unpack("<I", payload)[0]
            self._pump()

    def _answer(self):
        assert len(self.body) == self.head["len"]
        status, out, _cookie = self.device.handle(self.head["m"], self.head["p"], bytes(self.body))
        self._reply(status, out)

    def _reply(self, status, out, err=None):
        self.head = None
        doc = {"s": status, "err": err} if err else {"s": status, "ct": "x", "len": len(out)}
        self._send(bh.T_RSP, 0, self.seq, json.dumps(doc).encode())
        self.out, self.at, self.k, self.credit = out, 0, 0, 0
        self._pump()

    def _pump(self):
        """One frame per notification, at most WINDOW beyond the last credit."""
        room = self.unit - 8
        while self.out is not None:
            piece = self.out[self.at:self.at + room]
            if piece and self.at + len(piece) - self.credit > bh.WINDOW:
                return
            flags = (self.k & 15) << 4 | (0 if piece else bh.LAST)
            if not self.lose("out", self.k):
                self._send(bh.T_RSP_BODY, flags, self.seq, piece)
            self.k += 1
            self.at += len(piece)
            if not piece:
                self.out = None
