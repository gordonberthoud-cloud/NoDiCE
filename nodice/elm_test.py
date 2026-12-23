"""What an ELM327-type OBD2 adapter is good for, measured on the car.

The adapters in elm_link.py differ a lot: a good one can do nearly what a
wired one does, a cheap one drops frames or doesn't know half of its commands.
So "Test connection" measures each one, only ever asking the engine ECU for
data, and NoDiCE then allows what it passed:

    log     Logger, fault codes, VIN and everything else in small questions
    read    reading the ECU too: a mistake is noticed and harmless
    flash   writing too: this one has to be quick as well, because an ECU that
            is half written doesn't start the car

Separately from that: does the dash answer on the body bus? Only the better
adapters get there, and only when it did does NoDiCE use that bus through them.

What wasn't measured or didn't finish counts as not passed.
"""

import statistics
import time
from collections import Counter

from .can.frame import CanFrame
from .elm_j2534 import UnknownCommand
from .j2534 import shared
from .j2534.errors import J2534Error
from .platforms import generic, p1, registry
from .protocols.d2.framing import encode_request

VERSION = 2                      # of the test: older results don't count
LEVELS = ("log", "read", "flash")

ECM, DIM = 0x7A, 0x51
TRIES = 6                        # to get a first answer out of the car
ASKS = 100                       # the question whose answers are compared
MAX_WRONG = 2                    # of those, for logging
SENDS = 60
LONG_LIST = 60                   # values in the long answer: 240 bytes, about one piece of a read
LONG_TIMES = 6
RAM = 0x7FB000                   # the ME9.0's own memory, where the Logger's channels are
LONG_ENOUGH = 8                  # frames in a row it has to take in for a read to make sense
FLASH_PER_S = 100                # frames a second: a whole flash in under an hour
FLASH_FRAMES = 0x1D0000 // 7


class NoAnswer(RuntimeError):
    """The car didn't answer: that says nothing about the adapter."""


class Stopped(Exception):
    pass


def level(result):
    """"log" | "read" | "flash" | "none", or None when it hasn't been tested."""
    if not result or result.get("version") != VERSION:
        return None
    return result.get("level", "none")


def allows(result, need):
    have = level(result)
    return have in LEVELS and LEVELS.index(have) >= LEVELS.index(need)


def describe(result):
    return ({None: "Not tested yet: press Test connection with the ignition on.",
            "none": "Tested: NoDiCE can't use this adapter.",
            "log": "Tested: logging and fault codes. No reading, no flashing.",
            "read": "Tested: logging, fault codes and reading. No flashing.",
            "flash": "Tested: logging, fault codes, reading and flashing."}[level(result)]
            + (" Reaches the dash too." if level(result) in LEVELS and result.get("body") else ""))


def lower(result, to, why):
    """The result after a job showed that the adapter can't do more than `to`."""
    out = dict(result, level=to)
    out["why"] = [why]
    return out


def read_minutes(result, nbytes, fast):
    """How long a read should take with this adapter, from the measured times."""
    ms = result.get("answer_ms", 100)
    pieces = nbytes / 256 if fast else nbytes          # Volvo's loader: one question for each byte
    return max(1, round(pieces * ms * (2.5 if fast else 1.2) / 60000))


class _Car:
    """How to put a harmless question to the car, over raw frames."""

    def __init__(self, lib, platform, pins):
        self.d2 = registry.protocol(platform) == "d2"
        if self.d2:
            self.channel, self.can = p1.open_d2_channel(lib, pins=pins)
            self.question = encode_request(ECM, [0xB9, 0xF0])[0]
        else:                                          # what every OBD2 car answers: "which values have you got?"
            self.channel, self.can = generic.open_can_channel(lib, registry.default_baud(platform), pins=pins)
            self.question = CanFrame(0x7DF, bytes.fromhex("0201000000000000"), extended=False)

    def ask(self, frame=None, timeout_ms=1000, module=ECM):
        """The frames of the answer, or [] when it didn't come in whole."""
        frame = frame or self.question
        self.can.clear_rx()
        self.can.send(frame, timeout_ms)
        sid = frame.data[2] if self.d2 else 1
        out, end = [], time.perf_counter() + timeout_ms / 1000
        while (left := end - time.perf_counter()) > 0:
            got = self.can.receive_one(int(left * 1000) + 1)
            if got is None:
                break
            data = bytes(got.data)
            if not self.d2:
                if 0x7E8 <= got.can_id <= 0x7EF and data[1:2] == b"\x41":
                    return [data]
                continue
            if not out:
                if data[0] & 0x80 and data[1:3] == bytes([module, (sid + 0x40) & 0xFF]):
                    out.append(data)
            elif data[0] & 0x80 or not data[0] & 0x40 and data[0] & 0x07 != len(out) % 8:
                return []                              # one is missing in between
            else:
                out.append(data)
            if out and out[-1][0] & 0x40:
                return out
        return []


