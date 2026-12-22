"""The pretend WiCAN as an adapter: its J2534 server and its second CAN chip's
command line, in front of a pretend car with an engine bus and a body bus.
Written from MeatPi's documentation.
"""

import base64
import hashlib
import re
import socket
import struct
import threading
import time

from nodice.can.frame import CanFrame
from nodice.protocols.d2.framing import encode_request
from tests.wican_server import PretendDevice, Server

REPLY_ID = 0x00800021


class BusCar:
    """`modules[bus][address] = {request bytes: reply bytes after the echo}`;
    `chatter[bus]` = frames that are always on that bus."""

    def __init__(self):
        self.modules = {"hs": {}, "ms": {}}
        self.chatter = {"hs": [], "ms": []}
        self.obd = {}                      # {(id, data without padding): [(id, data)]}
        self.got = []                      # (bus, id, data, 29-bit?)
        self.dead = set()                  # buses where nobody acknowledges
        self.asleep = 0                    # sends the body bus needs before it answers

    def frame(self, bus, can_id, data, wide):
        """A frame arrives: the frames the car answers with. None = no acknowledgement."""
        if bus in self.dead:
            return None
        if bus == "ms" and self.asleep:
            self.asleep -= 1
            return None
        self.got.append((bus, can_id, data, wide))
        if not wide:
            return [f for (i, d), out in self.obd.items() if i == can_id and data.startswith(d) for f in out]
        if can_id != 0xFFFFE or data[0] & 0xC0 != 0xC0:        # (multi-frame requests get no answer)
            return []
        module = self.modules[bus].get(data[1], {})
        for request, reply in module.items():
            if data[2:2 + len(request)] == request and data[0] >= 0xC8 + 1 + len(request):
                echo = bytes([request[0] + 0x40]) + request[1:]
                return [(REPLY_ID, bytes(f.data)) for f in encode_request(data[1], echo, reply)]
        return []


class J2534Side:
    """One tester's session of the J2534 server (wire version 2)."""

    HEAD, MSG = struct.Struct("<HBBHHI"), struct.Struct("<6I")

    def __init__(self, car, write, speed=500000, unit=None):
        self.car, self.write, self.speed, self.unit = car, write, speed, unit
        self.buf, self.opened, self.channels, self.kinds = bytearray(), False, {}, []
        self.clock = 0
        self.alive = True
        threading.Thread(target=self._chatter, daemon=True).start()

    def _send(self, kind, seq, channel, payload):
        data = self.HEAD.pack(0x4A35, 1, kind, seq, channel, len(payload)) + payload
        for i in range(0, len(data), self.unit or len(data)):
            self.write(data[i:i + (self.unit or len(data))])

    def _ack(self, seq, channel, status=0, result=None):
        self._send(0x80, seq, channel, struct.pack("<I", status) + (b"" if result is None else struct.pack("<I", result)))

    def _rx(self, can_id, data, wide):
        self.clock += 1000
        raw = struct.pack(">I", can_id) + data
        for number, ch in list(self.channels.items()):
            if ch["filters"] and not any(all((a ^ b) & m == 0 for a, b, m in zip(raw, p, k)) for k, p in ch["filters"]):
                continue
            head = self.MSG.pack(5, 0x100 if wide else 0, 0, self.clock, 0, len(raw))
            self._send(0x81, 0, number, head + raw)

    def _chatter(self):
        while self.alive:
            for can_id, data in self.car.chatter["hs"]:
                self._rx(can_id, data, True)
            time.sleep(0.02)

    def feed(self, chunk):
        self.buf += chunk
        while len(self.buf) >= 12:
            magic, version, kind, seq, channel, n = self.HEAD.unpack_from(self.buf)
            assert magic == 0x4A35 and version == 1 and n <= 4384 and seq
            if len(self.buf) < 12 + n:
                return
            payload = bytes(self.buf[12:12 + n])
            del self.buf[:12 + n]
            self.kinds.append(kind)
            self._request(kind, seq, channel, payload)

    def _messages(self, raw):
        out = []
        while raw:
            _p, _r, flags, _t, _x, n = self.MSG.unpack_from(raw)
            out.append((flags, raw[24:24 + n]))
            raw = raw[24 + n:]
        return out

    def _request(self, kind, seq, channel, payload):
        if kind == 1:
            assert payload == b"\2\0\0\0"
            self._ack(seq, 0, 0, 2)
        elif kind == 2:
            self.opened = True
            self._ack(seq, 0, 0, 1)
        elif not self.opened:
            self._ack(seq, 0, 0x08)
        elif kind == 3:
            self.opened, self.channels = False, {}
            self._ack(seq, 0)
        elif kind == 4:
            protocol, _flags, baud = struct.unpack("<3I", payload)
            number = next(i for i in range(1, 6) if i not in self.channels)
            if protocol != 5 or number > 4 or baud != self.speed:
                self._ack(seq, 0, 0x03 if protocol != 5 else 0x07 if number > 4 else 0x19)
                return
            self.channels[number] = {"filters": []}
            self._ack(seq, number, 0, number)
        elif kind == 0x15:
            assert struct.unpack("<I", payload)[0] == 3
            self._ack(seq, 0, 0, 12345)
        elif channel not in self.channels:
            self._ack(seq, channel, 0x02)
        elif kind == 5:
            del self.channels[channel]
            self._ack(seq, channel)
        elif kind == 0x11:
            assert payload[:4] == b"\1\0\0\0"
            (_f, mask), (_f, pattern) = self._messages(payload[4:])
            self.channels[channel]["filters"].append((mask, pattern))
            self._ack(seq, channel, 0, len(self.channels[channel]["filters"]))
        elif kind == 0x10:
            msgs = self._messages(payload[4:])
            assert len(msgs) == struct.unpack_from("<I", payload)[0]
            for flags, raw in msgs:
                got = self.car.frame("hs", struct.unpack_from(">I", raw)[0], raw[4:], bool(flags & 0x100))
                if got is None:
                    self._ack(seq, channel, 0x07)
                    return
                for can_id, data in got:                # may come before the ACK
                    self._rx(can_id, data, bool(flags & 0x100))
            self._ack(seq, channel)
        else:
            raise AssertionError(f"request 0x{kind:X}")


