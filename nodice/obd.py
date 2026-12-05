"""Standard OBD-II diagnostics (SAE J1979 over ISO 15765-4 CAN) for the DTC tab.

The P1 ME9.0 is an OBD-II engine ECU: besides Volvo's own D2 protocol it
answers the standard emissions requests on 11-bit CAN, physical address
0x7E0 (requests) / 0x7E8 (replies), 500 kbit/s on the same HS bus.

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

REQ_ID = 0x7E0       # engine ECU, physical request
RESP_ID = 0x7E8      # engine ECU reply
FUNC_ID = 0x7DF      # "anyone": every emissions ECU answers on 0x7E8-0x7EF
FUNC_ID = 0x7DF      # functional (everyone) request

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
    """Opens the adapter with an 11-bit CAN channel filtered to 0x7E8."""

    def __init__(self, device, pins=p1.PINS_DEFAULT, baudrate=None):
        self.device, self.pins = device, pins
        self.baud = int(baudrate or p1.BAUDRATE)
        self._lib = self._ch = None

    def __enter__(self):
        self._lib = j2534.shared.acquire(self.device.function_library)
        try:
            if self.pins is None:
                ch = self._lib.connect(c.CAN, 0, self.baud)
            else:
                ch = self._lib.connect(c.CAN_PS, 0, self.baud)
                ch.set_config([(c.J1962_PINS, self.pins)])
            ch.set_config([(c.DATA_RATE, self.baud), (c.LOOPBACK, 0),
                           (c.BIT_SAMPLE_POINT, p1.sample_point_for(self.baud))])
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
        self._ch.write(can_id, bytes(data).ljust(8, b"\x00"), extended=False, timeout=200)

    def _recv(self, deadline):
        while time.monotonic() < deadline:
            for can_id, payload in self._ch.read(max_msgs=1, timeout=50):
                if 0x7E8 <= (can_id & 0x7FF) <= 0x7EF and payload:
                    self.reply_id = can_id & 0x7FF
                    return bytes(payload)
        return None

    tx_id = REQ_ID          # switches to 0x7DF if the engine ECU ignores 0x7E0
    reply_id = RESP_ID
    answered = False        # has anything answered yet in this session?

    def request(self, payload, timeout=1.0):
        """Send one J1979 request and return the reply payload. If the very
        first request gets no answer on 0x7E0, it is asked once more to
        everyone (0x7DF) before giving up."""
        try:
            data = self._request(payload, timeout)
        except ObdError as exc:
            if self.answered or self.tx_id == FUNC_ID or "no answer" not in str(exc):
                raise
            self.tx_id = FUNC_ID
            try:
                data = self._request(payload, timeout)
            except ObdError:
                self.tx_id = REQ_ID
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
                self._send(self.reply_id - 8, b"\x30\x00\x00")   # flow control to whoever answered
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


NO_OBD = ("no ECU answered standard OBD-II (11-bit CAN, 500k, asked 0x7E0 and 0x7DF). "
          "The Volvo code list below doesn't need it")


def read_all(device, pins=p1.PINS_DEFAULT, on_status=None):
    """Everything the DTC tab shows, in one session. Each part fails on its own."""
    say = on_status or (lambda m: None)
    res = {}
    with ObdConnection(device, pins) as conn:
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
        for mode, key, what in ((0x03, "stored", "stored"), (0x07, "pending", "pending"),
                                (0x0A, "permanent", "permanent")):
            say(f"Reading {what} codes...")
            try:
                res[key] = parse_dtcs(conn.request([mode]))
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
    """Mode 04: clears codes, freeze frame and readiness. Engine must be off."""
    say = on_status or (lambda m: None)
    with ObdConnection(device, pins) as conn:
        say("Clearing codes...")
        conn.request([0x04], timeout=3.0)
    say("Codes cleared.")
    return True