def run(adapter, platform, pins=None, on_status=None, should_stop=None):
    """Test `adapter` on the car. Returns the result to keep (a dict).

    Raises NoAnswer when the car is silent and J2534Error when the adapter
    can't be opened: neither changes an earlier result."""
    say = on_status or (lambda m: None)
    stopping = should_stop or (lambda: False)
    result = {"version": VERSION, "level": "none", "why": []}
    lib = shared.acquire(adapter)
    try:
        result["chip"] = lib.bus.chip
        try:
            _run(lib, platform, pins, say, stopping, result)
        except (J2534Error, NoAnswer, Stopped) as exc:
            if result["level"] == "none" and (isinstance(exc, (NoAnswer, Stopped)) or lib._lost is not None):
                raise
            result["why"].append(f"The test didn't finish: {exc}")
        return result
    finally:
        shared.release(lib)


def _run(lib, platform, pins, say, stopping, result):
    bus = lib.bus
    bus.count_answers = False

    def check():
        if stopping():
            raise Stopped("you stopped it")

    say("Checking which commands the adapter knows...")
    try:
        car = _Car(lib, platform, pins)
        say("Asking the car for an answer...")
        for _ in range(TRIES):
            check()
            try:
                if car.ask():
                    break
            except UnknownCommand:
                raise
            except J2534Error:
                lib.check_link()
        else:
            raise NoAnswer("The engine ECU doesn't answer through this adapter. Turn the ignition on (engine off) "
                           "and try again.")
    except UnknownCommand as exc:
        result["why"].append(f"{exc}, which NoDiCE needs")
        return

    # The same question many times. The second half with the shortcut for a known length.
    answers, times = [], []
    for n in range(ASKS):
        check()
        if n == ASKS // 2:
            say("The same, the quick way...")
            bus.count_answers = True
        elif not n:
            say(f"Asking {ASKS} times whether the answer is always the same...")
        t = time.perf_counter()
        try:
            answers.append(tuple(car.ask()))
        except J2534Error:
            lib.check_link()
            answers.append(())
        times.append(time.perf_counter() - t)
    right = Counter(a for a in answers if a).most_common(1)
    right = right[0][0] if right else None
    wrong = [a != right for a in answers]
    half = ASKS // 2
    if sum(wrong[half:]) > sum(wrong[:half]) + 1:       # the shortcut isn't for this one
        bus.count_answers = False
        wrong, times = wrong[:half] * 2, times[:half]
    else:
        times = times[half:]
    result.update(count=bus.count_answers, wrong=sum(wrong), asked=ASKS,
                  answer_ms=round(statistics.median(times) * 1000, 1))
    if result["wrong"] > MAX_WRONG:
        result["why"].append(f"{result['wrong']} of {ASKS} answers were lost or damaged")
        return
    result["level"] = "log"
    if not car.d2:
        result["why"].append("Reading and flashing: that can only be measured on a P1 so far")
        return

    if bus.stn:
        say("Asking the dash on the body bus...")
        result["body"] = _body_answers(lib, car, check)

    # From here on: is it good for more than logging?
    say("Checking how much it can take in at once...")
    check()
    longest, whole = _long_answers(car, check)
    result.update(longest=longest, whole=whole, buffer_full=bus.lost_frames)
    say("Checking how fast it can send...")
    result["sends"] = _send_speed(car, check)
    if not car.ask() and not car.ask():
        result["why"].append("The ECU stopped answering after many frames in a row")
        return

    if result["wrong"]:
        result["why"].append(f"Reading: {result['wrong']} of {ASKS} answers were lost or damaged")
    if not whole:
        result["why"].append("Reading: it loses part of an answer that is longer than its memory")
    elif longest < LONG_ENOUGH:
        result["why"].append("Reading: the ECU gave no answer long enough to measure this")
    if "ATCSM0" in bus.refused:
        result["why"].append("Reading: it can't confirm what it hears, which the ECU needs once the car is asleep")
    if result["why"]:
        return
    result["level"] = "read"

    minutes = round(FLASH_FRAMES / max(result["sends"], 0.1) / 60)
    if result["sends"] < FLASH_PER_S:
        long = f"{minutes / 60:.1f} hours" if minutes >= 90 else f"{minutes} minutes"
        result["why"].append(f"Flashing: it sends {result['sends']:.0f} frames a second, so a whole flash would take "
                             f"about {long}, and the car doesn't start until it's finished")
        return
    result["level"] = "flash"


