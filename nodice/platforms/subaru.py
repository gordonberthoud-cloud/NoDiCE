"""Subaru (2008+ Denso SH7058, CAN) -- identify, logging, and the read/flash
gate. First car: the 2013 USDM WRX (EJ255, CAL IDs AE5L500L/600L/700L).

Scope, and why:
  * Logging works in the STOCK ECU over SSM (no kernel loaded), so it is fully
    built here and tested against a simulated ECU.
  * Identify (ECU id, CAL id, VIN, CVN) is read-only SSM / OBD-II mode 09.
  * Read and Flash need a reflashing kernel loaded into the ECU's RAM to do the
    erase/write. NoDiCE bundles no Subaru kernel yet (a licence / build
    decision), so Read and Flash stop with a plain message BEFORE any car
    traffic -- like the Mustang platform's first step. The protocol to drive a
    kernel is written (protocols/subaru.py, KernelClient) and tested against
    the simulated ECU, ready for a kernel later.

Everything is a clean-room implementation from the published SSM protocol and
the open-source FastECU/npkern *protocol* facts (wire bytes, the seed/key
algorithm and its constants). No third-party code is copied. NEVER TESTED on a
real car; the platform is gated off (registry.SUPPORTED) until it has been.
"""

PLATFORM = "Subaru"

FLASH_SIZE = 0x100000        # SH7058 = 1 MB
CAL_ID_ADDR = 0x2004         # 8 ASCII bytes in the image
CAL_ID_LEN = 8

# Known 2013 USDM WRX (5MT, EJ255) calibration ids. V-suffix = STI (different
# car); not listed here. AE5L700L is the dealer update (Subaru bulletin
# 11-137-14, ECM 22765AF172); AE5L500L/600L are earlier.
WRX_2013_CAL_IDS = ("AE5L500L", "AE5L600L", "AE5L700L")

NO_KERNEL_TEXT = (
    "Reading and flashing a Subaru (Denso SH7058) aren't built yet.\n\n"
    "These need a small program (a 'kernel') loaded into the ECU's RAM to do "
    "the flash erase and write, like the custom loader NoDiCE uses on the "
    "Volvo. NoDiCE doesn't have a Subaru kernel yet. Logging and Identify work "
    "without one and are available.\n\n"
    "Nothing was sent to the car.")


class NotBuiltYet(RuntimeError):
    """Raised by Read/Flash on this platform before any car traffic."""


# ---------------------------------------------------------------------------
# Seed / key (the STOCK Denso algorithm)
# ---------------------------------------------------------------------------
# A clean-room reimplementation of the stock 2008+ Subaru seed->key, from the
# published algorithm and its two constant tables (an algorithm + data, like
# the Volvo UDS key NoDiCE already rebuilds in protocols/security.py). COBB and
# EcuTek tunes replace this with their own key maths, so a tuned ECU may refuse
# this key -- NoDiCE reports that plainly rather than pretending.

_KEYGEN_INDEX = (
    0x78B1, 0x4625, 0x201C, 0x9EA5, 0xAD6B, 0x35F4, 0xFD21, 0x5E71,
    0xB046, 0x7F4A, 0x4B75, 0x93F9, 0x1895, 0x8961, 0x3ECC, 0x862B,
)
_INDEX_XFORM = (
    0x5, 0x6, 0x7, 0x1, 0x9, 0xC, 0xD, 0x8, 0xA, 0xD, 0x2, 0xB, 0xF, 0x4, 0x0, 0x3,
    0xB, 0x4, 0x6, 0x0, 0xF, 0x2, 0xD, 0x9, 0x5, 0xC, 0x1, 0xA, 0x3, 0xD, 0xE, 0x8,
)


def seed_to_key(seed):
    """4-byte seed (bytes) -> 4-byte key (bytes), stock Denso algorithm."""
    seed = bytes(seed)
    if len(seed) != 4:
        raise ValueError("a Subaru seed is 4 bytes")
    s = int.from_bytes(seed, "big")
    for ki in range(15, -1, -1):
        word_idx = s & 0xFFFF
        word_enc = (s >> 16) & 0xFFFF
        index = word_idx ^ _KEYGEN_INDEX[ki]
        index = (index + (index << 16)) & 0xFFFFFFFF
        key = 0
        for n in range(4):
            key += _INDEX_XFORM[(index >> (n * 4)) & 0x1F] << (n * 4)
        key &= 0xFFFF
        key = ((key >> 3) | (key << 13)) & 0xFFFF
        s = (((key ^ word_enc) & 0xFFFF) + (word_idx << 16)) & 0xFFFFFFFF
    s = ((s >> 16) + (s << 16)) & 0xFFFFFFFF
    return s.to_bytes(4, "big")


