"""A WiCAN Pro as an ordinary J2534 adapter.

`WicanLibrary` and `WicanChannel` have the same methods as `J2534Library` and
`J2534Channel` in j2534/api.py, so everything NoDiCE does with a wired adapter
runs over Wi-Fi or Bluetooth unchanged.

The WiCAN has two ways onto the car, and a channel uses the one its pins need:

* Pins 6+14 (engine bus): the WiCAN's own J2534 server. Frames come and go as
  they are on the bus, with the WiCAN's time stamps.
* Pins 3+11 (body bus): its second CAN chip, which understands typed commands
  like an ELM327. Slower, about ten sends a second, but it hears that bus.

Reading and flashing the P1 engine ECU doesn't come through here: the WiCAN
does those by itself (wican_link.py).

Written from MeatPi's description of both. Never tried on a real WiCAN Pro.
"""

import collections
import contextlib
import re
import struct
import threading
import time

from . import wican_link
from .ble_http import LinkError
from .j2534 import constants as c
from .j2534 import shared
from .j2534.errors import J2534Error

PINS_ENGINE = 0x060E
PINS_BODY = 0x030B

MAGIC, WIRE = 0x4A35, 1
HELLO, OPEN, CLOSE, CONNECT, DISCONNECT = 1, 2, 3, 4, 5
WRITE_MSGS, START_FILTER, IOCTL = 0x10, 0x11, 0x15
ACK, RX_MSG = 0x80, 0x81
HEADER = struct.Struct("<HBBHHI")
MSG_HEAD = struct.Struct("<6I")
MAX_FRAME = 8192             # nothing the WiCAN sends is longer
WRITE_MAX = 100              # messages in one request (it takes 4384 bytes)

KEEP = 20000                 # frames a channel holds for its reader


def message(can_id, data, extended, protocol=c.CAN):
    body = struct.pack(">I", can_id) + bytes(data)
    return MSG_HEAD.pack(protocol, 0, c.CAN_29BIT_ID if extended else 0, 0, 0, len(body)) + body


class Frames:
    """Bytes in, whole (type, seq, channel, payload) frames out."""

    def __init__(self):
        self._buf = bytearray()

    def feed(self, chunk):
        buf, out = self._buf, []
        buf += chunk
        while len(buf) >= HEADER.size:
            magic, version, kind, seq, channel, n = HEADER.unpack_from(buf)
            if magic != MAGIC or version != WIRE or n > MAX_FRAME:
                raise LinkError("the WiCAN sent something NoDiCE can't read")
            if len(buf) < HEADER.size + n:
                break
            out.append((kind, seq, channel, bytes(buf[HEADER.size:HEADER.size + n])))
            del buf[:HEADER.size + n]
        return out


