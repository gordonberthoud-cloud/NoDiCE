"""Ford S197 Mustang (2005-2010, 4.6 3V and friends) -- step 1: identify.

This is the first, read-only step of the slow Mustang effort (plan:
"NoDiCE for the 4.6 Mustang (S197): feasibility and plan"). The PCM is a
pre-UDS-era Ford CAN PCM (the "Oak" family; Spanish Oak per public sources).
It talks 11-bit CAN at 500k on the standard engine ids 0x7E0 / 0x7E8.

What this step does -- and ONLY this, nothing that unlocks or writes:
  * legislated OBD-II mode 09 (SAE J1979, identical on every 2008+ car):
      PID 02  VIN
      PID 04  calibration ID(s) -- on a Ford this carries the strategy /
              calibration name of the software in the PCM
      PID 06  calibration verification number(s) (CVN, a checksum the PCM
              computes over its own calibration)
      PID 0A  ECU name
  * a best-effort decode of the VIN (maker, model year).

Trouble codes already work through the generic OBD-II page (nodice/obd.py
tries 11-bit first, which is what this PCM uses).

NOT built yet (later steps, each held for the owner's go-ahead):
  Ford mode 22 PID scan + logging, the Ford seed/key unlock, FEPS (18 V on OBD
  pin 13), memory read-out, and anything that writes. Read and Flash on this
  platform stop with a plain message before touching the car.

NEVER TESTED on a car. Built from the public J1979 standard; nothing taken
from the old VolvoTools code.
"""

from .. import obd

PLATFORM = "Ford_S197"

# Engine PCM, standard 11-bit diagnostic ids (ISO 15765-4).
REQ_ID = 0x7E0
RESP_ID = 0x7E8
BAUD = 500000

NOT_BUILT_TEXT = (
    "Reading and flashing the Mustang (Ford_S197) PCM aren't built yet.\n\n"
    "This first step only identifies the PCM (VIN, calibration ID, CVN) and "
    "reads trouble codes, all through standard OBD-II. The memory read needs "
    "Ford's security unlock and the 18 V programming voltage on OBD pin 13, "
    "which come in later steps. Nothing was sent to the car.")


class NotBuiltYet(RuntimeError):
    """Raised by Read/Flash on this platform before any car traffic."""


# --- mode 09 parsing --------------------------------------------------------

def mode09_items(data, pid):
    """Split a CAN mode 09 reply into its data items.

    On CAN (ISO 15765-4) a mode 09 reply is 0x49, the PID, a count byte
    (number of data items), then the items. VIN is one 17-byte item; CALID is
    16 bytes per item; CVN is 4 bytes per item; ECU name is 20 bytes.
    Returns a list of bytes objects (possibly empty).
    """
    data = bytes(data or b"")
    if len(data) < 3 or data[0] != 0x49 or data[1] != pid:
        return []
    count, body = data[2], data[3:]
    size = {0x02: 17, 0x04: 16, 0x06: 4, 0x0A: 20}.get(pid)
    if size is None:
        return [body] if body else []
    items = [body[i:i + size] for i in range(0, len(body), size)]
    items = [it for it in items if len(it) == size]
    return items[:count] if count else items


def _text(b):
    """ASCII text of an item, padding (00 / FF / spaces) stripped."""
    s = bytes(x for x in b if 0x20 <= x < 0x7F).decode("ascii", "replace")
    return s.strip()


def parse_vin(data):
    items = mode09_items(data, 0x02)
    vin = _text(items[0]) if items else ""
    return vin if len(vin) == 17 else (vin or None)


def parse_calids(data):
    return [t for t in (_text(it) for it in mode09_items(data, 0x04)) if t]


def parse_cvns(data):
    return [it.hex().upper() for it in mode09_items(data, 0x06)]


def parse_ecu_name(data):
    items = mode09_items(data, 0x0A)
    return _text(items[0]) if items else None


# --- VIN --------------------------------------------------------------------

_YEAR_CODES = "ABCDEFGHJKLMNPRSTVWXY123456789"   # 1980.., repeats from 2010
_MUSTANG_WMI = {"1ZV": "Ford (Mustang, Flat Rock assembly)"}