# ---------------------------------------------------------------------------
# Logging channels (SSM)
# ---------------------------------------------------------------------------
# A curated set of the standard SSM logger ids every 2011+ CAN ECU answers.
# Each channel reads one or more consecutive single-byte items (the "safe"
# single-byte form; see knowledge/subaru-wrx-2013.md), combined big-endian, and
# is scaled value = raw * factor + offset. Ids, steps and offsets are the
# measured ones from the AE5L600L teardown (docs/ssm-ids.md).
#
#   (name, first_id, n_bytes, unit, factor, offset, description)
_STANDARD = [
    ("rpm",        0x0E, 2, "rpm",  0.25,        0.0,   "Engine speed"),
    ("coolant",    0x08, 1, "degC", 1.0,        -40.0,  "Coolant temperature"),
    ("maf",        0x13, 2, "g/s",  0.01,        0.0,   "Mass airflow"),
    ("map",        0x0D, 1, "kPa",  7.50063 / 7.50063, 0.0, "Manifold pressure (raw mmHg step)"),
    ("battery",    0x1C, 1, "V",    0.08,        0.0,   "Battery voltage"),
    ("throttle",   0x15, 1, "%",    0.313725,    0.0,   "Throttle plate, measured"),
    ("timing",     0x11, 1, "deg",  0.5,        -64.0,  "Ignition timing, final"),
    ("maf_volts",  0x1D, 1, "V",    0.02,        0.0,   "MAF sensor voltage"),
    ("iam",        0xF9, 1, "",     0.0625,      0.0,   "Ignition advance multiplier (IAM)"),
    ("fbkc",       0x28, 1, "deg",  0.5,        -64.0,  "Feedback knock correction"),
    ("flkc",       0x99, 1, "deg",  0.25,       -32.0,  "Fine learning knock correction"),
    ("cl_trim",    0xD0, 1, "",     0.00078125, -0.05,  "Closed-loop fuel trim"),
    ("wgdc",       0x30, 1, "%",    0.392,       0.0,   "Wastegate duty"),
    ("cam_intake", 0x3C, 1, "deg",  1.0,        -50.0,  "Intake cam position"),
    ("fuelpump",   0x3B, 1, "%",    0.391389,    0.0,   "Fuel pump duty"),
    ("accel_pedal", 0x29, 1, "%",   0.392157,    0.0,   "Accelerator pedal"),
    ("rearo2",     0x18, 2, "V",    0.005,       0.0,   "Rear O2 sensor voltage"),
    ("fuel_level", 0x2E, 1, "L",    0.02,        0.0,   "Fuel level"),
    ("vapour_valve", 0x32, 1, "%",  0.0039216,   0.0,   "Purge valve duty"),
]


def standard_parameters():
    """The curated standard SSM channels as Logger parameters.

    `addr` holds the first SSM item (logger id); `size` is how many consecutive
    single-byte items to read. These work on any of this ECU's software.
    """
    from ..logging_params import LogParameter
    out = []
    for name, first, n, unit, factor, offset, desc in _STANDARD:
        out.append(LogParameter(name=name, addr=first, size=n, unit=unit,
                                 factor=factor, offset=offset,
                                 description=desc, match="SSM standard id"))
    return out


# A few well-known EXTENDED channels: real RAM addresses the ECU only answers
# when the flashed software carries the RomRaider/MerpMod "read addresses"
# patch (most Tactrix/COBB/RomRaider tunes do). Switched OFF by default, since
# a stock ROM returns a table index for these, not the value.
#   (name, ram_addr, n_bytes, unit, factor, offset, description)
_EXTENDED = [
    ("engine_load", 0xFF63F8, 4, "",   1.0, 0.0, "Engine load (needs read-addresses patch)"),
    ("target_boost", 0xFF5CA4, 4, "",  1.0, 0.0, "Target boost (needs read-addresses patch)"),
]


def extended_parameters():
    from ..logging_params import LogParameter
    out = []
    for name, addr, n, unit, factor, offset, desc in _EXTENDED:
        out.append(LogParameter(name=name, addr=addr, size=n, unit=unit,
                                 factor=factor, offset=offset, description=desc,
                                 enabled=False, match="SSM extended (needs patch)"))
    return out


def log_items(parameters):
    """Flatten the enabled parameters to the list of 3-byte SSM items to ask
    for (each parameter contributes `size` consecutive items)."""
    items = []
    for p in parameters:
        if not p.enabled:
            continue
        for k in range(max(1, p.size)):
            items.append((p.addr + k) & 0xFFFFFF)
    return items


def split_reply(parameters, data):
    """Split the SSM read-addresses reply (one byte per item) into one raw
    big-endian integer per enabled parameter (the same order as log_items)."""
    result, idx = [], 0
    for p in parameters:
        if not p.enabled:
            continue
        n = max(1, p.size)
        chunk = data[idx:idx + n]
        idx += n
        value = 0
        for b in chunk:
            value = (value << 8) | b
        result.append(value)
    return result


