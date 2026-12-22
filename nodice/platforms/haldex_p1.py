"""Volvo P1 Haldex (DEM / AWD module) passive logging channels.

These are the signals NoDiCE can log just by *listening* to the P1 500 kbit/s,
29-bit high-speed CAN bus -- the same bus the OBD port talks to, and the one the
DEM (Differential Electronic Module, D2 address 0x1A) sits on. Nothing here
sends anything to the car: a passive logger only receives broadcast frames, so
it is safe to run with the ignition on and it cannot disturb the AWD.

Byte layouts and CAN identifiers are facts taken from the MIT-licensed
OpenHaldex project (github.com/Forbes-Automotive/OpenHaldex-C6, src/CAN/CANID.h
and src/CAN/Chassis.cpp), whose P1 ("gen 31") support was built from real 2005
V50 T5 AWD logs. We reimplement the parsing ourselves (facts, not code). The
central one is the Haldex module's own 20 ms status broadcast (0x1960000A):
measured clutch pressure plus status bits.

NEVER TESTED on a car. Some scalings are known exactly (engine RPM, pedal, the
status fields); others are OpenHaldex estimates or unknown and are logged as a
raw count, clearly labelled, and switched off by default. The first on-car test
is simply to connect and watch which channels move sensibly.
"""

from dataclasses import dataclass
from typing import Callable, Optional

from ..logging_params import LogParameter

# The DEM broadcast and the chassis frames it reads all sit on the HS bus on P1.
HALDEX_BUS = "HS"


@dataclass(frozen=True)
class Signal:
    """One passive-CAN channel: where it is on the bus and how to read it.

    `extract(data)` pulls the raw integer field out of an 8-byte frame (or
    returns None if the frame is too short). The real-world value is then the
    usual LogParameter scaling (factor / offset / signed / unit) applied to that
    raw integer, so the Logger, its CSV and its graphs treat it like any other
    parameter.
    """

    name: str
    can_id: int
    extract: Callable[[bytes], Optional[int]]
    size: int = 2
    signed: bool = False
    factor: float = 1.0
    offset: float = 0.0
    unit: str = ""
    description: str = ""
    # Confidence in the decode, shown in the table's Match column and deciding
    # the default on/off state: "confirmed" scalings go on, estimates stay off.
    match: str = "confirmed"


def _u16_be(data, hi, lo_plus_one):
    """A 16-bit big-endian value at bytes [hi, hi+1]."""
    if len(data) < hi + 2:
        return None
    return (data[hi] << 8) | data[hi + 1]


# --- the Haldex module's own 20 ms status broadcast (0x1960000A) -------------
# OpenHaldex CANID.h VOLVO_P1_HALDEX_ID: "b6 bits 0-1 + b7 = measured pressure
# (10-bit, 540 = sensor ceiling), b5 = status: b0-1 authority (2 = none / engine
# off), b2-3 own monitors (3 = ok), b4-5 fault memory (bit 0 = code stored)".
_HALDEX_ID = 0x1960000A


def _clutch_pressure(data):
    if len(data) < 8:
        return None
    return ((data[6] & 0x03) << 8) | data[7]


def _status_field(shift):
    def extract(data):
        if len(data) < 6:
            return None
        return (data[5] >> shift) & 0x03
    return extract