class WicanLibrary:
    """One WiCAN, opened. `adapter` is a wican_link.WirelessAdapter; with a
    `client` (a Wican that is connected already) that connection is used and
    left open at the end."""

    NAME = "The WiCAN"
    ANSWER_S = 10.0
    RENEW_S = 3600.0             # well within wican_link.AWAKE_S

    def __init__(self, adapter, client=None):
        self.dll_path = adapter            # what j2534.shared knows an open adapter by
        self.device_id = None
        self.lock = threading.RLock()      # one request at a time
        self._client, self._own = client, client is None
        self._stream = self._chip = None
        self._seq = 0
        self._channels = {}
        self._news = threading.Condition()
        self._answer = self._lost = None

    # -- opening ----------------------------------------------------------------
    def load(self):
        if self._client is None:
            try:
                self._client = self.dll_path.connect()
            except Exception as exc:  # noqa: BLE001 - shown like any adapter that won't open
                raise J2534Error(f"Couldn't connect to {self.dll_path.label}: {exc}") from exc
        return self

    def open(self):
        self._frames = Frames()
        try:
            self._stream = self._client.link.stream("j2534", self._feed, self._gone, self._client.j2534_port())
            self._request(HELLO, payload=struct.pack("<I", 2))
            self.device_id = self._request(OPEN)
            self.stay_awake()
        except J2534Error:
            self.close()
            raise
        except Exception as exc:  # noqa: BLE001 - shown like any adapter that won't open
            self.close()
            raise J2534Error(f"{self.dll_path.label} didn't open: {exc}") from exc
        return self.device_id

    def stay_awake(self):
        """Hold off the WiCAN's power saving while it's open, however long that is."""
        self._renew = time.monotonic() + self.RENEW_S
        self._client.stay_awake()

    def renew(self):
        if time.monotonic() > self._renew:
            with contextlib.suppress(Exception):
                self.stay_awake()

    def close(self):
        if self.device_id is not None and self._lost is None:
            with contextlib.suppress(Exception):
                self._request(CLOSE)
                self._client.stay_awake(60)
        self.device_id = None
        if self._chip is not None:
            wican_link.chip_free_at[self.dll_path.device_id] = time.monotonic() + wican_link.CHIP_HOLD_S
        for part in (self._chip, self._stream):
            if part is not None:
                part.close()
        self._chip = self._stream = None
        if self._own and self._client is not None:
            self._client.close()
            self._client = None

    # -- requests ---------------------------------------------------------------
    def _feed(self, chunk):
        """Called by the link with whatever the WiCAN sent."""
        try:
            frames = self._frames.feed(chunk)
        except LinkError as exc:
            self._gone(str(exc)); return
        for kind, seq, channel, payload in frames:
            if kind == RX_MSG:
                ch = self._channels.get(channel)
                if ch is not None and len(payload) >= MSG_HEAD.size + 4:
                    _p, status, _t, stamp, _x, n = MSG_HEAD.unpack_from(payload)
                    data = payload[MSG_HEAD.size:MSG_HEAD.size + n]
                    if not status & 0x09:                 # not our own frames coming back
                        ch.heard(struct.unpack_from(">I", data)[0], data[4:], stamp)
            elif kind == ACK:
                with self._news:
                    self._answer = (seq, payload)
                    self._news.notify_all()

    def _gone(self, why="the connection dropped"):
        with self._news:
            self._lost = why
            self._news.notify_all()
        for ch in list(self._channels.values()):
            ch.wake()

    def check_link(self):
        if self._lost is not None:
            raise J2534Error(f"Lost the WiCAN: {self._lost}")

    def _request(self, kind, channel=0, payload=b""):
        """Send one request, wait for its answer and return the number in it."""
        with self.lock:
            self.check_link()
            self._seq = seq = self._seq % 0xFFFF + 1
            try:
                self._stream.send(HEADER.pack(MAGIC, WIRE, kind, seq, channel, len(payload)) + payload)
            except LinkError as exc:
                self._gone(str(exc))
            with self._news:
                self._news.wait_for(lambda: self._lost or self._answer and self._answer[0] == seq, self.ANSWER_S)
                self.check_link()
                got, body = self._answer or (0, b"")
            if got != seq or len(body) < 4:
                raise J2534Error("The WiCAN doesn't answer. Is another program using it?" if kind == HELLO else
                                 "The WiCAN stopped answering")
            status = struct.unpack_from("<I", body)[0]
            if status:
                raise J2534Error("The WiCAN refused", code=status)
            return struct.unpack_from("<I", body, 4)[0] if len(body) >= 8 else None

    # -- info ---------------------------------------------------------------------
    def read_vbatt(self):
        mv = self._request(IOCTL, payload=struct.pack("<I", c.READ_VBATT))
        if mv is None:
            raise J2534Error("This WiCAN's firmware doesn't tell the battery voltage")
        return mv / 1000.0

    def read_version(self):
        info = self._client.info()
        return str(info.get("fw_version", "?")), "part of NoDiCE", "04.04"

    def last_error(self):
        return None

    # -- channels -------------------------------------------------------------------
    def connect(self, protocol_id, flags, baudrate):
        if protocol_id not in (c.CAN, c.CAN_PS):
            raise J2534Error("The WiCAN can't do this", code=0x03)
        if flags & c.PHYSICAL_CHANNEL:
            raise J2534Error("The WiCAN can't do this", code=0x06)
        ch = WicanChannel(self, protocol_id, flags, baudrate)
        if protocol_id == c.CAN:
            ch.use_pins(PINS_ENGINE)
        return ch

    def _engine_bus(self, ch, flags, baudrate):
        """Open `ch` on the WiCAN's own CAN controller; returns its number."""
        number = self._request(CONNECT, payload=struct.pack("<3I", c.CAN, flags & c.CAN_29BIT_ID, baudrate))
        self._channels[number] = ch
        return number

    def _body_bus(self):
        """The second CAN chip, opened when first needed."""
        if self._chip is None:
            chip = BodyBus()
            try:
                chip.open(self._client.link)
            except LinkError as exc:
                chip.close()
                raise J2534Error(f"Couldn't reach the WiCAN's second CAN chip: {exc}") from exc
            self._chip = chip
        return self._chip

    def __enter__(self):
        if self.device_id is None:
            self.load()
            self.open()
        return self

    def __exit__(self, *exc):
        self.close()