# ---------------------------------------------------------------------------
# Identify (read-only)
# ---------------------------------------------------------------------------

def describe_cal_id(cal_id):
    """Best-effort: what we know about a calibration id."""
    if not cal_id:
        return None
    out = {"cal_id": cal_id}
    if cal_id in WRX_2013_CAL_IDS:
        out["car"] = "2013 USDM WRX (EJ255, 5MT)"
        if cal_id == "AE5L700L":
            out["note"] = "dealer update calibration (Subaru bulletin 11-137-14)"
    elif cal_id.endswith("V"):
        out["note"] = "V-suffix id: an STI calibration"
    return out


def read_identity(device, pins=None, on_status=None, conn_factory=None):
    """Read-only identify over SSM / OBD-II mode 09. Each request fails on its
    own; the rest still run. `conn_factory` is for tests (no adapter)."""
    say = on_status or (lambda m: None)
    factory = conn_factory or (lambda: _SsmConnection(device, pins))
    res = {"platform": PLATFORM, "protocol": "subaru_ssm", "untested": True}
    with factory() as client:
        for key, fn, what in (("ecu_id", client.ecu_id, "the ECU id"),
                              ("cal_id", client.cal_id, "the calibration id"),
                              ("vin", client.vin, "the VIN"),
                              ("cvn", client.cvn, "the calibration verification number")):
            say(f"Asking the ECU for {what} (SSM)...")
            try:
                res[key] = fn()
            except Exception as exc:  # noqa: BLE001 - reported, then carry on
                res[key + "_error"] = str(exc)
    if res.get("cal_id"):
        res["car"] = describe_cal_id(res["cal_id"])
    res["lines"] = identity_lines(res)
    say("Identify finished.")
    return res


def identity_lines(res):
    out = ["  ---------------- Identify (Subaru, NEVER TESTED) ----------------"]
    for key, label in (("ecu_id", "ECU id"), ("cal_id", "Calibration id"),
                       ("vin", "VIN"), ("cvn", "CVN")):
        if res.get(key):
            out.append(f"  {label + ':':<16}{res[key]}")
        elif key + "_error" in res:
            out.append(f"  {label + ':':<16}no answer -- {res[key + '_error']}")
    car = res.get("car") or {}
    if car.get("car"):
        out.append(f"  Looks like:     {car['car']}")
    if car.get("note"):
        out.append(f"  Note:           {car['note']}")
    out.append("  The calibration id is the software version; read the car for a backup of its current tune.")
    return out


# ---------------------------------------------------------------------------
# Connection used for identify + logging (SSM over ISO-TP 0x7E0/0x7E8)
# ---------------------------------------------------------------------------

class _SsmConnection:
    """Context manager: opens the adapter with an 11-bit CAN channel and hands
    back an SsmClient. Used by identify and the logger."""

    def __init__(self, device, pins=None):
        self.device = device
        self.pins = pins
        self._lib = self._ch = None

    def __enter__(self):
        from .. import j2534
        from ..j2534 import constants as c
        from ..can.channel import J2534CanChannel
        from ..protocols.subaru import SsmClient, BAUD
        from . import p1
        self._lib = j2534.shared.acquire(self.device.function_library)
        try:
            if self.pins is None:
                ch = self._lib.connect(c.CAN, 0, BAUD)
            else:
                ch = self._lib.connect(c.CAN_PS, 0, BAUD)
                ch.set_config([(c.J1962_PINS, self.pins)])
            ch.set_config([(c.DATA_RATE, BAUD), (c.LOOPBACK, 0),
                           (c.BIT_SAMPLE_POINT, p1.sample_point_for(BAUD))])
            ch.start_pass_filter([0x00, 0x00, 0x07, 0xFF], [0x00, 0x00, 0x07, 0xE8])
            ch.clear_rx_buffer()
            self._ch = ch
        except BaseException:
            j2534.shared.release(self._lib)
            self._lib = None
            raise
        return SsmClient(J2534CanChannel(self._ch))

    def __exit__(self, *exc):
        from .. import j2534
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


class LogConnection:
    """What LoggerSession.run needs: `.can` with an `ssm` SsmClient on it."""

    def __init__(self, device, pins=None, conn_factory=None):
        self._factory = conn_factory or (lambda: _SsmConnection(device, pins))
        self._cm = None

    def __enter__(self):
        self._cm = self._factory()
        client = self._cm.__enter__()
        return _LogLink(client)

    def __exit__(self, *exc):
        return self._cm.__exit__(*exc)


class _LogLink:
    def __init__(self, ssm):
        self.ssm = ssm
        self.can = self

    def clear_rx(self):
        try:
            self.ssm.link.channel.clear_rx()
        except Exception:  # noqa: BLE001
            pass

    def clear_tx(self):
        pass
