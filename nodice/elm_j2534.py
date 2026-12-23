"""An ELM327-type Bluetooth adapter as an ordinary J2534 adapter.

`ElmLibrary` and its channels have the same methods as J2534Library and
J2534Channel, like the WiCAN's in wican_j2534.py, so everything NoDiCE does
with a wired adapter runs over it unchanged. How much of that it's good for
is measured by elm_test.py.

These adapters take one line of text at a time and type ">" when they're
done. Three things follow from that:

* One frame per line, and the next only after the ">". So sending is slow, and
  it hears nothing between a frame that needs no answer and the next line.
* What it hears goes through a small buffer (256 characters in ELM's own
  chip). When the bus is faster than Bluetooth it says BUFFER FULL and frames
  are gone. So it's told to pass on only the answers of the module that was
  asked, as soon as we know which id that module answers with.
* It only reaches pins 6+14.

Words that write to the adapter's own memory (ATSP, ATPP, ATBRD ...) are never used.
"""

import threading
import time

from .ble_http import LinkError
from .j2534 import constants as c
from .j2534.errors import J2534Error
from .protocols.d2.framing import D2_CAN_ID
from .wican_j2534 import PINS_ENGINE, BodyBus, WicanChannel

ALL_BITS = 0x1FFFFFFF
# How the bootloaders answer: {command: first byte of the answer}. NoDiCE's loader adds 0x40.
BOOT_ANSWERS = {0xC0: 0xC6, 0x9C: 0x9C, 0xA0: 0xA0, 0xB4: 0xB1, 0xF8: 0xF9, 0xBC: 0xBC}


class UnknownCommand(J2534Error):
    """The adapter doesn't know a command that NoDiCE can't do without."""


class ElmLibrary:
    """One adapter, opened."""

    NAME = "This adapter"

    def __init__(self, adapter):
        self.dll_path = adapter            # what j2534.shared knows an open adapter by
        self.device_id = None
        self.lock = threading.RLock()
        self._link = self.bus = None

    # -- opening ----------------------------------------------------------------
    def load(self):
        return self

    def open(self):
        name = self.dll_path.label
        self.bus = ElmBus()
        self.bus.count_answers = self.dll_path.count_answers
        try:
            self._link = self.dll_path.open()
            self.bus.open(self._link)
        except J2534Error:
            self.close()
            raise
        except Exception as exc:  # noqa: BLE001 - shown like any adapter that won't open
            self.close()
            raise J2534Error(f"Couldn't connect to {name}: {exc}") from exc
        self.device_id = 1
        return self.device_id

    def close(self):
        self.device_id = None
        if self.bus is not None:
            self.bus.close()
        if self._link is not None:
            self._link.close()
            self._link = None

    @property
    def _lost(self):
        return self.bus._lost

    def check_link(self):
        if self._lost is not None:
            raise J2534Error(f"Lost the adapter: {self._lost}")

    def renew(self):
        """(Only the WiCAN has to be kept awake.)"""

    # -- info ---------------------------------------------------------------------
    def read_vbatt(self):
        """The last reading: asking now could cut off an answer it's passing on."""
        if self.bus.volts is None:
            raise J2534Error("This adapter doesn't tell the battery voltage")
        return self.bus.volts

    def read_version(self):
        return self.bus.chip, "part of NoDiCE", "04.04"

    def last_error(self):
        return None

    # -- channels -------------------------------------------------------------------
    def connect(self, protocol_id, flags, baudrate):
        if protocol_id not in (c.CAN, c.CAN_PS):
            raise J2534Error("This adapter can't do this", code=0x03)
        if flags & c.PHYSICAL_CHANNEL:
            raise J2534Error("This adapter can't do this", code=0x06)
        ch = ElmChannel(self, protocol_id, flags, baudrate)
        if protocol_id == c.CAN:
            ch.use_pins(PINS_ENGINE)
        return ch

    def __enter__(self):
        if self.device_id is None:
            self.open()
        return self

    def __exit__(self, *exc):
        self.close()


class ElmChannel(WicanChannel):

    def use_pins(self, pins):
        if pins != PINS_ENGINE:
            raise J2534Error("This adapter only reaches pins 6 + 14 (the engine bus), not the body bus on 3 + 11",
                             code=0x13)
        if self._pins is None:
            self._lib.bus.attach(self, self.baudrate)
            self._chip, self._pins = self._lib.bus, pins

    def start_pass_filter(self, mask, pattern):
        number = super().start_pass_filter(mask, pattern)
        self._chip.widen()
        return number

    def write_many(self, frames, timeout=200):
        """A batch is data for the ECU: nothing answers in the middle of it."""
        self._ready()
        for can_id, payload, extended in frames:
            self._chip.send(can_id, bytes(payload), bool(self.tx_flags or extended), len(frames) == 1)


def wants_answer(data):
    """May this D2 frame be answered? Not a message to everybody (sleep, wake),
    nor a part of a request that goes on in the next frame."""
    return not (data[0] == 0xFF or data[0] & 0xF8 == 0x08 or data[0] & 0xC0 == 0x80)