def describe_vin(vin):
    """Best-effort: maker from the WMI and the model year. Ford's engine code
    (VIN position 8) is shown raw rather than guessed."""
    out = {"vin": vin}
    if not vin or len(vin) != 17:
        return out
    wmi = vin[:3].upper()
    out["maker"] = _MUSTANG_WMI.get(wmi) or ("Ford" if wmi[1:2] == "F" else None)
    out["s197"] = wmi in _MUSTANG_WMI
    code = vin[9].upper()
    if code in _YEAR_CODES:
        i = _YEAR_CODES.index(code)
        # S197 years are 2005-2014: pick the cycle that lands there.
        y = 2010 + i if i < 5 else 1980 + i
        out["year"] = y
    out["engine_code"] = vin[7].upper()
    return out


# --- identify ---------------------------------------------------------------

def read_identity(device, pins=None, on_status=None, conn_factory=None):
    """Read-only identify of a Ford S197 PCM over standard OBD-II mode 09.

    Every request fails on its own: one that isn't answered is reported and
    the rest still run. Returns a dict with 'lines' ready to show, plus the
    raw values. `conn_factory` is for tests (no adapter).
    """
    say = on_status or (lambda m: None)
    factory = conn_factory or (lambda: obd.ObdConnection(device, pins, baudrate=BAUD, extended=False))
    res = {"platform": PLATFORM, "protocol": "ford", "untested": True}
    with factory() as conn:
        steps = ((0x02, "vin", parse_vin, "the VIN"),
                 (0x04, "calids", parse_calids, "the calibration ID (strategy)"),
                 (0x06, "cvns", parse_cvns, "the calibration verification number"),
                 (0x0A, "ecu_name", parse_ecu_name, "the ECU name"))
        for pid, key, parse, what in steps:
            say(f"Asking the PCM for {what} (OBD-II mode 09)...")
            try:
                raw = conn.request([0x09, pid], timeout=1.5)
                res[key + "_raw"] = raw
                res[key] = parse(raw)
            except obd.ObdError as exc:
                res[key + "_error"] = str(exc)
                if str(exc) == obd.NO_OBD:
                    break     # nothing answers on 11-bit: don't wait through the rest
    if res.get("vin"):
        res["car"] = describe_vin(res["vin"])
    res["lines"] = identity_lines(res)
    say("Identify finished.")
    return res


def identity_lines(res):
    hexs = lambda b: " ".join(f"{x:02X}" for x in b)
    out = ["  ---------------- Identify (Ford S197, NEVER TESTED) ----------------"]
    car = res.get("car") or {}
    if res.get("vin"):
        out.append(f"  VIN:        {res['vin']}")
        if car.get("maker"):
            out.append(f"  Make:       {car['maker']}")
        if car.get("year"):
            out.append(f"  Model year: {car['year']}")
        if car.get("engine_code"):
            out.append(f"  Engine code (VIN position 8): {car['engine_code']}")
    elif "vin_raw" in res:
        out.append("  VIN:        the PCM answered, but no VIN was in it: " + hexs(res["vin_raw"]))
    else:
        out.append(f"  VIN:        no answer -- {res.get('vin_error')}")
    for key, label in (("calids", "Calibration ID"), ("cvns", "CVN")):
        vals = res.get(key)
        if vals:
            for v in vals:
                out.append(f"  {label + ':':<12}{v}")
        elif key + "_error" in res:
            out.append(f"  {label + ':':<12}no answer -- {res[key + '_error']}")
        elif key + "_raw" in res:
            out.append(f"  {label + ':':<12}empty reply: " + hexs(res[key + "_raw"]))
    if res.get("ecu_name"):
        out.append(f"  ECU name:   {res['ecu_name']}")
    if res.get("vin_error") == obd.NO_OBD:
        out.append("  (Nothing answered on 11-bit 0x7E0. Check the ignition is ON.)")
    out.append("  The calibration ID is the PCM's software (strategy) name; please send it "
               "along with a photo of the PCM label.")
    return out