class WicanChannel:
    """One connected bus. Create via WicanLibrary.connect()."""

    SLICE_S = 0.05

    def __init__(self, library, protocol_id, flags, baudrate):
        self._lib = library
        self.protocol_id, self.baudrate = protocol_id, baudrate
        self._flags = flags
        self.tx_flags = flags & c.CAN_29BIT_ID
        self.channel_id = None              # its number on the engine bus
        self._chip = None                   # or the second chip, on the body bus
        self._pins = None
        self._config = {}
        self._filters = []                  # for the body bus: the server filters the engine bus
        self._heard = collections.deque(maxlen=KEEP)
        self._news = threading.Condition()

    # -- setting it up --------------------------------------------------------------
    def use_pins(self, pins):
        if self._pins is not None:
            if pins != self._pins:
                raise J2534Error(f"{self._lib.NAME} can't change a channel's pins", code=0x13)
            return
        if pins == PINS_ENGINE:
            self.channel_id = self._lib._engine_bus(self, self._flags, self.baudrate)
        elif pins == PINS_BODY:
            chip = self._lib._body_bus()
            chip.attach(self, self.baudrate)
            self._chip = chip
        else:
            raise J2534Error("The WiCAN has CAN on pins 6 + 14 and 3 + 11 only", code=0x13)
        self._pins = pins

    def _ready(self):
        if self._pins is None:
            raise J2534Error("Pick the CAN pins first", code=0x13)
        self._lib.check_link()

    def set_config(self, params):
        """The pins matter; the speed is fixed at connect, the rest is the WiCAN's own."""
        for key, value in params:
            if key == c.J1962_PINS:
                self.use_pins(value)
            elif key == c.DATA_RATE and value != self.baudrate:
                raise J2534Error(f"{self._lib.NAME} can't change a channel's speed", code=0x19)
            self._config[key] = value

    def get_config(self, parameter):
        if parameter == c.J1962_PINS and self._pins is not None:
            return self._pins
        if parameter in self._config:
            return self._config[parameter]
        raise J2534Error(f"{self._lib.NAME} doesn't tell this", code=0x01)

    def start_pass_filter(self, mask, pattern):
        self._ready()
        mask, pattern = bytes(mask), bytes(pattern)
        if self._chip is None:
            head = [MSG_HEAD.pack(c.CAN, 0, self.tx_flags, 0, 0, len(b)) + b for b in (mask, pattern)]
            return self._lib._request(START_FILTER, self.channel_id,
                                      struct.pack("<I", c.PASS_FILTER) + b"".join(head))
        self._filters.append((int.from_bytes(mask, "big"), int.from_bytes(pattern, "big")))
        return len(self._filters)

    # -- receiving --------------------------------------------------------------------
    def heard(self, can_id, data, stamp):
        """A frame from the bus (called by the link's own thread)."""
        if self._filters and not any((can_id ^ pattern) & mask == 0 for mask, pattern in self._filters):
            return
        with self._news:
            self._heard.append((can_id, bytes(data), stamp))
            self._news.notify_all()

    def wake(self):
        with self._news:
            self._news.notify_all()

    def clear_rx_buffer(self):
        self._heard.clear()

    def clear_tx_buffer(self):
        pass                                # a send returns when it's on the bus: nothing is queued

    def read_timed(self, max_msgs=64, timeout=100):
        self._ready()
        self._lib.renew()
        end = time.monotonic() + timeout / 1000.0
        while True:
            left = max(0.0, end - time.monotonic())
            if self._chip is not None:
                if not self._heard:
                    self._chip.listen(self)
                left = min(left, self.SLICE_S)       # it may stop printing: then it's told again
            with self._news:
                self._news.wait_for(lambda: self._heard or self._lib._lost, left)
                out = [self._heard.popleft() for _ in range(min(max_msgs, len(self._heard)))]
            if out or self._lib._lost or time.monotonic() >= end:
                break
        if not out:
            self._lib.check_link()
        return out

    def read(self, max_msgs=16, timeout=100):
        return [(can_id, data) for can_id, data, _t in self.read_timed(max_msgs, timeout)]

    # -- sending ------------------------------------------------------------------------
    def write_many(self, frames, timeout=200):
        self._ready()
        if self._chip is not None:
            for can_id, payload, extended in frames:
                self._chip.send(can_id, bytes(payload), bool(self.tx_flags or extended))
            return
        for i in range(0, len(frames), WRITE_MAX):
            part = [message(can_id, payload, self.tx_flags or extended)
                    for can_id, payload, extended in frames[i:i + WRITE_MAX]]
            self._lib._request(WRITE_MSGS, self.channel_id, struct.pack("<I", len(part)) + b"".join(part))

    def write(self, can_id, payload, extended=True, timeout=200):
        self.write_many([(can_id, payload, extended)], timeout)

    # -- the end ------------------------------------------------------------------------
    def disconnect(self):
        if self._chip is not None:
            self._chip.detach(self)
            self._chip = None
        if self.channel_id is not None:
            self._lib._channels.pop(self.channel_id, None)
            if self._lib._lost is None and self._lib.device_id is not None:
                self._lib._request(DISCONNECT, self.channel_id)
            self.channel_id = None
        self._pins = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.disconnect()