def answer_id(can_id):
    """The id an answer to this one comes back with, by the OBD2 standard; None = no rule."""
    if 0x7E0 <= can_id <= 0x7E7:
        return can_id + 8
    if can_id >> 16 == 0x18DA:
        return 0x18DA0000 | (can_id & 0xFF) << 8 | can_id >> 8 & 0xFF
    return None


class ElmBus(BodyBus):
    """Pins 6+14, through the adapter's command line."""

    NAME = "This adapter"
    PROTOCOLS = {(True, 500000): "7", (False, 500000): "6", (True, 250000): "9", (False, 250000): "8"}
    WAIT = "32"                   # x 4 ms: how long it goes on listening after the last answer
    WORD_S = 4.0
    ASIDE_S = 2.0                 # after a question, so long only its answers matter
    VOLTS_S = 10.0                # how old the battery reading may get

    def __init__(self):
        super().__init__()
        self.chip = "?"
        self.volts = None
        self.refused = set()      # words it doesn't know that we can do without
        self.count_answers = False    # may we say how many answers to wait for? (elm_test finds out)
        self.lost_frames = 0      # times it said it couldn't keep up
        self._volts_at = 0.0
        self._ids = {}            # {module: the id it answers with}
        self._module = None       # the module a request in several frames is for
        self._asked = None        # (module, first bytes its answer may have) for the request sent last
        self._sent = None         # that request
        self._asked_at = 0.0
        self._answers = True      # ATR1
        self._exact = False       # short frames go out as they are
        self._filter = None
        self._got = 0             # frames heard since
        self._whole = False       # the answer has come in to its end

    # -- opening ------------------------------------------------------------------
    def open(self, link):
        """Find the command line and start the adapter afresh."""
        tried = False
        streams = link.open_streams(self._feed, self._gone)
        for self._stream in streams:
            tried = True
            self._done = True
            try:
                for _ in range(2):                       # (a line left over from before may swallow the first)
                    self._start("ATZ")
                    if self._wait(lambda: self._done, self.WORD_S) and self._words:
                        break
                if self._words:
                    break
            except J2534Error:
                if self._lost:
                    raise
        else:
            self._stream = None
            why = getattr(link, "refused", None)
            raise LinkError("it doesn't answer like an OBD2 adapter" + ("" if tried or not why else f" ({why})"))
        self._streams = streams                      # (letting go of it would close the stream)
        self._say("ATE0")
        self._say("ATS0")
        for word in ("ATI", "STI"):                  # STI: the better name an OBDLink chip has
            said = " ".join(w for w in self.ask(word) if w != "OK")
            if said and "?" not in said:
                self.chip = said.replace("ELM327V", "ELM327 v")
        self._measure()

    def ask(self, word):
        """What it says to this word."""
        with self.lock:
            self._start(word)
            if not self._wait(lambda: self._done, self.WORD_S):
                raise J2534Error(f"{self.NAME} doesn't answer ({word})")
            return list(self._words)

    def _say(self, word):
        if "OK" in self.ask(word):
            return
        if "?" in self._words:
            raise UnknownCommand(f"{self.NAME} doesn't know the command {word}")
        raise J2534Error(f"{self.NAME} refused {word}: {' '.join(self._words) or 'no answer'}")

    def try_word(self, word):
        """A word it may not know."""
        ok = "OK" in self.ask(word)
        if not ok:
            self.refused.add(word)
        return ok

    def _measure(self):
        said = "".join(self.ask("ATRV")).rstrip("V")
        try:
            self.volts = float(said) or None
        except ValueError:
            self.volts = None
        self._volts_at = time.perf_counter()

    # -- one channel at a time -------------------------------------------------------
    def attach(self, channel, baudrate):
        if self._channel is not None:
            raise J2534Error("The bus is open already", code=0x14)
        if (True, baudrate) not in self.PROTOCOLS:
            raise J2534Error("This adapter can't run at this speed", code=0x19)
        with self.lock:
            self._baud = baudrate
            for word in ("ATH1", "ATCAF0", "ATAT0", "ATST" + self.WAIT):
                self._say(word)
            self.try_word("ATAL")
            self.try_word("ATCSM0")                  # acknowledge what it hears: with everything else asleep
            self._channel = channel                  # nobody else does
            try:
                self._select(bool(channel.tx_flags))
            except J2534Error:
                self._channel = None
                raise

    def detach(self, channel):
        if self._channel is channel:
            with self.lock:
                self._channel = None                 # the next user starts it afresh

    def _select(self, wide):
        self._say("ATTP" + self.PROTOCOLS[wide, self._baud])
        self._wide, self._id, self._filter, self._whole = wide, None, None, False
        self._ids.clear()
        self._asked = None
        self._let_through(*self._everything())

    # -- which frames it passes on -----------------------------------------------------
    def _everything(self):
        """(id, mask) that lets through what the channel asked for."""
        filters = self._channel._filters
        if not filters:
            return 0, 0
        first, mask = filters[0][1], ALL_BITS
        for m, pattern in filters:
            mask &= m & ~(pattern ^ first)
        return first & mask, mask

    def _let_through(self, can_id, mask):
        if (can_id, mask) == self._filter:
            return
        digits = 8 if self._wide else 3
        limit = ALL_BITS if self._wide else 0x7FF
        self._say(f"ATCF{can_id & limit:0{digits}X}")
        self._say(f"ATCM{mask & limit:0{digits}X}")
        self._filter = can_id, mask

    def widen(self):
        with self.lock:
            self._let_through(*self._everything())

    def listen(self):
        with self.lock:
            if self._done and self._everything()[1] == 0 and time.perf_counter() - self._asked_at > self.ASIDE_S:
                self.widen()
            super().listen()

    def _frame(self, can_id, data):
        self._got += 1
        if self._asked is not None and any(data.startswith(b) for b in self._asked[1]):
            self._ids[self._asked[0]] = can_id
        if can_id == self._ids.get(self._asked and self._asked[0]):
            self._whole = bool(data[0] & 0x40)
        super()._frame(can_id, data)

    def _expect(self, data):
        """Pass on only the answers of the module this D2 frame is for."""
        if data[0] & 0xF8 == 0x48 and self._module is not None:
            module, sid = self._module                                 # the end of a longer request
        elif data[0] & 0x80:
            module, sid = data[1], data[2]
        else:                                                          # for a bootloader or loader
            self._asked = (data[0], "boot"), [bytes([data[0], BOOT_ANSWERS.get(data[1], (data[1] + 0x40) & 0xFF)])]
            return
        starts = [bytes([p, module, (sid + 0x40) & 0xFF]) for p in range(0x88, 0x100)]
        self._asked = (module, "d2"), starts + [bytes([p, module, 0x7F]) for p in range(0x88, 0x100)]

    def _end_line(self):
        hearing = self._hearing
        before = len(self._words)
        super()._end_line()
        if hearing and any("BUFFERFULL" in w or "ERROR" in w for w in self._words[before:]):
            self.lost_frames += 1

    # -- the bus ------------------------------------------------------------------------
    def send(self, can_id, data, wide, alone=True):
        if not data:
            raise J2534Error("This adapter can't send an empty frame", code=0x0A)
        d2 = wide and can_id == D2_CAN_ID and len(data) == 8
        answered = alone and (not d2 or wants_answer(data))
        with self.lock:
            if wide != self._wide:
                self._select(wide)
            if time.perf_counter() - self._volts_at > self.VOLTS_S:
                self._measure()
            if can_id != self._id:
                if wide:
                    self._say(f"ATCP{can_id >> 24:02X}")
                self._say(f"ATSH{can_id & 0xFFFFFF:06X}" if wide else f"ATSH{can_id:03X}")
                self._id = can_id
            if len(data) < 8 and not self._exact:
                self._say("ATV1")
                self._exact = True
            if answered != self._answers:
                self._say(f"ATR{int(answered)}")
                self._answers = answered
            text = data.hex().upper()
            if d2 and data[0] & 0xC0 == 0x80:
                self._module = data[1], data[2]
            if answered:
                text += self._before(can_id, data, d2)
            for left in range(self.TRIES - 1, -1, -1):
                self._start(text, hearing=True)
                if not self._wait(lambda: self._done or answered and self._got, self.WORD_S):
                    raise J2534Error("This adapter stopped answering")
                said = " ".join(self._words)
                if self._got or not said or "NODATA" in said:
                    return
                if left and ("CANERROR" in said or "BUSBUSY" in said):
                    time.sleep(0.1)
                    continue
                break
        if "CANERROR" in said:
            raise J2534Error("Nothing on the bus acknowledged the frame. Is the ignition on?", code=0x09)
        if said == "?":
            raise UnknownCommand(f"{self.NAME} can't send this frame ({text})")
        if "BUFFERFULL" not in said:
            raise J2534Error(f"This adapter couldn't send: {said}")

    def _before(self, can_id, data, d2):
        """Get ready for the answer to this request. Returns the digit to add to it."""
        self._quiet()
        before = (self._sent, self._got) if self._whole else (None, 0)
        if self._asked is not None and not self._got:
            self._ids.pop(self._asked[0], None)      # silence: perhaps we listened for the wrong id
        self._asked, self._module = None, self._module if data[0] & 0xF8 == 0x48 else None
        only = answer_id(can_id)
        if d2:
            self._expect(data)
            if self._everything()[1]:                # (somebody who asked for every frame gets them all)
                only = self._ids.get(self._asked[0])
        self._let_through(*(self._everything() if only is None else (only, ALL_BITS)))
        self._sent, self._got, self._whole, self._asked_at = data, 0, False, time.perf_counter()
        # The same question as before: it needn't wait for more answers than last time.
        return f"{before[1]:X}" if self.count_answers and before[0] == data and before[1] < 16 else ""
