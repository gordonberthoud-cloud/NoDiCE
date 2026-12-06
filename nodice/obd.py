"""Standard OBD-II diagnostics (SAE J1979 over ISO 15765-4 CAN) for the DTC tab.

The P1 ME9.0 is an OBD-II engine ECU: besides Volvo's own D2 protocol it
answers the standard emissions requests over ISO 15765-4 CAN on the HS bus
at 500 kbit/s. NoDiCE tries 11-bit addressing first (0x7E0/0x7E8/0x7DF) and,
if nothing answers, 29-bit normal-fixed addressing (0x18DA10F1/0x18DAF1xx/
0x18DB33F1) -- most Volvo P1 cars reply only on 29-bit.

That gives NoDiCE, with standard and well documented services:
    mode 01 PID 01   readiness (MIL, number of codes, monitor status)
    mode 02          freeze frame (the snapshot taken when a code set)
    mode 03 / 07 / 0A stored / pending / permanent codes
    mode 04          clear codes (also resets readiness monitors)

A tiny ISO-TP (ISO 15765-2) layer is written here on top of a raw CAN
channel: single frames out, single or multi-frame replies in (with a flow
control frame), which is all J1979 needs.

Code titles and descriptions come from OBDex (CC0 public-domain data,
https://github.com/foerbsnavi/OBDex), bundled as nodice/data/obd_dtc.json.gz.
"""

import gzip
import json
import os
import time

from . import j2534
from .can.frame import CanFrame
from .j2534 import constants as c
from .platforms import p1

# 11-bit (ISO 15765-4, "normal" addressing)
REQ_ID = 0x7E0       # engine ECU, physical request
RESP_ID = 0x7E8      # engine ECU reply
FUNC_ID = 0x7DF      # functional (everyone) request; replies on 0x7E8-0x7EF

# 29-bit (ISO 15765-4, "normal fixed" addressing, 0x18DA<TA><SA>). Many Volvo P1
# cars answer legislated OBD-II only here, not on 11-bit. The engine ECU is
# target 0x10; the tester is 0xF1. Replies come back as 0x18DAF1<source>.
EXT_REQ = 0x18DA10F1   # tester -> engine ECU (physical)
EXT_RESP = 0x18DAF110  # engine ECU -> tester
EXT_FUNC = 0x18DB33F1  # tester -> everyone (functional)
EXT_RESP_MASK = 0x1FFFFF00
EXT_RESP_PATTERN = 0x18DAF100   # any ...F1<source> reply addressed to the tester

# ---------------------------------------------------------------------------
# Code text
# ---------------------------------------------------------------------------

_DB = None
DB_PATH = os.path.join(os.path.dirname(__file__), "data", "obd_dtc.json.gz")


def _db():
    global _DB
    if _DB is None:
        try:
            with gzip.open(DB_PATH, "rb") as fh:
                _DB = json.loads(fh.read().decode("utf-8"))
        except (OSError, ValueError):
            _DB = {}
    return _DB


def describe(code):
    """(title, description, likely causes) for a code like 'P0420'."""
    entry = _db().get(code)
    if entry:
        return entry[0], entry[1], list(entry[2])
    if code[1:2] in ("1", "3"):
        return ("Manufacturer-specific code",
                "This code is defined by Volvo/Bosch, not by the OBD-II standard, so there is no "
                "generic text for it.", [])
    return ("Unknown code", "", [])


def decode_dtc(b1, b2):
    """Two bytes -> 'P0420' (SAE J2012 packing)."""
    letter = "PCBU"[(b1 >> 6) & 3]
    return f"{letter}{(b1 >> 4) & 3}{b1 & 0xF:X}{b2 >> 4:X}{b2 & 0xF:X}"


# ---------------------------------------------------------------------------
# ISO-TP over a raw CAN channel
# ---------------------------------------------------------------------------

class ObdError(RuntimeError):
    pass


NRC = {0x11: "service not supported", 0x12: "not supported / bad format", 0x22: "conditions not correct",
       0x31: "request out of range", 0x78: "busy, answer pending"}


