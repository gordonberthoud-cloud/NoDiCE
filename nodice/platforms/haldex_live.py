"""Volvo P1 Haldex (DEM, 0x1A) read-only D2 requests over OBD.

Two kinds, both read-only -- they ask the DEM a question and parse the reply,
they never write to it or command the clutch:

* **Software identification** -- D2 service B9 F0, the AWD module's part
  numbers (decoded with the same BCD rule as the engine ECU).
* **Live data by local identifier** -- D2 service A6 00 <id> 01, reply
  1A E6 00 <id> <data>. The DEM answers a catalogue of local ids with live
  values. Confirmed ones below are from the MIT-licensed OpenHaldex project
  (src/CAN/Diag/Volvo_D2.cpp, src/CAN/CANID.h) and a 2005 XC70 bench/car:
    - 0x0002 = oil temperature, signed int8 degC (confirmed on a P1 car)
    - 0x0006 = wheel speeds: assumed four 16-bit x0.0156 km/h FR/FL/RR/RL, but on
      a real P1 one wheel read a constant 512 at a standstill, so the layout is
      NOT confirmed -- the live view shows this record's raw bytes instead.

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
    confirmed: bool = True   # False = parse/meaning is a guess, not proven on a P1 car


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
             "A6 00 02: DEM oil temperature, signed degC (bench-confirmed).",
             confirmed=True),
    LiveRead("wheel_speeds", 0x0006, _wheel_speeds,
             "A6 00 06: four wheel speeds (layout UNCONFIRMED on P1 -- raw shown).",
             confirmed=False),
]

BY_KEY = {r.key: r for r in LIVE_READS}


# Record ids to PROBE on the car when discovering what this DEM answers. The P1
# record layout is NOT the same as the P2 image we reverse-engineered (e.g. in
# the P2 firmware record 0x02 returns a different, scaled value, whereas on a P1
# record 0x02 is oil temperature) -- so we never assume a meaning from the P2
# dump. The sweep just asks each id and reports whether it answered and the raw
# bytes; `KNOWN_IDS` only annotates the two ids whose P1 meaning is proven.
SWEEP_IDS = list(range(0x00, 0x40))   # 0x0000..0x003F local ids

KNOWN_IDS = {
    0x0002: "oil temperature (signed degC) \u2014 P1-confirmed",
}


def live_request(local_id):
    """(request_id, params) for d2.request.process to read `local_id` from the
    DEM: service A6 with the 2-byte local id, then the 0x01 param."""
    request_id = [_A6, (local_id >> 8) & 0xFF, local_id & 0xFF]
    return request_id, [_A6_PARAM]


def software_request():
    """(request_id, params) for the DEM part-number read (B9 F0)."""
    return [0xB9, 0xF0], []
