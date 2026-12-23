"""An ELM327-type adapter (Bluetooth or USB) as an ordinary J2534 adapter.

`ElmLibrary` and its channels have the same methods as J2534Library and
J2534Channel, like the WiCAN's in wican_j2534.py, so everything NoDiCE does
with a wired adapter runs over it unchanged. How much of that it's good for
is measured by elm_test.py.

These adapters take one line of text at a time and type ">" when they're
done. Three things follow from that:

* One frame per line, and the next only after the ">". So sending is slow, and
  it hears nothing between a frame that needs no answer and the next line.
  Volvo's loaders may say "wait" while they're being fed: after each frame of
  that kind it listens for a moment (`_is_loader_data`).
* What it hears goes through a small buffer (256 characters in ELM's own
  chip). When the bus is faster than Bluetooth it says BUFFER FULL and frames
  are gone. So it's told to pass on only the answers of the module that was
  asked, as soon as we know which id that module answers with.
* It only reaches pins 6+14. The better ones (OBDLink MX+ and EX, vLinker FS)
  also know the "ST" commands and reach the body bus on 3+11, but only one bus
  at a time: `_activate()` switches between them, and what the other bus says
  meanwhile isn't heard.

Words that write to the adapter's own memory (ATSP, ATPP, ATBRD ...) are never used.
"""

import contextlib
import re
import threading
import time

from .ble_http import LinkError
from .j2534 import constants as c
from .j2534.errors import J2534Error
from .protocols.d2.framing import D2_CAN_ID
from .wican_j2534 import PINS_BODY, PINS_ENGINE, BodyBus, WicanChannel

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
        self.bus.count_answers, self.bus.body_allowed = self.dll_path.count_answers, self.dll_path.body_bus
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

    body = False                  # on pins 3+11?

    def use_pins(self, pins):
        bus = self._lib.bus
        if pins != PINS_ENGINE and (pins != PINS_BODY or not bus.stn):
            raise J2534Error("This adapter only reaches pins 6 + 14 (the engine bus), not the body bus on 3 + 11",
                             code=0x13)
        if pins == PINS_BODY and not bus.body_allowed:
            raise J2534Error("The body bus is off for this adapter: nothing answered there in its test", code=0x13)
        if self._pins is None:
            self.body = pins == PINS_BODY
            bus.attach(self, self.baudrate)
            self._chip, self._pins = bus, pins

    def start_pass_filter(self, mask, pattern):
        number = super().start_pass_filter(mask, pattern)
        self._chip.widen(self)
        return number

    def write_many(self, frames, timeout=200):
        """A batch is data for the ECU: nothing answers in the middle of it.
        But an address and the question about it can go out together too."""
        self._ready()
        asks = len(frames) == 1 or len(frames) == 2 and is_address(frames[0][1]) and frames[1][1][1:2] == b"\xB4"
        for n, (can_id, payload, extended) in enumerate(frames, 1):
            self._chip.send(self, can_id, bytes(payload), bool(self.tx_flags or extended), asks and n == len(frames))

    def read_timed(self, max_msgs=64, timeout=100):
        """A look between two batches doesn't start it listening: it has done that after each frame."""
        if not timeout and self._chip is not None and self._chip.feeding and not self._heard:
            self._ready()
            return []
        return super().read_timed(max_msgs, timeout)


def wants_answer(data):
    """May this D2 frame be answered? Not a message to everybody (sleep, wake),
    nor a part of a request that goes on in the next frame."""
    return not (data[0] == 0xFF or data[0] & 0xF8 == 0x08 or data[0] & 0xC0 == 0x80)


def is_address(data):
    """Does this tell a bootloader or loader where the data that follows goes?"""
    return data[0] < 0x80 and data[1:2] == b"\x9C"