class ObdConnection:
    """Opens the adapter with a CAN channel for standard OBD-II.

    `extended=False` uses 11-bit addressing (0x7E0/0x7E8/0x7DF); `extended=True`
    uses 29-bit normal-fixed addressing (0x18DA10F1/0x18DAF1xx/0x18DB33F1),
    which is how most Volvo P1 cars actually answer legislated OBD-II."""

    def __init__(self, device, pins=p1.PINS_DEFAULT, baudrate=None, extended=False):
        self.device, self.pins = device, pins
        self.baud = int(baudrate or p1.BAUDRATE)
        self.extended = bool(extended)
        self._lib = self._ch = None
        if self.extended:
            self.tx_id = EXT_REQ
            self.func_id = EXT_FUNC
            self.reply_id = EXT_RESP
        else:
            self.tx_id = REQ_ID
            self.func_id = FUNC_ID
            self.reply_id = RESP_ID
        self.answered = False

    def __enter__(self):
        self._lib = j2534.shared.acquire(self.device.function_library)
        # The 29-bit flag must be set at connect so it carries onto both sends
        # and the receive filter (same as the proven D2 channel setup).
        connect_flags = c.CAN_29BIT_ID if self.extended else 0
        try:
            if self.pins is None:
                ch = self._lib.connect(c.CAN, connect_flags, self.baud)
            else:
                ch = self._lib.connect(c.CAN_PS, connect_flags, self.baud)
                ch.set_config([(c.J1962_PINS, self.pins)])
            ch.set_config([(c.DATA_RATE, self.baud), (c.LOOPBACK, 0),
                           (c.BIT_SAMPLE_POINT, p1.sample_point_for(self.baud))])
            if self.extended:
                # Any 0x18DAF1<source> reply addressed to the tester (0xF1).
                ch.start_pass_filter(
                    [(EXT_RESP_MASK >> 24) & 0xFF, (EXT_RESP_MASK >> 16) & 0xFF,
                     (EXT_RESP_MASK >> 8) & 0xFF, EXT_RESP_MASK & 0xFF],
                    [(EXT_RESP_PATTERN >> 24) & 0xFF, (EXT_RESP_PATTERN >> 16) & 0xFF,
                     (EXT_RESP_PATTERN >> 8) & 0xFF, EXT_RESP_PATTERN & 0xFF])
            else:
                # Replies from any emissions ECU (0x7E8-0x7EF), not just 0x7E8.
                ch.start_pass_filter([0x00, 0x00, 0x07, 0xF8], [0x00, 0x00, RESP_ID >> 8, RESP_ID & 0xFF])
            ch.clear_rx_buffer()
            self._ch = ch
        except BaseException:
            j2534.shared.release(self._lib)
            self._lib = None
            raise
        return self

    def __exit__(self, *exc):
        try:
            if self._ch is not None:
                try:
                    self._ch.disconnect()
                except Exception:  # noqa: BLE001
                    pass
        finally:
            if self._lib is not None:
                j2534.shared.release(self._lib)
                self._lib = None

    # -- raw frames --------------------------------------------------------------
    def _send(self, can_id, data):
        self._ch.write(can_id, bytes(data).ljust(8, b"\x00"), extended=self.extended, timeout=200)

    def _accepts(self, can_id):
        if self.extended:
            return (can_id & EXT_RESP_MASK) == EXT_RESP_PATTERN
        return 0x7E8 <= (can_id & 0x7FF) <= 0x7EF

    def _fc_target(self, reply_id):
        """Where this reply's flow-control frame goes (tester -> that ECU)."""
        if self.extended:
            # reply 0x18DAF1<source> -> request 0x18DA<source>F1
            return 0x18DA0000 | ((reply_id & 0xFF) << 8) | 0xF1
        return (reply_id & 0x7FF) - 8

    def _recv(self, deadline):
        while time.monotonic() < deadline:
            for can_id, payload in self._ch.read(max_msgs=1, timeout=50):
                if self._accepts(can_id) and payload:
                    self.reply_id = can_id if self.extended else (can_id & 0x7FF)
                    return bytes(payload)
        return None

    def request(self, payload, timeout=1.0):
        """Send one J1979 request and return the reply payload. If the very
        first request gets no answer on the physical address, it is asked once
        more functionally (everyone) before giving up."""
        try:
            data = self._request(payload, timeout)
        except ObdError as exc:
            if self.answered or self.tx_id == self.func_id or "no answer" not in str(exc):
                raise
            phys = self.tx_id
            self.tx_id = self.func_id
            try:
                data = self._request(payload, timeout)
            except ObdError:
                self.tx_id = phys
                raise ObdError(NO_OBD) from None
        self.answered = True
        return data

    def _request(self, payload, timeout):
        payload = bytes(payload)
        self._ch.clear_rx_buffer()
        self._send(self.tx_id, bytes([len(payload)]) + payload)
        deadline = time.monotonic() + timeout
        while True:
            f = self._recv(deadline)
            if f is None:
                raise ObdError("no answer from the engine ECU (is the ignition on?)")
            kind = f[0] >> 4
            if kind == 0:                                  # single frame
                data = f[1:1 + (f[0] & 0xF)]
            elif kind == 1:                                # first frame: ask for the rest
                total = ((f[0] & 0xF) << 8) | f[1]
                data = bytearray(f[2:8])
                self._send(self._fc_target(self.reply_id), b"\x30\x00\x00")   # flow control to whoever answered
                seq = 1
                while len(data) < total:
                    cf = self._recv(time.monotonic() + timeout)
                    if cf is None:
                        raise ObdError("the reply stopped part-way")
                    if cf[0] >> 4 != 2:
                        continue
                    if cf[0] & 0xF != seq & 0xF:
                        raise ObdError("reply frames out of order")
                    data += cf[1:8]
                    seq += 1
                data = bytes(data[:total])
            else:
                continue
            if data and data[0] == 0x7F:
                code = data[2] if len(data) > 2 else 0
                if code == 0x78:
                    deadline = time.monotonic() + 5.0
                    continue
                raise ObdError(f"the ECU refused: {NRC.get(code, f'code 0x{code:02X}')}")
            if not data or data[0] != (payload[0] + 0x40):
                continue
            return data


