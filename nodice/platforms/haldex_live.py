"""Volvo P1 Haldex (DEM, 0x1A) read-only D2 requests over OBD.

Two kinds, both read-only -- they ask the DEM a question and parse the reply,
they never write to it or command the clutch:

* **Software identification** -- D2 service B9 F0, the AWD module's part
  numbers (decoded with the same BCD rule as the engine ECU).
* **Live data by local identifier** -- D2 service A6 00 <id> 01, reply
  1A E6 00 <id> <data>. The DEM answers a catalogue of local ids with live
  values. Confirmed ones below are from the MIT-licensed OpenHaldex project
  (src/CAN/Diag/Volvo_D2.cpp, src/CAN/CANID.h) and a 2005 XC70 bench/car:
    - 0x0002 = oil temperature, signed int8 degC
    - 0x0006 = four wheel speeds, 16-bit each, x0.0156 km/h, order FR/FL/RR/RL

Only the request *framing* lives here (pure functions, no I/O); operations.py
holds the send/receive so this module stays testable without an adapter.

NEVER TESTED on a car. More local ids (pump/solenoid current, clutch pressure,
engagement) exist and can be swept on the car; this ships only the ids with a
known meaning.
"""

from dataclasses import dataclass
from typing import Callable, List, Tuple

# D2 module address of the Differential Electronic Module (Haldex AWD).
DEM = 0x1A

# Service bytes for "read data by local identifier" and the trailing param, as
# OpenHaldex sends them (CD 1A A6 00 <id> 01).
_A6 = 0xA6
_A6_PARAM = 0x01

Reading = Tuple[str, float, str]   # (label, value, unit)


@dataclass(frozen=True)
class LiveRead:
    """One A6 local-identifier read and how to turn its reply into values."""

    key: str
    local_id: int
    parse: Callable[[bytes], List[Reading]]
    description: str


def _s8(b):
    return b - 256 if b >= 128 else b


def _oil_temp(payload):
    if len(payload) < 1:
        return []
    return [("Oil temperature", float(_s8(payload[0])), "\u00b0C")]


def _wheel_speeds(payload):
    # Four 16-bit big-endian values, x0.0156 km/h, order FR / FL / RR / RL.
    labels = ["Wheel FR", "Wheel FL", "Wheel RR", "Wheel RL"]
    out = []
    for i, label in enumerate(labels):
        if len(payload) < 2 * i + 2:
            break
        raw = (payload[2 * i] << 8) | payload[2 * i + 1]
        out.append((label, raw * 0.0156, "km/h"))
    return out


LIVE_READS = [
    LiveRead("oil_temp", 0x0002, _oil_temp,
             "A6 00 02: DEM oil temperature, signed degC (bench-confirmed)."),
    LiveRead("wheel_speeds", 0x0006, _wheel_speeds,
             "A6 00 06: four wheel speeds, x0.0156 km/h, order FR/FL/RR/RL."),
]

BY_KEY = {r.key: r for r in LIVE_READS}


def live_request(local_id):
    """(request_id, params) for d2.request.process to read `local_id` from the
    DEM: service A6 with the 2-byte local id, then the 0x01 param."""
    request_id = [_A6, (local_id >> 8) & 0xFF, local_id & 0xFF]
    return request_id, [_A6_PARAM]


def software_request():
    """(request_id, params) for the DEM part-number read (B9 F0)."""
    return [0xB9, 0xF0], []