def answer_id(can_id):
    """The id an answer to this one comes back with, by the OBD2 standard; None = no rule."""
    if 0x7E0 <= can_id <= 0x7E7:
        return can_id + 8
    if can_id >> 16 == 0x18DA:
        return 0x18DA0000 | (can_id & 0xFF) << 8 | can_id >> 8 & 0xFF
    return None


class ElmBus(BodyBus):
    """The bus through the adapter's command line: pins 6+14, or 3+11 if it can."""

    NAME = "This adapter"
    PROTOCOLS = {(True, 500000): "7", (False, 500000): "6", (True, 250000): "9", (False, 250000): "8"}
    # The same for adapters with ST commands: frames as they are, no ISO 15765 rules.
    ST_PROTOCOLS = {(True, 500000, False): "32", (False, 500000, False): "31",
                    (True, 125000, True): "52", (False, 125000, True): "51"}
    TURN_S = 0.4                  # how long it listens to one bus before the other gets its turn
    WAIT = "32"                   # x 4 ms: how long it goes on listening after the last answer
    WAIT_BOOT = "FF"              # the same for a bootloader, which may have to count or erase first
    WAIT_DATA = "01"              # and after each frame of data for a loader: its "wait" comes at once
    HOLD_S = 5.0                  # how long to wait for the "go on" (_drain_flow's)
    WORD_S = 4.0
    ASIDE_S = 2.0                 # after a question, so long only its answers matter
    VOLTS_S = 10.0                # how old the battery reading may get

    def __init__(self):
        super().__init__()
        self.chip = "?"
        self.volts = None
        self.refused = set()      # words it doesn't know that we can do without
        self.stn = False          # does it know the ST commands?
        self.body_allowed = False     # did something answer on 3+11? (elm_test finds out)
        self._open = {}           # {on 3+11?: channel}. self._channel is the one it's on now
        self._ready = False       # the words that are the same for both have been said
        self._turned = 0.0
        self._asleep = set()      # buses that were told to sleep
        self.count_answers = False    # may we say how many answers to wait for? (elm_test finds out)
        self.lost_frames = 0      # times it said it couldn't keep up
        self._volts_at = 0.0
        self._ids = {}            # {module: the id it answers with}
        self._module = None       # the module a request in several frames is for
        self._asked = None        # (module, first bytes its answer may have) for the request sent last
        self._sent = None         # that request
        self._asked_at = 0.0
        self._answers = True      # ATR1
        self._waits = None        # ATST
        self.feeding = None       # the module whose loader was given an address, and gets data now
        self._hold = False        # it said "wait"
        self._left = 0            # bytes to go in a long ISO 15765 message
        self._block = [0, 0]      # and frames: until it wants to say something, sent since
        self.rehearsing = False   # send everything as if it were data for a loader (elm_test)
        self._exact = False       # short frames go out as they are
        self._filter = None
        self._got = 0             # frames heard since
        self._most = 0            # the most it got for the same request
        self._whole = False       # the answer has come in to its end

    # -- opening ------------------------------------------------------------------
    def open(self, link):
        """Find the command line and start the adapter afresh."""
        tried, patience = False, getattr(link, "ANSWER_S", self.WORD_S)
        streams = link.open_streams(self._feed, self._gone)
        for self._stream in streams:
            tried = True
            self._done = True
            try:
                for _ in range(2):                       # (a line left over from before may swallow the first)
                    self._start("ATZ")
                    if self._wait(lambda: self._done, patience) and self._words:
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
        for _ in range(2):
            if "OK" in self.ask("ATE0"):
                break
            time.sleep(0.5)                          # that was the late answer to an ATZ: let the rest come in
        else:
            self._say("ATE0")
        self._say("ATS0")
        names = {}
        for word in ("ATI", "STI", "STDI"):          # the last two: only those with ST commands
            said = " ".join(w for w in self.ask(word) if w != "OK")
            if said and "?" not in said:
                names[word] = re.sub(r"(?<=[\w+])([RV])(?=\d)", lambda m: " " + m[1].lower(),
                                     said).replace("OBDLINK", "OBDLink ")
            elif word == "STI":
                break
        self.stn = "STI" in names
        self.chip = ", ".join(names[w] for w in ("STDI", "STI") if w in names) or names.get("ATI", "?")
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

    # -- the channels -----------------------------------------------------------------
    def attach(self, channel, baudrate):
        if channel.body in self._open:
            raise J2534Error("The bus is open already", code=0x14)
        if not channel.body and (True, baudrate) not in self.PROTOCOLS or channel.body and baudrate != 125000:
            raise J2534Error("This adapter can't run at this speed", code=0x19)
        with self.lock:
            if not self._ready:
                for word in ("ATH1", "ATCAF0", "ATAT0"):
                    self._say(word)
                self._wait_for_more(self.WAIT)
                self.try_word("ATAL")
                self.try_word("ATCFC0")              # a loader's data can look like something to answer
                self.try_word("ATCSM0")              # acknowledge what it hears: when all others sleep, nobody else does
                self._ready = True
            self._activate(channel)
            self._open[channel.body] = channel
            self._asleep.discard(channel.body)

    def detach(self, channel):
        if self._open.get(channel.body) is channel:
            with self.lock:
                del self._open[channel.body]
                if self._channel is channel:
                    self._channel = None             # the next user starts it afresh

    def _activate(self, channel):
        """Go to this channel's bus."""
        if self._channel is channel:
            return
        self._quiet()
        self._channel = channel
        try:
            self._select(bool(channel.tx_flags))
        except J2534Error:
            self._channel = None
            raise
        self._turned = time.perf_counter()

    def _select(self, wide):
        ch = self._channel
        preset = self.stn and self.ST_PROTOCOLS.get((wide, ch.baudrate, ch.body))
        if ch.body:
            self._say("STP" + preset)
        elif not preset or not self.try_word("STP" + preset):
            self._say("ATTP" + self.PROTOCOLS[wide, ch.baudrate])
        self._wide, self._id, self._filter, self._whole = wide, None, None, False
        self._ids.clear()
        self._asked = None
        if self.stn:                                 # it has a second set of filters after the one we use
            self.try_word("STFAC")
            self.try_word("STFPA00,00")              # (it compares as many digits as it gets)
        self._let_through(*self._everything())

    @contextlib.contextmanager
    def rehearsal(self):
        """For the test: every frame goes out as if it were data for Volvo's
        loader. What the car says to it isn't passed on, so it doesn't count."""
        with self.lock:
            self._quiet()
            self._let_through(0, ALL_BITS)
            self.rehearsing = True
        try:
            yield
        finally:
            self.rehearsing = False
            self.widen(self._channel)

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

    def widen(self, channel):
        with self.lock:
            if self._channel is channel:
                self._let_through(*self._everything())

    def listen(self, channel):
        with self.lock:
            now = time.perf_counter()
            waiting = now - self._asked_at <= self.ASIDE_S      # for the answer to a question
            if self._channel is not channel:
                if self._channel is not None and (waiting or now - self._turned < self.TURN_S):
                    return                           # the other bus has its turn
                self._activate(channel)
            if self._done and self._everything()[1] == 0 and not waiting:
                self.widen(channel)
            super().listen(channel)

    def _wait_for_more(self, time):
        if self._waits != time:
            self._say("ATST" + time)
            self._waits = time

    def _frame(self, can_id, data):
        self._got += 1
        if self.feeding is not None and data[:2] == bytes([self.feeding, 0xA9]) and data[2:3] in (b"\0", b"\1"):
            self._hold = data[2] == 1                # "wait" and "go on": seen to in send()
            return
        if data[0] >> 4 == 3 and len(data) > 2 and self._id is not None and can_id == answer_id(self._id):
            self._block = [data[1], 0]               # flow control: so many frames, then it speaks again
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
    def _is_loader_data(self, data, d2):
        """Data for Volvo's loader (or a bootloader)? That may say "wait" after any frame."""
        return self.rehearsing or d2 and data[0] == self.feeding and 0xA8 <= data[1] <= 0xAF

    def _is_middle(self, can_id, data):
        """Part of a long message with more to follow, so nobody answers yet?"""
        kind = data[0] >> 4
        if answer_id(can_id) is None:                # VAG's TP 2.0: it says so itself
            return can_id >> 8 == 7 and kind == 2
        if kind == 1 and len(data) > 1:
            self._left = ((data[0] & 0x0F) << 8 | data[1]) - 6
        elif kind == 2:
            self._left -= 7
            self._block[1] += 1
            return self._left > 0 and self._block[0] != self._block[1]
        return False

    def send(self, channel, can_id, data, wide, alone=True):
        if not data:
            raise J2534Error("This adapter can't send an empty frame", code=0x0A)
        d2 = wide and can_id == D2_CAN_ID and len(data) == 8
        sleep = d2 and data[:2] == b"\xFF\x86"
        with self.lock:
            feeding = self._is_loader_data(data, d2)
            answered = alone and not feeding and (wants_answer(data) if d2 else not self._is_middle(can_id, data))
            if not feeding:
                self.feeding, self._hold = data[0] if d2 and answered and is_address(data) else None, False
            self._activate(channel)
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
            if (answered or feeding) != self._answers:
                self._say(f"ATR{int(answered or feeding)}")
                self._answers = answered or feeding
            text = data.hex().upper()
            if d2 and data[0] & 0xC0 == 0x80:
                self._module = data[1], data[2]
            if feeding:
                self._wait_for_more(self.WAIT_DATA)
                only = self._ids.get((self.feeding, "boot"))
                if only is not None:                 # others on the bus would keep it listening
                    self._let_through(only, ALL_BITS)
                self._asked, self._sent, self._got = None, None, 0
            elif answered:
                self._wait_for_more(self.WAIT_BOOT if d2 and data[0] < 0x80 and data[1] in BOOT_ANSWERS else self.WAIT)
                text += self._before(can_id, data, d2)
            for left in range(0 if sleep and channel.body in self._asleep else self.TRIES - 1, -1, -1):
                self._start(text, hearing=True)
                if not self._wait(lambda: self._done or answered and self._got, self.WORD_S):
                    raise J2534Error("This adapter stopped answering")
                said = " ".join(self._words)
                if self._got and (answered or data[0] == 0xFF) or not said or "NODATA" in said:
                    (self._asleep.add if sleep else self._asleep.discard)(channel.body)
                    if self._hold:
                        self._start("ATMA", hearing=True)
                        self._wait(lambda: not self._hold, self.HOLD_S)
                        self._hold = False
                    return
                if sleep and channel.body in self._asleep and "CANERROR" in said:
                    return                           # nobody is awake any more to acknowledge it
                if left and ("CANERROR" in said or "BUSBUSY" in said):
                    time.sleep(0.1)
                    continue
                break
        if "CANERROR" in said and channel.body and d2 and data[0] == 0xFF:
            if sleep:                                # nobody there to put to sleep or wake: an ECU on the
                self._asleep.add(True)               # bench. That's no reason to stop a job on the engine bus
            return
        if "CANERROR" in said:
            raise J2534Error("Nothing on the bus acknowledged the frame. Is the ignition on?", code=0x09)
        if said == "?":
            raise UnknownCommand(f"{self.NAME} can't send this frame ({text})")
        if "BUFFERFULL" not in said:
            raise J2534Error(f"This adapter couldn't send: {said}")

    def _before(self, can_id, data, d2):
        """Get ready for the answer to this request. Returns the digit to add to it."""
        self._quiet()
        again = data == self._sent
        self._most = max(self._most if again else 0, self._got)      # (one may have got lost last time)
        count = again and self._whole and self._most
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
        # The same question as before: it needn't wait for more answers than it got then.
        return f"{count:X}" if self.count_answers and 0 < count < 16 else ""