# ---------------------------------------------------------------------------
# J1979 services
# ---------------------------------------------------------------------------

def parse_dtcs(data):
    """Mode 03/07/0A reply -> list of codes. CAN replies carry a count byte."""
    body = data[1:]
    if len(body) % 2 == 1:
        body = body[1:]                     # count byte (ISO 15765-4)
    codes = []
    for i in range(0, len(body) - 1, 2):
        if body[i] or body[i + 1]:
            codes.append(decode_dtc(body[i], body[i + 1]))
    return codes


# Readiness monitors, mode 01 PID 01 (spark-ignition engines).
CONTINUOUS = [(0, "Misfire"), (1, "Fuel system"), (2, "Components")]
SPARK_MONITORS = [(0, "Catalyst"), (1, "Heated catalyst"), (2, "Evaporative system"),
                  (3, "Secondary air"), (4, "A/C refrigerant"), (5, "Oxygen sensor"),
                  (6, "Oxygen sensor heater"), (7, "EGR system")]


def parse_readiness(data):
    """Mode 01 PID 01 reply -> {'mil', 'count', 'diesel', 'monitors': [(name, supported, ready)]}."""
    a, b, cc, d = data[2], data[3], data[4], data[5]
    mons = []
    for bit, name in CONTINUOUS:
        sup = bool(b & (1 << bit))
        mons.append((name, sup, sup and not (b & (1 << (bit + 4)))))
    diesel = bool(b & 0x08)
    if not diesel:
        for bit, name in SPARK_MONITORS:
            sup = bool(cc & (1 << bit))
            mons.append((name, sup, sup and not (d & (1 << bit))))
    return {"mil": bool(a & 0x80), "count": a & 0x7F, "diesel": diesel, "monitors": mons}