class BodyBus:
    """Pins 3+11 through the WiCAN's second CAN chip.

    It takes one line at a time and types ">" when it's done. After a frame it
    prints what it hears for a moment; `ATMA` prints everything until the next
    character. Words that write to the chip's own memory are never used."""

    NAME = "The WiCAN's second CAN chip"
    SLOT = "B"                    # the chip's user slot for this bus
    TRANSCEIVER = "MS_CAN"
    DIVISORS = {500000: 1, 250000: 2, 125000: 4}
    LISTEN = "19"                 # x 4 ms: how long it prints answers after a frame
    WORD_S = 3.0
    TRIES = 5                     # sends of a frame nobody acknowledged: a bus that has to wake up first
    HEX = re.compile(r"[0-9A-F]+")

    def __init__(self):
        self.lock = threading.RLock()
        self._news = threading.Condition()
        self._line = bytearray()
        self._words = []            # what it said since the last command, but for frames
        self._done = True           # it has typed its ">"
        self._hearing = False       # the lines are frames now
        self._frames = 0
        self._lost = None
        self._stream = self._channel = None
        self._id = self._wide = self._divisor = None

    def open(self, link):
        self._stream = link.stream("chip", self._feed, self._gone)

    def close(self):
        if self._stream is not None:
            self._stream.close()
            self._stream = None

    # -- one channel at a time -------------------------------------------------------
    def attach(self, channel, baudrate):
        if self._channel is not None:
            raise J2534Error("The body bus is open already", code=0x14)
        if baudrate not in self.DIVISORS:
            raise J2534Error("The WiCAN can't run pins 3 + 11 at this speed", code=0x19)
        with self.lock:
            self._divisor, self._id, self._wide = self.DIVISORS[baudrate], None, None
            for n in range(3, 0, -1):               # the WiCAN's own polling may hold it for a moment
                try:
                    self._say("ATE0")
                    break
                except J2534Error:
                    if n == 1:
                        raise
            for word in ("ATS0", "ATH1", "ATCAF0", "ATAT0", "ATST" + self.LISTEN):
                self._say(word)
            self._select(bool(channel.tx_flags))
        self._channel = channel

    def detach(self, channel):
        if self._channel is not channel:
            return
        self._channel = None
        with contextlib.suppress(J2534Error), self.lock:       # leave it as others expect it
            for word in ("ATCAF1", "ATCRA", "ATTP6", "VTSET_CAN " + self.SLOT):
                self._say(word)

    def _select(self, wide):
        """Put the chip on pins 3+11, for 29-bit or 11-bit ids, hearing everything."""
        self._say(f"VTSET_CAN {self.SLOT},{0x01 if wide else 0x81:02X},{self._divisor:02X},{self.TRANSCEIVER}")
        self._say("ATTP" + self.SLOT)
        none = "0" * (8 if wide else 3)
        self._say("ATCF" + none)
        self._say("ATCM" + none)
        self._wide, self._id = wide, None

    # -- lines -----------------------------------------------------------------------
    def _feed(self, chunk):
        with self._news:
            for b in chunk:
                if b == 0x3E:                        # ">"
                    self._end_line()
                    self._done, self._hearing = True, False
                    self._news.notify_all()
                elif b in b"\r\n":
                    self._end_line()
                elif b:
                    self._line.append(b)

    def _end_line(self):
        text = self._line.decode("ascii", "replace").replace(" ", "").upper()
        self._line.clear()
        if not text:
            return
        if self._hearing and self.HEX.fullmatch(text):
            digits = 3 if len(text) % 2 else 8       # an 11-bit id is three digits, a 29-bit one eight
            if digits <= len(text) <= digits + 16 and self._channel is not None:
                self._frames += 1
                self._frame(int(text[:digits], 16), bytes.fromhex(text[digits:]))
                self._news.notify_all()
            return
        self._words.append(text)

    def _frame(self, can_id, data):
        self._channel.heard(can_id, data, time.perf_counter_ns() // 1000 & 0xFFFFFFFF)

    def _gone(self, why="the connection dropped"):
        with self._news:
            self._lost = why
            self._news.notify_all()

    def _type(self, text):
        try:
            self._stream.send(text.encode("ascii"))
        except LinkError as exc:
            self._gone(str(exc))

    def _wait(self, ready, seconds):
        with self._news:
            ok = self._news.wait_for(lambda: self._lost or ready(), seconds)
        if self._lost:
            raise J2534Error(f"Lost {self.NAME[0].lower() + self.NAME[1:]}: {self._lost}")
        return ok

    def _quiet(self):
        """Stop whatever it's printing. (A return would repeat the last command.)"""
        if self._done:
            return
        self._hearing = False                        # a line cut short looks like a shorter frame
        self._type(" ")
        if not self._wait(lambda: self._done, self.WORD_S):
            self._done = True                        # it may have missed the command
            raise J2534Error(f"{self.NAME} doesn't answer. Is another app using it?")

    def _start(self, text, hearing=False):
        self._quiet()
        with self._news:
            self._words, self._frames, self._done, self._hearing = [], 0, False, hearing
            self._line.clear()
        self._type(text + "\r")

    def _say(self, word):
        """One command that is answered with OK."""
        self._start(word)
        if not self._wait(lambda: self._done, self.WORD_S):
            self._quiet()
            raise J2534Error(f"{self.NAME} doesn't answer ({word})")
        if "OK" not in self._words:
            raise J2534Error(f"{self.NAME} refused {word}: {' '.join(self._words) or 'no answer'}")

    # -- the bus ------------------------------------------------------------------------
    def send(self, can_id, data, wide):
        if not data:
            raise J2534Error("The WiCAN can't send an empty frame on pins 3 + 11", code=0x0A)
        with self.lock:
            if wide != self._wide:
                self._select(wide)
            if can_id != self._id:
                if wide:
                    self._say(f"ATCP{can_id >> 24:02X}")
                self._say(f"ATSH{can_id & 0xFFFFFF:06X}" if wide else f"ATSH{can_id:03X}")
                self._id = can_id
            for left in range(self.TRIES - 1, -1, -1):
                self._start(data.hex().upper(), hearing=True)
                self._wait(lambda: self._done or self._frames, self.WORD_S)
                said = " ".join(self._words)
                if self._frames or "NODATA" in said:
                    return                            # on the bus, answered or not
                if left and ("CANERROR" in said or "BUSBUSY" in said):
                    time.sleep(0.1)
                    continue
                break
        if "CANERROR" in said:
            raise J2534Error("Nothing on pins 3 + 11 acknowledged the frame (no body bus there, or it's asleep)",
                             code=0x09)
        raise J2534Error(f"The WiCAN couldn't send on pins 3 + 11: {said or 'no answer'}")

    def listen(self, _channel):
        """Print every frame from now on, unless it's still printing answers."""
        with self.lock:
            if self._done:
                self._start("ATMA", hearing=True)


@contextlib.contextmanager
def lent(adapter, client):
    """While this is open, everything that opens `adapter` gets this connection."""
    lib = WicanLibrary(adapter, client)
    lib.open()
    shared.lend(lib)
    try:
        yield lib
    finally:
        shared.release(lib)