def _body_answers(lib, car, check):
    """Does the dash answer on pins 3+11?"""
    frame, engine, answers = encode_request(DIM, [0xB9, 0xF0])[0], car.can, False
    lib.bus.body_allowed = True
    try:
        for everything in (False, True):             # (we only guess which id it answers with)
            channel, car.can = p1.open_ms_channel(lib, pass_all=everything)
            try:
                for _ in range(2):
                    check()
                    answers = answers or bool(car.ask(frame, module=DIM))
            finally:
                channel.disconnect()
    except J2534Error:
        lib.check_link()
    finally:
        car.can, lib.bus.body_allowed = engine, answers
    return answers


def _long_answers(car, check):
    """Have the ECU answer with a long list of its memory, as the Logger does.
    Returns (frames in the longest answer, did they all come in whole?)."""
    def tell(sid, *rest):
        return car.ask(encode_request(ECM, [sid], bytes(rest))[0])

    listed = 0
    if not tell(0xAA, 0x00):
        return 0, True
    try:
        for n in range(LONG_LIST):
            check()
            if not tell(0xAA, 0x50, *(RAM + 4 * n).to_bytes(3, "big"), 4):
                break                                  # that's all this ECU takes
            listed += 1
        want = (4 + 4 * listed + 6) // 7
        ask = encode_request(ECM, [0xA6, 0xF0, 0x00], [0x01])[0]
        got = []
        for _ in range(LONG_TIMES if listed else 0):
            check()
            got.append(len(car.ask(ask)))
        return want if listed else 0, all(n >= want for n in got)
    finally:
        tell(0xAA, 0x00)


def _send_speed(car, check):
    """Frames a second when nothing has to be answered in between."""
    check()
    frame = car.question
    start = time.perf_counter()
    for _ in range(SENDS // 10):
        check()
        car.can.send_many([frame] * 10)
    return round(SENDS / (time.perf_counter() - start), 1)


def report(result):
    """The lines for the Messages."""
    out = [f"  Adapter:    {result.get('chip', '?')}"]
    if "answer_ms" in result:
        out.append(f"  Answers:    {result['asked'] - result['wrong']} of {result['asked']} right, "
                   f"{result['answer_ms']:.0f} ms each (up to {1000 / max(result['answer_ms'], 1):.0f} a second)")
    if "longest" in result:
        out.append(f"  In a row:   {result['longest']} frames" + ("" if result["whole"] else ", but not all came in"))
    if "sends" in result:
        out.append(f"  Sending:    {result['sends']:.0f} frames a second")
    for need, text in (("log", "Logging, fault codes, VIN"), ("read", "Reading the ECU"), ("flash", "Flashing")):
        out.append(f"  {'YES' if allows(result, need) else 'NO ':3}  {text}")
    if "body" in result:
        out.append(f"  {'YES' if result['body'] else 'NO ':3}  Dash clock and other body modules"
                   + ("" if result["body"] else " (the dash didn't answer)"))
    out += [f"  Why: {why}." for why in result.get("why", ())]
    return out