FUEL_STATUS = {1: "open loop (warming up)", 2: "closed loop", 4: "open loop (driving: power or decel)",
               8: "open loop (fault)", 16: "closed loop, a sensor has a fault"}

# Freeze-frame / live PIDs NoDiCE shows: pid -> (name, unit, decode(bytes))
PIDS = {
    0x03: ("Fuel system status", "", lambda v: FUEL_STATUS.get(v[0], f"0x{v[0]:02X}")),
    0x04: ("Engine load", "%", lambda v: round(v[0] * 100 / 255, 1)),
    0x05: ("Coolant temperature", "°C", lambda v: v[0] - 40),
    0x06: ("Short term fuel trim (bank 1)", "%", lambda v: round((v[0] - 128) * 100 / 128, 1)),
    0x07: ("Long term fuel trim (bank 1)", "%", lambda v: round((v[0] - 128) * 100 / 128, 1)),
    0x0B: ("Intake manifold pressure", "kPa", lambda v: v[0]),
    0x0C: ("Engine speed", "rpm", lambda v: round(((v[0] << 8) | v[1]) / 4)),
    0x0D: ("Vehicle speed", "km/h", lambda v: v[0]),
    0x0E: ("Ignition timing advance", "° before TDC", lambda v: v[0] / 2 - 64),
    0x0F: ("Intake air temperature", "°C", lambda v: v[0] - 40),
    0x10: ("Air flow (MAF)", "g/s", lambda v: round(((v[0] << 8) | v[1]) / 100, 2)),
    0x11: ("Throttle position", "%", lambda v: round(v[0] * 100 / 255, 1)),
    0x1F: ("Time since engine start", "s", lambda v: (v[0] << 8) | v[1]),
    0x21: ("Distance with MIL on", "km", lambda v: (v[0] << 8) | v[1]),
    0x2F: ("Fuel level", "%", lambda v: round(v[0] * 100 / 255, 1)),
    0x33: ("Barometric pressure", "kPa", lambda v: v[0]),
    0x42: ("Control module voltage", "V", lambda v: round(((v[0] << 8) | v[1]) / 1000, 2)),
    0x46: ("Ambient air temperature", "°C", lambda v: v[0] - 40),
}
PID_LEN = {0x03: 2, 0x0C: 2, 0x10: 2, 0x1F: 2, 0x21: 2, 0x42: 2}


def supported_pids(conn, mode, frame=None):
    """PIDs 0x01-0x60 the ECU says it supports in this mode."""
    out = set()
    for base in (0x00, 0x20, 0x40):
        req = [mode, base] + ([frame] if frame is not None else [])
        try:
            data = conn.request(req)
        except ObdError:
            break
        off = 2 + (1 if frame is not None else 0)
        bits = int.from_bytes(data[off:off + 4], "big")
        for i in range(32):
            if bits & (1 << (31 - i)):
                out.add(base + i + 1)
        if not bits & 1:
            break
    return out


NO_OBD = ("no ECU answered standard OBD-II (500k CAN; tried 11-bit 0x7E0/0x7DF and "
          "29-bit 0x18DA10F1/0x18DB33F1). The Volvo code list below doesn't need it")

# Which addressing width answered last time: None = not known yet, False = 11-bit,
# True = 29-bit. Most Volvo P1 cars answer only on 29-bit, so once we've seen that
# the next Read/Clear tries it first and skips the dead 11-bit pass (which costs a
# channel open plus a timeout -- a few seconds -- every time otherwise).
_LAST_EXT = None


def _probe_order():
    """The widths to try, the one that worked last time first (11-bit first
    until we know, matching the old behaviour)."""
    return (True, False) if _LAST_EXT is True else (False, True)


def _remember(extended):
    global _LAST_EXT
    _LAST_EXT = bool(extended)