SIGNALS = [
    # The point of the whole feature: the coupling's own measurements.
    Signal("Haldex clutch pressure", _HALDEX_ID, _clutch_pressure,
           unit="raw", match="confirmed",
           description="DEM measured clutch pressure, 10-bit count (~540 = sensor ceiling). "
                       "No verified bar scaling, so logged as a raw count."),
    Signal("Haldex authority", _HALDEX_ID, _status_field(0),
           size=1, unit="", match="confirmed",
           description="DEM status b5 bits 0-1: 2 = no authority (engine off)."),
    Signal("Haldex monitors OK", _HALDEX_ID, _status_field(2),
           size=1, unit="", match="confirmed",
           description="DEM status b5 bits 2-3: 3 = self-monitors OK."),
    Signal("Haldex fault stored", _HALDEX_ID, _status_field(4),
           size=1, unit="", match="confirmed",
           description="DEM status b5 bits 4-5: bit 0 set = a fault code is stored."),

    # Engine side -- exact scalings from OpenHaldex.
    Signal("Engine RPM", 0x0090411E,
           lambda d: (((d[2] & 0x1F) << 8) | d[3]) if len(d) >= 4 else None,
           unit="rpm", factor=1.0, match="confirmed",
           description="0x0090411E: byte 2 bits 0-4 + byte 3, 1 rpm per count."),
    Signal("Accelerator pedal", 0x0300410E,
           lambda d: (((d[6] & 0x03) << 8) | d[7]) if len(d) >= 8 else None,
           unit="%", factor=0.1, match="confirmed",
           description="0x0300410E: byte 6 bits 1-0 + byte 7, 10-bit, 0.1 % per count."),
    Signal("Brake switch", 0x0300410E,
           lambda d: ((d[4] >> 4) & 0x01) if len(d) >= 5 else None,
           size=1, unit="", match="confirmed",
           description="0x0300410E: byte 4 bit 4, 1 = brake pressed."),
    Signal("DSTC off", 0x02000026,
           lambda d: ((d[6] >> 4) & 0x01) if len(d) >= 7 else None,
           size=1, unit="", match="confirmed",
           description="0x02000026: byte 6 bit 4, 1 = stability control switched off."),

    # Scaling unknown or only an estimate -> raw count, off by default.
    Signal("Vehicle speed (raw)", 0x02104136, lambda d: _u16_be(d, 6, 7),
           unit="raw", match="estimate",
           description="0x02104136 bytes 6-7, 16-bit. Same (unverified) scale as the wheel speeds."),
    Signal("Wheel speed RL (raw)", 0x01C04026, lambda d: _u16_be(d, 0, 1),
           unit="raw", match="estimate",
           description="0x01C04026 bytes 0-1, 16-bit; 0x8000 = stopped. Scale unverified."),
    Signal("Wheel speed RR (raw)", 0x01C04026, lambda d: _u16_be(d, 2, 3),
           unit="raw", match="estimate",
           description="0x01C04026 bytes 2-3, 16-bit; 0x8000 = stopped. Scale unverified."),
    Signal("Wheel speed FL (raw)", 0x01C04026, lambda d: _u16_be(d, 4, 5),
           unit="raw", match="estimate",
           description="0x01C04026 bytes 4-5, 16-bit; 0x8000 = stopped. Scale unverified."),
    Signal("Wheel speed FR (raw)", 0x01C04026, lambda d: _u16_be(d, 6, 7),
           unit="raw", match="estimate",
           description="0x01C04026 bytes 6-7, 16-bit; 0x8000 = stopped. Scale unverified."),
    Signal("Steering angle (est)", 0x02804026,
           lambda d: (((d[0] & 0x0F) << 8) | d[1]) if len(d) >= 2 else None,
           unit="deg", factor=0.25, offset=-512.0, match="estimate",
           description="0x02804026: byte 0 bits 0-3 + byte 1, 2048 = straight. "
                       "0.25 deg per count is an OpenHaldex estimate."),
]

BY_NAME = {s.name: s for s in SIGNALS}

# Which CAN identifiers a passive Haldex logger needs to receive.
CAN_IDS = sorted({s.can_id for s in SIGNALS})


def log_parameters():
    """A fresh list of LogParameter for the Haldex passive channels, ready to
    drop into the Logger table. Confirmed-scaling channels are enabled; the
    estimate/raw ones are added switched off so they don't look authoritative."""
    params = []
    for s in SIGNALS:
        params.append(LogParameter(
            name=s.name,
            addr=s.can_id,
            size=s.size,
            data_type="int",
            unit=s.unit,
            is_signed=s.signed,
            factor=s.factor,
            offset=s.offset,
            description=s.description,
            enabled=(s.match == "confirmed"),
            match=s.match,
            kind="can",
        ))
    return params


def extract_raw(name, data):
    """The raw integer for channel `name` from one frame's `data`, or None."""
    sig = BY_NAME.get(name)
    if sig is None:
        return None
    return sig.extract(bytes(data))