class ChipSide:
    """The second CAN chip's command line."""

    OK = ("ATCAF0", "ATCAF1", "ATAT0", "ATCRA", "ATTPB", "ATTP6", "VTSET_CAN B")

    def __init__(self, car, write, unit=None):
        self.car, self.unit = car, unit
        self._write = write
        self.line, self.last = "", ""
        self.words = []                   # every command it got
        self.slot = self.header = self.wide = None
        self.priority, self.echo, self.spaces, self.wait = 0, True, True, 0.1
        self.mask = None
        self.job = 0                      # the output that is running now, 0 = none
        self.jobs = 0
        self.lock = threading.RLock()

    def say(self, text):
        data = text.encode()
        for i in range(0, len(data), self.unit or len(data)):
            self._write(data[i:i + (self.unit or len(data))])

    def feed(self, chunk):
        with self.lock:
            for ch in chunk.decode("ascii"):
                if self.job:                         # any character ends what it's printing
                    self.job = 0
                    self.say("STOPPED\r\r>")
                    if ch == " ":
                        continue
                if ch != "\r":
                    self.line += ch
                    continue
                line, self.line = self.line.replace(" ", "") if "VT" not in self.line else self.line.strip(), ""
                if self.echo:
                    self.say(line + "\r")
                self._command(line or self.last)
                self.last = line or self.last

    def _command(self, word):
        self.words.append(word)
        assert not re.match(r"ATSP|ATLNK|STP\d|VTP\d", word), f"{word} writes the chip's memory"
        m = re.fullmatch(r"VTSET_CAN B,(01|81),(01|02|04),MS_CAN", word)
        if m:
            self.slot = (m[1] == "01", 500000 // int(m[2], 16))
        elif word == "ATTPB":
            self.wide = self.slot[0]
        elif word == "ATE0":
            self.echo = False
        elif word in ("ATS0", "ATS1"):
            self.spaces = word == "ATS1"
        elif word == "ATH1":
            pass
        elif word.startswith("ATST"):
            self.wait = int(word[4:], 16) * 0.004
        elif word.startswith("ATCP"):
            self.priority = int(word[4:], 16)
        elif word.startswith("ATSH"):
            assert len(word) == (10 if self.wide else 7)
            self.header = int(word[4:], 16)
        elif word.startswith("ATCM"):
            self.mask = int(word[4:], 16)
        elif word == "ATMA":
            self._run(None); return
        elif re.fullmatch(r"([0-9A-F]{2}){1,8}", word):
            self._run(bytes.fromhex(word)); return
        elif word not in self.OK and not word.startswith("ATCF"):
            self.say("?\r\r>"); return
        self.say("OK\r\r>")

    def _show(self, can_id, data):
        raw = f"{can_id:08X}" if self.wide else f"{can_id:03X}"
        raw += data.hex().upper()
        if self.spaces:
            at = 0 if self.wide else 3
            raw = (raw[:at] + " " if at else "") + " ".join(re.findall("..", raw[at:]))
        self.say(raw + "\r")

    def _run(self, data):
        self.jobs += 1
        self.job = job = self.jobs
        assert self.slot[1] == 125000 or data is None, "sending at the wrong speed jams the bus"
        said = []
        if data is not None:
            can_id = (self.priority << 24 if self.wide else 0) | self.header
            said = self.car.frame("ms", can_id, data, self.wide)
            if said is None:
                self.job = 0
                self.say("CAN ERROR\r\r>"); return

        def work():
            end = time.monotonic() + self.wait if data is not None else None
            time.sleep(0.005)
            heard = 0
            while True:
                with self.lock:
                    if self.job != job:
                        return
                    frames = list(said) + (self.car.chatter["ms"] if self.mask == 0 else [])
                    said.clear()
                    for f in frames:
                        self._show(*f)
                        heard += 1
                    if end is not None and time.monotonic() > end:
                        self.job = 0
                        self.say(("" if heard else "NO DATA\r") + "\r>")
                        return
                time.sleep(0.02)
        threading.Thread(target=work, daemon=True).start()


class AdapterServer(Server):
    """The device over Wi-Fi, with the two streams."""

    def __init__(self, car=None, device=None):
        super().__init__(device or PretendDevice())
        self.car = car or BusCar()
        self.sessions, self.chips = [], []
        self._tcp = socket.create_server(("127.0.0.1", 0))
        for page in (self.device.stored, self.device.applied):
            page["j2534_server"]["port"] = self._tcp.getsockname()[1]
        self.socks = []
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:                                     # one tester at a time
            try:
                sock, _ = self._tcp.accept()
            except OSError:
                return
            if not all(self.device.applied["j2534_server"][k] for k in ("enabled", "allow_lan")):
                sock.close(); continue
            self.socks.append(sock)
            lock = threading.Lock()

            def write(data, sock=sock, lock=lock):
                with lock:
                    try:
                        sock.sendall(data)
                    except OSError:
                        pass
            side = J2534Side(self.car, write, int(self.device.applied["can_manager"]["baud"]) * 1000)
            self.sessions.append(side)
            try:
                while chunk := sock.recv(4096):
                    side.feed(chunk)
            except OSError:
                pass
            side.alive = False
            sock.close()

    def web_socket(self, h):
        if self.device.password and h.headers.get("Cookie", "") != f"wican_session={self.device.boots}abc":
            h.send_response(401); h.send_header("Content-Length", "0"); h.end_headers(); return
        accept = hashlib.sha1((h.headers["Sec-WebSocket-Key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
        h.send_response(101)
        for k, v in (("Upgrade", "websocket"), ("Connection", "Upgrade"),
                     ("Sec-WebSocket-Accept", base64.b64encode(accept).decode())):
            h.send_header(k, v)
        h.end_headers()
        h.close_connection = True

        def frame(kind, data):
            size = bytes([len(data)]) if len(data) < 126 else b"\x7e" + struct.pack(">H", len(data))
            try:
                h.wfile.write(bytes([0x80 | kind]) + size + data)
                h.wfile.flush()
            except (OSError, ValueError):
                pass
        chip = ChipSide(self.car, lambda data: frame(2, data))
        self.chips.append(chip)
        frame(9, b"ping")
        self.pongs = []
        while True:
            head = h.rfile.read(2)
            if len(head) < 2:
                return
            assert head[1] & 0x80, "a client has to mask"
            n = head[1] & 0x7F
            mask, data = h.rfile.read(4), h.rfile.read(n)
            data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            if head[0] & 0x0F == 2:
                chip.feed(data)
            elif head[0] & 0x0F == 10:
                self.pongs.append(data)

    def drop(self):
        """The Wi-Fi is gone."""
        for s in self.socks:
            s.shutdown(socket.SHUT_RDWR)

    def close(self):
        self._tcp.close()
        super().close()


__all__ = ["AdapterServer", "BusCar", "CanFrame", "ChipSide", "J2534Side", "REPLY_ID"]