def read_all(device, pins=p1.PINS_DEFAULT, on_status=None):
    """Everything the DTC tab shows. Tries the width that answered last time
    first (11-bit until we know); if nothing answers, tries the other."""
    say = on_status or (lambda m: None)
    order = _probe_order()
    res = None
    for i, extended in enumerate(order):
        res = _read_all_on(device, pins, say, extended=extended)
        if res.get("obd_error") != NO_OBD:
            _remember(extended)
            res["can_bits"] = 29 if extended else 11
            return res
        if i == 0 and len(order) > 1:
            nxt = order[1]
            say(f"No {'29' if extended else '11'}-bit answer; trying "
                f"{'29' if nxt else '11'}-bit OBD-II...")
    return res


def _read_all_on(device, pins, say, extended):
    """One read pass on one addressing width. Each part fails on its own."""
    res = {}
    with ObdConnection(device, pins, extended=extended) as conn:
        say("Reading readiness and the check-engine light...")
        try:
            res["readiness"] = parse_readiness(conn.request([0x01, 0x01]))
        except ObdError as exc:
            res["readiness_error"] = str(exc)
            if str(exc) == NO_OBD:
                # Nothing answers OBD-II at all: don't wait through every request.
                res["obd_error"] = NO_OBD
                say("DTC read finished.")
                return res
        # Permanent codes (mode 0A) often aren't supported (the P1 ME9 doesn't):
        # give that one a short timeout so a silent ECU doesn't cost a full wait.
        for mode, key, what, to in ((0x03, "stored", "stored", 1.0),
                                    (0x07, "pending", "pending", 1.0),
                                    (0x0A, "permanent", "permanent", 0.5)):
            say(f"Reading {what} codes...")
            try:
                res[key] = parse_dtcs(conn.request([mode], timeout=to))
            except ObdError as exc:
                res[key + "_error"] = str(exc)
        say("Reading the freeze frame...")
        try:
            res["freeze"] = read_freeze_frame(conn)
        except ObdError as exc:
            res["freeze_error"] = str(exc)
    say("DTC read finished.")
    return res


def read_freeze_frame(conn, frame=0):
    """Mode 02: which code froze the frame, then the values the ECU stored."""
    data = conn.request([0x02, 0x02, frame])
    code = decode_dtc(data[3], data[4]) if len(data) >= 5 and (data[3] or data[4]) else None
    if code is None:
        return {"code": None, "values": []}
    sup = supported_pids(conn, 0x02, frame)
    values = []
    for pid, (name, unit, dec) in PIDS.items():
        if sup and pid not in sup:
            continue
        try:
            d = conn.request([0x02, pid, frame])
        except ObdError:
            continue
        raw = d[3:3 + PID_LEN.get(pid, 1)]
        if len(raw) < PID_LEN.get(pid, 1):
            continue
        try:
            values.append((name, dec(raw), unit))
        except Exception:  # noqa: BLE001 - odd value: skip it
            continue
    return {"code": code, "values": values}


def clear_codes(device, pins=p1.PINS_DEFAULT, on_status=None):
    """Mode 04: clears codes, freeze frame and readiness. Engine must be off.
    Tries the width that answered last time first, matching read_all, so a
    29-bit car isn't held up by a dead 11-bit attempt every time."""
    say = on_status or (lambda m: None)
    order = _probe_order()
    last = len(order) - 1
    for i, extended in enumerate(order):
        # Full time on the width we expect; a quick probe on one we already know
        # is the wrong one, so a known-dead attempt doesn't cost the long wait.
        timeout = 1.0 if (_LAST_EXT is not None and extended != _LAST_EXT) else 3.0
        try:
            with ObdConnection(device, pins, extended=extended) as conn:
                say("Clearing codes (29-bit)..." if extended else "Clearing codes...")
                conn.request([0x04], timeout=timeout)
            _remember(extended)
            say("Codes cleared.")
            return True
        except ObdError as exc:
            if i == last or NO_OBD not in str(exc):
                raise
    return True
