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


# --- step 2: logging ----------------------------------------------------------
#
# A Logger parameter on this platform names a request instead of a RAM
# address. Its 3-byte "Address" is (mode << 16) | id:
#   0x01PPPP  generic OBD-II mode 01 PID PP   (e.g. 0x01000C = engine rpm)
#   0x22DDDD  Ford mode 22 identifier DDDD     (e.g. 0x221172)
# Size is how many data bytes the reply carries (1, 2 or 4). The usual
# Factor/Offset/Signed columns then scale the value, exactly like the Volvo
# logger. All requests only read; nothing is unlocked.

MODE01, MODE22 = 0x01, 0x22


def param_request(addr):
    """Logger address -> the request bytes to send."""
    mode = (addr >> 16) & 0xFF
    ident = addr & 0xFFFF
    if mode == MODE01:
        return bytes([MODE01, ident & 0xFF])
    if mode == MODE22:
        return bytes([MODE22, ident >> 8, ident & 0xFF])
    raise ValueError(f"address 0x{addr:06X}: Mustang logging uses 0x01PPPP (OBD-II PID) "
                     "or 0x22DDDD (Ford mode 22 identifier)")


def param_value(addr, size, reply):
    """Raw big-endian integer from a reply (header bytes skipped)."""
    head = 2 if ((addr >> 16) & 0xFF) == MODE01 else 3
    data = bytes(reply or b"")[head:head + size]
    if len(data) < size:
        raise ValueError(f"reply too short for 0x{addr:06X}: {bytes(reply).hex(' ').upper()}")
    return int.from_bytes(data, "big")


# Standard J1979 mode 01 PIDs every 2009 PCM should answer; scaling per SAE J1979.
# (name, pid, size, unit, factor, offset, signed, description)
_STANDARD = [
    ("rpm",       0x0C, 2, "rpm",  0.25,          0.0,   False, "Engine speed"),
    ("vss",       0x0D, 1, "km/h", 1.0,           0.0,   False, "Vehicle speed"),
    ("load",      0x04, 1, "%",    100.0 / 255,   0.0,   False, "Calculated engine load"),
    ("tps",       0x11, 1, "%",    100.0 / 255,   0.0,   False, "Throttle position"),
    ("spark",     0x0E, 1, "deg",  0.5,         -64.0,   False, "Timing advance (cyl 1)"),
    ("ect",       0x05, 1, "degC", 1.0,         -40.0,   False, "Coolant temperature"),
    ("iat",       0x0F, 1, "degC", 1.0,         -40.0,   False, "Intake air temperature"),
    ("maf",       0x10, 2, "g/s",  0.01,          0.0,   False, "Mass air flow"),
    ("stft1",     0x06, 1, "%",    100.0 / 128, -100.0,  False, "Short-term fuel trim bank 1"),
    ("ltft1",     0x07, 1, "%",    100.0 / 128, -100.0,  False, "Long-term fuel trim bank 1"),
    ("stft2",     0x08, 1, "%",    100.0 / 128, -100.0,  False, "Short-term fuel trim bank 2"),
    ("ltft2",     0x09, 1, "%",    100.0 / 128, -100.0,  False, "Long-term fuel trim bank 2"),
]


def standard_parameters():
    """The built-in OBD-II set as Logger parameters."""
    from ..logging_params import LogParameter
    return [LogParameter(name=n, addr=(MODE01 << 16) | pid, size=size, unit=unit,
                         factor=f, offset=o, is_signed=s, description=d,
                         match="OBD-II standard")
            for n, pid, size, unit, f, o, s, d in _STANDARD]


# Where Ford of this era keeps its mode 22 identifiers. A scan only READS:
# every identifier the PCM doesn't have is refused at once.
SCAN_RANGES = ((0x1100, 0x17FF), (0xDD00, 0xDDFF))


def scan_mode22(conn, ranges=SCAN_RANGES, on_status=None, on_progress=None,
                should_stop=None, max_silent=20):
    """Ask the PCM for each mode 22 identifier in `ranges`; return
    [(did, data_bytes)] for every one it answers. Read-only.

    `conn` is an open ObdConnection (or a fake in tests). Stops early if the
    PCM stops answering altogether (`max_silent` timeouts in a row).
    """
    say = on_status or (lambda m: None)
    tick = on_progress or (lambda n: None)
    stop = should_stop or (lambda: False)
    found, silent = [], 0
    for lo, hi in ranges:
        say(f"Scanning Ford identifiers 0x{lo:04X}-0x{hi:04X}...")
        for did in range(lo, hi + 1):
            if stop():
                say("Scan stopped.")
                return found
            try:
                reply = conn.request([MODE22, did >> 8, did & 0xFF], timeout=0.3)
                silent = 0
                if len(reply) >= 3 and reply[1] == did >> 8 and reply[2] == did & 0xFF:
                    found.append((did, bytes(reply[3:])))
            except obd.ObdError as exc:
                if "refused" not in str(exc):
                    silent += 1
                    if silent >= max_silent:
                        raise obd.ObdError("the PCM stopped answering mode 22 requests "
                                           f"(last: {exc})") from None
            tick(1)
    say(f"Scan finished: {len(found)} identifier(s) answered.")
    return found


def scan_total(ranges=SCAN_RANGES):
    return sum(hi - lo + 1 for lo, hi in ranges)


def scan_parameters(found):
    """Scan results -> Logger parameters (switched off; scaling unknown)."""
    from ..logging_params import LogParameter
    out = []
    for did, data in found:
        size = len(data)
        if size not in (1, 2, 4):
            continue          # longer records (text, tables) can't be one value
        out.append(LogParameter(name=f"DID_{did:04X}", addr=(MODE22 << 16) | did, size=size,
                                description=f"Ford mode 22 id 0x{did:04X} (scaling unknown; "
                                            f"was {data.hex(' ').upper()} when scanned)",
                                enabled=False, match="found by scan"))
    return out


def scan(device, pins=None, on_status=None, on_progress=None, should_stop=None,
         conn_factory=None):
    """Open the PCM over OBD and scan mode 22 identifiers (read-only)."""
    factory = conn_factory or (lambda: obd.ObdConnection(device, pins, baudrate=BAUD, extended=False))
    with factory() as conn:
        (on_status or (lambda m: None))("Checking the PCM answers (OBD-II mode 01)...")
        conn.request([0x01, 0x00], timeout=1.5)     # also settles physical vs functional id
        return scan_mode22(conn, on_status=on_status, on_progress=on_progress,
                           should_stop=should_stop)


class _LogLink:
    """What LoggerSession.run needs from a connection: `.can` with
    clear_rx()/clear_tx(), plus the OBD request used by FordLoggerSession."""

    def __init__(self, obd_conn):
        self.obd = obd_conn
        self.can = self

    def clear_rx(self):
        self.obd._ch.clear_rx_buffer()

    def clear_tx(self):
        pass


class LogConnection:
    """Context manager: opens the PCM over 11-bit OBD for logging."""

    def __init__(self, device, pins=None, obd_factory=None):
        self._factory = obd_factory or (lambda: obd.ObdConnection(device, pins, baudrate=BAUD, extended=False))
        self._conn = None

    def __enter__(self):
        self._conn = self._factory()
        return _LogLink(self._conn.__enter__())

    def __exit__(self, *exc):
        return self._conn.__exit__(*exc)
