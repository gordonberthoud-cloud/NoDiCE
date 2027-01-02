"""Subaru (2008+ Denso SH7058, CAN) -- identify, logging, and the read/flash
gate. First car: the 2013 USDM WRX (EJ255, CAL IDs AE5L500L/600L/700L).

Scope, and why:
  * Logging works in the STOCK ECU over SSM (no kernel loaded), so it is fully
    built here and tested against a simulated ECU.
  * Identify (ECU id, CAL id, VIN, CVN) is read-only SSM / OBD-II mode 09.
  * Read and Flash need a reflashing kernel loaded into the ECU's RAM to do the
    erase/write. NoDiCE builds its own SH7058 kernel (firmware/subaru_kernel)
    and bundles it at nodice/data/subaru_kernel_sh7058.bin. Read unlocks the
    ECU, uploads the kernel through the stock Denso boot loader, then reads the
    flash through it; Flash adds the erase/program commands with per-block CRC
    diffing and read-back verification. The whole path is tested against a
    simulated ECU AND against the real compiled kernel running in a host
    simulator, but has NEVER run on a real car.

Everything is a clean-room implementation from the published SSM protocol and
the open-source FastECU/npkern *protocol* facts (wire bytes, the seed/key
algorithm and its constants, the flash download-mode procedure). No
third-party code is copied. NEVER TESTED on a real car; the user gets a clear
never-tested warning (registry UNTESTED path) before any read or flash.
"""

PLATFORM = "Subaru"

FLASH_SIZE = 0x100000        # SH7058 = 1 MB
CAL_ID_ADDR = 0x2004         # 8 ASCII bytes in the image
CAL_ID_LEN = 8

# Known 2013 USDM WRX (5MT, EJ255) calibration ids. V-suffix = STI (different
# car); not listed here. AE5L700L is the dealer update (Subaru bulletin
# 11-137-14, ECM 22765AF172); AE5L500L/600L are earlier.
WRX_2013_CAL_IDS = ("AE5L500L", "AE5L600L", "AE5L700L")

# Calibrations for which a matching STOCK file is available to flash back to.
# (NoDiCE doesn't bundle the binaries -- they're Subaru's -- but it knows which
# versions a stock return-to-stock file exists for, and warns when there isn't
# one so the user doesn't flash a mismatched stock file.)
STOCK_FILE_CALS = frozenset({"AE5L500L", "AE5L600L"})


def stock_file_note(cal_id):
    """A one-line note about the stock (return-to-stock) file for this version,
    for the Identify output. None if there's nothing useful to say."""
    cal = (cal_id or "").strip().upper()
    if not cal:
        return None
    if cal in STOCK_FILE_CALS:
        return f"Stock file available for {cal} (to return to stock)."
    if cal in WRX_2013_CAL_IDS:
        return (f"No stock file for {cal} yet -- don't flash a different version's stock "
                f"file; get the matching {cal} stock calibration first.")
    return (f"No stock file on record for {cal}; use the stock calibration that matches "
            f"this exact version, not another.")

NO_KERNEL_TEXT = (
    "This build is missing its Subaru reflash kernel image "
    "(nodice/data/subaru_kernel_sh7058.bin), so reading and flashing can't "
    "run. This points to a broken install.\n\nNothing was sent to the car.")


class NotBuiltYet(RuntimeError):
    """Raised if the kernel image is missing (a broken build) before any car
    traffic."""


# Erase-block map (SH7058): 8 x 4 KB then 7 x 128 KB. Used for changed-block
# detection and erase during flashing.
FBLOCKS = (0x00000, 0x01000, 0x02000, 0x03000, 0x04000, 0x05000, 0x06000,
           0x07000, 0x08000, 0x20000, 0x40000, 0x60000, 0x80000, 0xA0000,
           0xC0000, 0xE0000, 0x100000)

# The ECU's own boot area: the reset vector + the two-stage stock boot loader
# live in the first 8 KB (stage 1 0x0000-0x0FFF, stage 2 0x1000-0x1FFF). These
# are the two erase blocks whose loss would leave the ECU unable to talk over
# OBD at all (it needs a bench/BDM recovery). NoDiCE NEVER erases or writes
# them unless the user opts in (write_boot=True), and even then writes the
# 0x0000 block last. A normal tune file matches the ECU here, so they are
# skipped as unchanged anyway; this guard matters only if a file differs there.
BOOT_BLOCKS = (0x00000, 0x01000)
BOOT_AREA = (0x00000, 0x02000)

# App-entry vector words the stock boot loader reads at power-up to decide
# whether to run the application (VERIFIED in Ghidra: reset PC=0xC0C ->
# FUN_0000065c reads these two 32-bit words and, if NEITHER is 0xFFFFFFFF/blank,
# jumps straight into the app; stock *(0xFFFFC)=0x00002004 = app entry,
# *(0xFFFF8)=0x0000FA34). If a flash is interrupted while these still hold valid
# values, the ECU jumps into a half-written app and HANGS. They sit in the last
# 128 KB erase block, so NoDiCE blanks that block FIRST and restores it LAST:
# then any interrupted flash reads as "app missing" and drops into the
# recoverable stage-1 wait instead of hanging.
VECTOR_WORDS = (FLASH_SIZE - 8, FLASH_SIZE - 4)   # 0x0FFFF8, 0x0FFFFC


def _block_of(addr):
    for i in range(len(FBLOCKS) - 1):
        if FBLOCKS[i] <= addr < FBLOCKS[i + 1]:
            return FBLOCKS[i]
    return FBLOCKS[-2]


VECTOR_BLOCK = _block_of(VECTOR_WORDS[0])          # 0x0E0000 (last 128 KB block)

READ_PAGE = 0x400            # bytes per kernel read
WRITE_CHUNK = 0x400          # bytes per kernel write (multiple of 128)

NEVER_TESTED_NOTE = (
    "Subaru support has NEVER been tested on a real car. Read the car's "
    "current tune first (strongly recommended -- there's no spare WRX ECU, so "
    "a saved backup is your only undo) and flash at your own risk.")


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


# EXTENDED channels: real RAM addresses the ECU only answers when the flashed
# software carries the RomRaider/MerpMod "read addresses" patch (most Tactrix/
# COBB/RomRaider tunes do). These are our OWN AE5L600L trace (Ghidra; see
# /mnt/project-files/knowledge/subaru-wrx-ram-addresses.md), RAM-only quantities
# that the standard SSM list does NOT carry -- so logging them adds information
# rather than duplicating a standard channel. Addresses are the full 32-bit RAM
# address; the SSM "read addresses" item is the low 24 bits (0xFFFFxxxx ->
# 0xFFxxxx). Switched OFF until NoDiCE confirms the patch is present (see
# read_addresses_patch_present); a stock ROM can't answer them.
#
# data: float = 4-byte IEEE (value used as-is); u16/u8 = raw integer. conf is
# our confidence: "confirmed" (matched in the emulator checks), "traced" (found
# in the code), "inferred" (cell traced, meaning inferred).
#   (name, ram_addr, dtype, unit, description, conf)
_EXTENDED = [
    # Knock -- the instant feedback retard is the important one: the standard
    # SSM knock channel (0x28) only shows IAM + learned retard, so timing can be
    # pulled while a stock log still looks clean.
    ("knock_retard_instant", 0xFFFF81F0, "float", "deg",
     "Instant (feedback) knock retard -- NOT in the standard knock channel", "confirmed"),
    ("knock_retard_learned", 0xFFFF828C, "float", "deg", "Learned (fine) retard in use", "confirmed"),
    ("knock_adv_x_iam",      0xFFFF8260, "float", "deg", "Knock advance map x IAM", "confirmed"),
    ("iam_step",             0xFFFF323C, "float", "",    "IAM step", "confirmed"),
    ("knock_cell",           0xFFFF8298, "u8",    "",    "Current knock-learning cell (0..34)", "confirmed"),
    ("knock_detected",       0xFFFF81BA, "u8",    "",    "Knock detected flag", "traced"),
    # Boost -- wastegate duty itself is standard (0x30); these add the target and
    # the correction terms, which stock SSM doesn't give.
    ("requested_torque",     0xFFFF8558, "float", "Nm",  "Requested torque -- drives all three boost maps", "inferred"),
    ("target_boost_abs",     0xFFFF5CA8, "float", "mmHg","Target boost, absolute", "confirmed"),
    ("target_boost_rel",     0xFFFF5CA4, "float", "mmHg","Target boost minus air pressure", "confirmed"),
    ("boost_error",          0xFFFF5CA0, "float", "mmHg","Boost error (target - actual)", "traced"),
    ("wgdc_limit",           0xFFFF5CC4, "float", "%",   "Wastegate duty limit", "confirmed"),
    ("boost_p_correction",   0xFFFF5CAC, "float", "",    "Boost proportional correction", "traced"),
    ("boost_i_correction",   0xFFFF5CB0, "float", "",    "Boost integral correction", "traced"),
    ("boost_cut_by_knock",   0xFFFF5D07, "u8",    "",    "Boost shut off by knock", "traced"),
    # Fueling -- short/long trims are standard (0x09/0x0A); these add the rest.
    ("fuel_command",         0xFFFF730C, "float", "",    "Fuel command (AFR = 14.7 / value)", "confirmed"),
    ("fullload_enrich",      0xFFFF798C, "float", "",    "Full-load enrichment (added to 1.0)", "confirmed"),
    ("cl_target",            0xFFFF77C8, "float", "lambda","Closed-loop lambda target", "inferred"),
    ("injector_time",        0xFFFF7324, "float", "",    "Injector time (raw)", "confirmed"),
    # Timing -- final timing is standard (0x11); these add the breakdown.
    ("timing_base",          0xFFFF7F0C, "float", "deg", "Base timing after blending", "confirmed"),
    ("timing_knock_total",   0xFFFF81EC, "float", "deg", "Total knock timing", "confirmed"),
    ("timing_coolant_corr",  0xFFFF7F68, "float", "deg", "Coolant timing correction", "confirmed"),
    ("timing_iat_corr",      0xFFFF7F6C, "float", "deg", "Intake-temp timing correction", "confirmed"),
    ("timing_tipin_retard",  0xFFFF805C, "float", "deg", "Tip-in retard", "traced"),
    # Other RAM-only quantities the standard list lacks.
    ("engine_load",          0xFFFF63F8, "float", "g/rev","Engine load", "confirmed"),
    ("vehicle_speed",        0xFFFF65FC, "float", "km/h","Vehicle speed", "traced"),
    ("gear_estimated",       0xFFFF6810, "u8",    "",    "Estimated gear (1..6)", "traced"),
    ("front_o2_lambda",      0xFFFF653C, "float", "lambda","Front O2 sensor lambda", "traced"),
]

# The RAM label set above is AE5L600L's. A different software version puts these
# quantities at different addresses, so reading them on another version gives
# WRONG numbers that look real. We therefore only use the set when the connected
# ECU's OWN code matches the version the labels were traced against -- keyed off
# the code, not the CAL id (a tune can carry any id). The signature is a RAM-
# pointer table in the application software (flash 0x0246CC) that lists several
# of these exact RAM addresses; it is unique in AE5L600L, absent in AE5L500L,
# and a calibration tune doesn't touch the application software. It sits in the
# bottom 1 MB, so it is readable over SSM once the read-addresses patch is on
# (which the extended channels need anyway).
#   (signature bytes, flash offset, version id, description)
RAM_LABEL_SIGNATURES = (
    (bytes.fromhex("ffff730c3a000000ffff73b4c1800000ffff76d4ffff77c8ffff7878bf000000"),
     0x0246CC, "AE5L600L", "2013 WRX AE5L600L"),
)

# Addresses read to tell whether the flashed ROM answers direct RAM reads (the
# read-addresses patch). All three are RAM floats that sit in plausible ranges
# on any running or key-on ECU; a ROM without the patch returns a table index /
# junk for a RAM address, which almost never decodes to a float in range.
_PATCH_PROBE = (
    (0xFFFF6624, 0.0,  9000.0),   # engine speed, rpm
    (0xFFFF6350, -50.0, 160.0),   # coolant, degC
    (0xFFFF4130, 5.0,  18.0),     # battery, V
)


def _ram_item(addr):
    """The 3-byte SSM 'read addresses' item for a 32-bit RAM address."""
    return addr & 0xFFFFFF


def requires_patch(param):
    """True if this is an extended RAM channel (needs the read-addresses patch).
    Standard SSM channels use a small logger id; RAM addresses are 0xFFxxxx."""
    return (param.addr & 0xFFFFFF) >= 0xFF0000


def extended_parameters():
    from ..logging_params import LogParameter
    out = []
    for name, addr, dtype, unit, desc, conf in _EXTENDED:
        size = 4 if dtype == "float" else (2 if dtype == "u16" else 1)
        out.append(LogParameter(name=name, addr=_ram_item(addr), size=size, unit=unit,
                                 data_type=("float" if dtype == "float" else "int"),
                                 factor=1.0, offset=0.0, description=desc, enabled=False,
                                 match=f"RAM {addr:08X} · {conf} · needs read-addresses patch"))
    return out


def read_addresses_patch_present(ssm):
    """Does the flashed ROM answer direct RAM reads? Reads a few known RAM
    floats and checks they decode to plausible values. Read-only; works key-on.
    Returns True/False, or None if the ECU didn't answer at all."""
    import struct
    items = []
    for addr, _lo, _hi in _PATCH_PROBE:
        base = _ram_item(addr)
        items += [base + k for k in range(4)]
    try:
        data = ssm.read_addresses(items)
    except Exception:  # noqa: BLE001
        return None
    if len(data) < len(items):
        return None
    for i, (_addr, lo, hi) in enumerate(_PATCH_PROBE):
        raw = int.from_bytes(data[i * 4:i * 4 + 4], "big")
        val = struct.unpack(">f", raw.to_bytes(4, "big"))[0]
        if val != val or val in (float("inf"), float("-inf")) or not (lo <= val <= hi):
            return False
    return True


def ram_labels_version(ssm):
    """Which traced label-set version the connected ECU's code matches, by
    reading the signature table from flash over SSM (needs the read-addresses
    patch). Returns the version id (e.g. 'AE5L600L') or None. Read-only."""
    for sig, offset, version, _desc in RAM_LABEL_SIGNATURES:
        items = [(offset + k) & 0xFFFFFF for k in range(len(sig))]
        try:
            data = ssm.read_addresses(items)
        except Exception:  # noqa: BLE001
            return None
        if len(data) >= len(sig) and bytes(data[:len(sig)]) == sig:
            return version
    return None


def enable_supported_extended(parameters, ssm, on_status=None):
    """At logging start: if the user added extended RAM channels, check the ROM
    for the read-addresses patch. If present, leave them on; if not, switch them
    off and say which ones and why. Standard channels are untouched. Returns the
    list of channels turned off (empty if none / not needed)."""
    say = on_status or (lambda m: None)
    extended = [p for p in parameters if requires_patch(p)]
    if not extended:
        return []
    present = read_addresses_patch_present(ssm)
    if present:
        # The ROM answers RAM reads -- but are OUR labels for THIS version? The
        # addresses differ between software versions, so check the ECU's own code
        # before trusting them (a wrong-version value looks just like a real one).
        version = ram_labels_version(ssm)
        if version:
            for p in extended:
                p.enabled = True             # right version, readable -- log them
            say(f"This ROM answers direct RAM reads and its code matches the "
                f"{version} labels -- logging {len(extended)} extended channel(s), "
                f"including the instant knock retard.")
            return []
        reason = ("this ECU's software doesn't match the traced labels (checked by "
                  "its code, not its calibration id), so the values would be for the "
                  "wrong version. The extended RAM channels are turned off; they are "
                  "traced for AE5L600L and need tracing for this version")
    elif present is None:
        reason = ("NoDiCE couldn't tell whether this ROM answers direct RAM reads "
                  "(no answer to the test); the extended RAM channels are left off to "
                  "be safe")
    else:
        reason = ("the read-addresses patch isn't in the flashed software, so the ECU "
                  "won't answer direct RAM reads. The extended RAM channels are turned "
                  "off; flash a ROM with the patch (most Tactrix/COBB/RomRaider tunes "
                  "have it) to log them")
    turned_off = [p for p in extended if p.enabled]
    for p in extended:
        p.enabled = False
    names = ", ".join(p.name for p in turned_off)
    say(f"Extended RAM channels off: {reason}."
        + (f" ({names})" if names else ""))
    return turned_off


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
    stock = stock_file_note(res.get("cal_id"))
    if stock:
        out.append(f"  Stock file:     {stock}")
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


# ---------------------------------------------------------------------------
# Reading and flashing through an in-RAM kernel
# ---------------------------------------------------------------------------
# NoDiCE uploads its own SH7058 kernel (firmware/subaru_kernel, built to
# nodice/data/subaru_kernel_sh7058.bin) via the stock boot loader, then talks
# to it. NEVER TESTED on a real car -- see NEVER_TESTED_NOTE.

import os

KERNEL_IMAGE_PATH = os.path.join(os.path.dirname(__file__), "..", "data",
                                 "subaru_kernel_sh7058.bin")


def kernel_image():
    """The bundled SH7058 reflash kernel bytes, or raise NotBuiltYet."""
    try:
        with open(KERNEL_IMAGE_PATH, "rb") as fh:
            data = fh.read()
    except OSError as exc:
        raise NotBuiltYet(NO_KERNEL_TEXT) from exc
    if not data:
        raise NotBuiltYet(NO_KERNEL_TEXT)
    return data


def ensure_kernel(channel, seed_to_key_fn=None, on_status=None, image=None):
    """Return a running KernelClient: reuse the kernel if it already answers,
    otherwise unlock the ECU and upload it."""
    from ..protocols.subaru import KernelClient, upload_kernel, SubaruError
    say = on_status or (lambda m: None)
    client = KernelClient(channel, timeout_ms=400)
    try:
        if client.kernel_id():
            say("A kernel is already running.")
            return KernelClient(channel)
    except SubaruError:
        pass
    return upload_kernel(channel, image or kernel_image(),
                         seed_to_key_fn or seed_to_key, on_status=say)


def read_regions(device, regions, image_size=None, pins=None, on_status=None,
                 on_progress=None, should_stop=None, conn_factory=None,
                 seed_to_key_fn=None):
    """Read one or more [start, end) regions through the kernel and return the
    bytes. With image_size, the result is that big with each region at its own
    address and everything else 0xFF (a whole-flash read); without it, the
    regions are concatenated. Matches operations.dump_regions' contract.
    Read-only: this never erases or writes."""
    say = on_status or (lambda m: None)
    progress = on_progress or (lambda n: None)
    stop = should_stop or (lambda: False)
    factory = conn_factory or (lambda: _CanConnection(device, pins))
    total = sum(hi - lo for lo, hi in regions)
    say(NEVER_TESTED_NOTE)
    with factory() as channel:
        kernel = ensure_kernel(channel, seed_to_key_fn, say)
        if image_size is not None:
            out = bytearray(b"\xFF" * image_size)
        else:
            out = bytearray()
        done = 0
        for lo, hi in regions:
            for addr in range(lo, hi, READ_PAGE):
                if stop():
                    say("Read stopped.")
                    return bytes(out)
                n = min(READ_PAGE, hi - addr)
                chunk = kernel.read_area(addr, n)
                if image_size is not None:
                    out[addr:addr + n] = chunk
                else:
                    out += chunk
                done += n
                progress(done)
                if (addr & 0x1FFFF) == 0:
                    say(f"Reading 0x{addr:06X} ({done * 100 // max(1, total)}%)...")
        say("Read finished.")
        return bytes(out)


def read_firmware(device, pins=None, on_status=None, conn_factory=None,
                  seed_to_key_fn=None, size=FLASH_SIZE):
    """Read the whole 1 MB flash through the kernel. Returns the bytes."""
    return read_regions(device, [(0, size)], image_size=size, pins=pins,
                        on_status=on_status, conn_factory=conn_factory,
                        seed_to_key_fn=seed_to_key_fn)


def changed_blocks(kernel, new_image):
    """Which erase blocks differ between the ECU and `new_image`, by CRC-32."""
    import zlib
    changed = []
    for i in range(len(FBLOCKS) - 1):
        start, end = FBLOCKS[i], FBLOCKS[i + 1]
        want = zlib.crc32(bytes(new_image[start:end])) & 0xFFFFFFFF
        if kernel.crc32(start, end - start) != want:
            changed.append(start)
    return changed


def _correct_checksums(image, say):
    """Fix the SH7058 checksum table before flashing, so a tuned/edited file
    won't stop the car. The checksum table lives in the last 128 KB block, which
    this flash always writes, so the correction reaches the ECU. If the file has
    no recognisable table, it's left alone (say so) rather than refused."""
    from .. import checksums_subaru as cs
    try:
        why = cs.problem(image)
    except Exception:  # noqa: BLE001
        return image
    if why and "no Subaru checksum table" in why:
        say("No Subaru checksum table found in this file; flashing it unchanged.")
        return image
    if not why:
        return image                          # already correct
    fixed = cs.correct(image)
    if cs.problem(fixed):
        raise ValueError("Couldn't correct this file's checksums, so nothing was flashed.")
    say(f"Corrected the checksum table before flashing ({why}); your file is unchanged.")
    return fixed


def flash_firmware(device, new_image, backup_path=None, write_boot=False, pins=None,
                   on_status=None, on_progress=None, should_stop=None, conn_factory=None,
                   seed_to_key_fn=None):
    """Flash `new_image` (a full 1 MB image) through the kernel: only the erase
    blocks that differ are erased and rewritten, each verified by CRC-32 after.
    The checksum table is corrected first (a wrong checksum can stop the car);
    the file on disk is never changed.

    If `backup_path` is given, the whole flash is read and saved there FIRST,
    in the same kernel session (strongly recommended -- there is no spare WRX
    ECU, so the backup is the only undo). This is offered by the UI, never
    forced.

    By default the ECU's boot area (BOOT_BLOCKS) is NOT touched, even if the
    file differs there: losing power while the boot loader is being rewritten
    would leave the ECU unrecoverable over OBD. Set write_boot=True to include
    it (the opt-in, like the ME9 boot checkbox); the 0x0000 block is then
    written last. Any differing boot block that is skipped is reported under
    "skipped_boot".

    Of the non-boot blocks, the boot-adjacent order still puts 0x0000 last. If
    flashing is interrupted, the kernel stays running in RAM: calling this
    again re-checks every block by CRC and continues with whatever still
    differs (a safe resume). Raises SubaruError with the blocks already written
    if it cannot finish.
    """
    import zlib
    from ..protocols.subaru import SubaruError
    say = on_status or (lambda m: None)
    progress = on_progress or (lambda n: None)
    stop = should_stop or (lambda: False)
    factory = conn_factory or (lambda: _CanConnection(device, pins))
    new_image = bytes(new_image)
    if len(new_image) != FLASH_SIZE:
        raise ValueError(f"a Subaru image is {FLASH_SIZE} bytes, got {len(new_image)}")
    new_image = _correct_checksums(new_image, say)
    say(NEVER_TESTED_NOTE)
    with factory() as channel:
        kernel = ensure_kernel(channel, seed_to_key_fn, say)
        if backup_path:
            say("Backing up the current tune first (strongly recommended)...")
            out = bytearray()
            for addr in range(0, FLASH_SIZE, READ_PAGE):
                if stop():
                    raise SubaruError("Stopped before flashing; no writing was done.")
                out += kernel.read_area(addr, min(READ_PAGE, FLASH_SIZE - addr))
                if (addr & 0x3FFFF) == 0:
                    say(f"Backup: reading 0x{addr:06X}...")
            with open(backup_path, "wb") as fh:
                fh.write(out)
            say(f"Backup saved ({len(out)} bytes). Now flashing.")
        todo = changed_blocks(kernel, new_image)
        # Protect the boot area unless the user opted in. A differing boot block
        # that we refuse to write is reported, so the UI can warn that the
        # flashed ROM won't fully match the file there.
        skipped_boot = [b for b in todo if b in BOOT_BLOCKS]
        if not write_boot:
            todo = [b for b in todo if b not in BOOT_BLOCKS]
            if skipped_boot:
                say(f"Boot area differs ({', '.join('0x%06X' % b for b in skipped_boot)}) "
                    f"but is left untouched (turn on 'write boot area' to include it).")
        if not todo:
            msg = "The ECU already matches the file; nothing to flash."
            if skipped_boot and not write_boot:
                msg = ("Only the boot area differs, and that is left untouched by default. "
                       "Nothing was written.")
            say(msg)
            return {"written": [], "skipped_boot": skipped_boot, "skipped": "all"}
        changed = len(todo)
        # Recoverability: the ECU decides at power-up whether to run the app by
        # reading the app-entry vectors at the top of flash (VECTOR_BLOCK). If a
        # cut leaves those valid but the rest half-written, it jumps in and
        # hangs. So we always cycle VECTOR_BLOCK on a real flash -- erase it
        # FIRST (blanking the vectors) and write it LAST (re-arming the app) --
        # even when it didn't change, so any interrupted flash stays in the
        # recoverable "app missing -> wait for power-up" state. VECTOR_BLOCK is
        # never a boot block, so this doesn't touch the protected boot area.
        if VECTOR_BLOCK not in todo:
            todo.append(VECTOR_BLOCK)
        # Order: other blocks first, boot block (0x0000) next, VECTOR_BLOCK last.
        todo.sort(key=lambda a: (a == VECTOR_BLOCK, a == 0x0000, a))
        say(f"{changed} of {len(FBLOCKS) - 1} blocks differ; flashing those "
            f"(the app markers at 0x{VECTOR_BLOCK:06X} are blanked first and "
            f"restored last so an interrupted flash stays recoverable).")
        written_bytes = [0]
        kernel.flash_enable()
        done = []
        try:
            # Blank the app-entry vectors up front so the ECU is in the
            # recoverable state for the whole flash.
            say(f"Blanking the app markers first (erase 0x{VECTOR_BLOCK:06X})...")
            kernel.erase_block(VECTOR_BLOCK)
            pre_erased = {VECTOR_BLOCK}
            for start in todo:
                end = FBLOCKS[FBLOCKS.index(start) + 1]
                # Stop only BETWEEN blocks: a half-written block is the one
                # thing we never leave behind. A stop here is safe -- the
                # vectors are still blank (or not yet re-armed), so the ECU
                # stays recoverable and a re-run resumes.
                if stop() and start != 0x0000:
                    raise SubaruError("Stopped between blocks at your request.")
                if start not in pre_erased:
                    say(f"Erasing 0x{start:06X}...")
                    kernel.erase_block(start)
                for off in range(start, end, WRITE_CHUNK):
                    chunk = new_image[off:min(off + WRITE_CHUNK, end)]
                    kernel.write_block(off, chunk)
                    written_bytes[0] += len(chunk)
                    progress(len(chunk))       # incremental bytes (UI accumulates)
                want = zlib.crc32(new_image[start:end]) & 0xFFFFFFFF
                if kernel.crc32(start, end - start) != want:
                    raise SubaruError(f"block 0x{start:06X} did not verify after writing")
                done.append(start)
                say(f"Block 0x{start:06X} written and verified.")
        except Exception as exc:  # noqa: BLE001
            raise SubaruError(
                f"Flashing stopped after {len(done)}/{len(todo)} blocks "
                f"({', '.join('0x%06X' % b for b in done) or 'none'} done). "
                f"The kernel is still running, so running the flash again "
                f"resumes from here. Cause: {exc}") from exc
        finally:
            try:
                kernel.flash_disable()
            except Exception:  # noqa: BLE001
                pass
        if skipped_boot and not write_boot:
            say(f"Done. The boot area ({', '.join('0x%06X' % b for b in skipped_boot)}) was left "
                f"as it is; the rest is written and verified.")
        else:
            say("Flash finished and verified.")
        return {"written": done, "skipped_boot": skipped_boot, "skipped": []}


def wait_for_powerup_flash(device, new_image, backup_path=None, write_boot=False,
                           pins=None, on_status=None, on_progress=None,
                           should_stop=None, conn_factory=None, seed_to_key_fn=None,
                           attempts=400):
    """Recover an ECU that an interrupted flash left hanging, then flash it.

    A cut mid-write can leave the ECU jumping into a half-written application
    and hanging; the only way back is to catch it in a short window at power-up
    with the stage-1 handshake (extended id 0xFFFFE, frame FF 86 00...). This
    spams that frame while repeatedly trying to open the programming session,
    so it lands in the window as the user cycles the ignition. Once the ECU
    answers from its boot loader, it runs the normal flash (which itself keeps
    the recoverable ordering, so a second cut is still catchable).

    The user must turn the ignition OFF then ON (or reconnect ECU power) when
    asked. NEVER TESTED on a car.
    """
    from ..protocols.subaru import BootstrapClient, send_stage1_probe, SubaruError
    say = on_status or (lambda m: None)
    stop = should_stop or (lambda: False)
    factory = conn_factory or (lambda: _CanConnection(device, pins))
    key_fn = seed_to_key_fn or seed_to_key
    if kernel_image() is None:
        raise NotBuiltYet(NO_KERNEL_TEXT)
    say(NEVER_TESTED_NOTE)
    say("Recovery mode: turn the ignition OFF, then ON (or reconnect ECU "
        "power). NoDiCE will catch the ECU in the moment it powers up.")
    with factory() as channel:
        caught = False
        for _ in range(attempts):
            if stop():
                raise SubaruError("Recovery stopped before the ECU was caught.")
            send_stage1_probe(channel)
            boot = BootstrapClient(channel, key_fn, timeout_ms=60)
            try:
                boot.start_session()
                caught = True
                break
            except SubaruError:
                continue
        if not caught:
            raise SubaruError(
                "Couldn't catch the ECU at power-up. Check the cable is on "
                "HS-CAN and that power is really being cycled, then run "
                "recovery again -- keep cycling the ignition while it tries.")
        say("Caught the ECU in its boot loader. Flashing now...")
    return flash_firmware(device, new_image, backup_path=backup_path,
                          write_boot=write_boot, pins=pins, on_status=on_status,
                          on_progress=on_progress, should_stop=should_stop,
                          conn_factory=conn_factory, seed_to_key_fn=seed_to_key_fn)


# ---------------------------------------------------------------------------
# External EEPROM (immobiliser / VIN / adaptation) -- for cloning an ECU
# ---------------------------------------------------------------------------
# The Denso ECU keeps the immobiliser/ISN, VIN and adaptation in a SEPARATE
# external Microwire 93Cxx EEPROM, not in the flash. A clone onto a spare ECU
# has to copy this chip too, or the spare won't start the car.
#
# The EEPROM wiring (which SCI the chip hangs off, and which port pin is its
# chip-select) is board-specific, so driving the wrong output pin on a live car
# could fire an injector, coil or relay. We therefore DON'T trust the CAL name
# (a custom tune can carry any ID); instead we look in the ECU's OWN flash for
# the exact EEPROM driver code + pin setup we have traced, and allow EEPROM work
# only when it is present, once. Otherwise we STOP and say why.
#
# The signature below is the driver's literal pool: the on-chip addresses it
# uses (SCI3 0x..F018, port J 0x..F76C) and the set-pin helper (0x..E6E4),
# taken from the traced AE5L600L ROM (Ghidra, file offset 0x6800). It is present
# and identical in AE5L500L (the whole ~3.3 KB driver region matches byte for
# byte), and a calibration tune leaves this low ROM untouched, so the same
# signature identifies the wiring on any 2013 WRX ROM that really has it. If a
# board used a different pin, this exact code could not be there.
EEPROM_WIRING_SIGNATURES = (
    (bytes.fromhex("64f27f084f26000b000900e00080f018f01af01ef01900fc"
                   "00faf76c000be81c000be82c0000e6e4"),
     "SCI3 + chip-select PJ2 (2013 WRX Denso)"),
)
# Where in the flash to look (the driver sits in low ROM; a tune doesn't move
# it). Kept small so the gate is a quick read, not a whole-flash read.
EEPROM_SIG_WINDOW = (0x00000, 0x10000)
# Known-traced families, for messages only -- NOT the gate (the signature is).
TRACED_EEPROM_CALS = frozenset({"AE5L500L", "AE5L600L"})

EEPROM_UNTRACED_TEXT = (
    "NoDiCE didn't find the EEPROM driver wiring it has traced in this ECU's "
    "flash (calibration {cal}), so it won't touch the EEPROM -- it won't guess "
    "which pin is the chip-select on a live ECU. EEPROM read/write/clone is "
    "turned off for this ECU; the flash read and write are unaffected. The "
    "traced wiring is known for the 2013 WRX (AE5L500L/AE5L600L and tunes based "
    "on them); another ROM has to be traced and its signature added first."
)


def eeprom_wiring(flash_bytes):
    """Return the traced EEPROM wiring descriptor if `flash_bytes` contains
    exactly one known driver signature, else None (absent, or ambiguous). This
    is the gate: it works on a live ECU's flash or on a saved read, and it keys
    off the ECU's OWN code, not its CAL name."""
    flash_bytes = bytes(flash_bytes)
    found = None
    for sig, desc in EEPROM_WIRING_SIGNATURES:
        n = flash_bytes.count(sig)
        if n == 1:
            if found is not None:
                return None                  # two different signatures: ambiguous
            found = desc
        elif n > 1:
            return None                      # same signature twice: ambiguous
    return found


def eeprom_supported_in_file(path):
    """(ok, reason) for a saved flash read -- so NoDiCE can tell offline, before
    touching any chip, whether this ECU's EEPROM can be cloned."""
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError as exc:
        return False, f"couldn't read {path}: {exc}"
    desc = eeprom_wiring(data)
    if desc:
        return True, f"EEPROM wiring recognised ({desc})."
    cal = data[CAL_ID_ADDR:CAL_ID_ADDR + CAL_ID_LEN].decode("latin-1", "replace").strip("\x00").strip()
    return False, EEPROM_UNTRACED_TEXT.format(cal=cal or "unknown")


def _gate_eeprom(kernel, on_status=None):
    """Refuse (NotBuiltYet) unless the connected ECU's own flash carries a traced
    EEPROM driver signature. Reads just the low-ROM window where the driver
    lives. Uses the software on the ECU in front of us right now."""
    say = on_status or (lambda m: None)
    lo, hi = EEPROM_SIG_WINDOW
    window = bytearray()
    for addr in range(lo, hi, READ_PAGE):
        window += kernel.read_area(addr, min(READ_PAGE, hi - addr))
    desc = eeprom_wiring(window)
    if not desc:
        cal = kernel.read_area(CAL_ID_ADDR, CAL_ID_LEN).decode("latin-1", "replace").strip("\x00").strip()
        raise NotBuiltYet(EEPROM_UNTRACED_TEXT.format(cal=cal or "unknown"))
    say(f"EEPROM wiring recognised in this ECU's flash ({desc}).")
    return desc


def read_eeprom(device, cal_id, pins=None, on_status=None, conn_factory=None,
                seed_to_key_fn=None):
    """Read the whole external EEPROM through the kernel and return its bytes.
    Refused (NotBuiltYet) unless the connected ECU's own flash carries a traced
    EEPROM driver signature. `cal_id` is for messages only. Read-only.
    """
    from ..protocols.subaru import SubaruError
    say = on_status or (lambda m: None)
    factory = conn_factory or (lambda: _CanConnection(device, pins))
    say(NEVER_TESTED_NOTE)
    with factory() as channel:
        kernel = ensure_kernel(channel, seed_to_key_fn, say)
        _gate_eeprom(kernel, say)            # refuse unless the wiring is traced
        size = kernel.eeprom_info()
        if not size:
            raise SubaruError(
                "The kernel found no EEPROM on the traced wiring. Nothing was "
                "read. (On a car this means the chip or its wiring differs from "
                "what was traced -- don't force it.)")
        say(f"Reading the EEPROM ({size} bytes)...")
        data = kernel.eeprom_read(0, size)
        if len(data) != size:
            raise SubaruError(
                f"short EEPROM read ({len(data)} of {size} bytes); nothing saved")
        say("EEPROM read finished.")
        return bytes(data)


def write_eeprom(device, cal_id, data, pins=None, on_status=None,
                 conn_factory=None, seed_to_key_fn=None, backup_path=None):
    """Write `data` to the external EEPROM through the kernel. The kernel reads
    every byte back and compares; this also re-reads the whole chip afterwards
    and checks it matches. Refused unless the connected ECU's own flash carries
    a traced EEPROM driver signature.

    If `backup_path` is given, the chip's CURRENT contents are read and saved
    there FIRST (so a donor's own immobiliser data can be put back). Strongly
    recommended when writing to a donor; offered by the UI, never forced.

    `cal_id` is for messages only.
    """
    from ..protocols.subaru import SubaruError
    say = on_status or (lambda m: None)
    factory = conn_factory or (lambda: _CanConnection(device, pins))
    data = bytes(data)
    say(NEVER_TESTED_NOTE)
    with factory() as channel:
        kernel = ensure_kernel(channel, seed_to_key_fn, say)
        _gate_eeprom(kernel, say)            # refuse unless the wiring is traced
        size = kernel.eeprom_info()
        if not size:
            raise SubaruError(
                "The kernel found no EEPROM on the traced wiring; nothing was "
                "written.")
        if len(data) != size:
            raise SubaruError(
                f"this EEPROM holds {size} bytes but the file is {len(data)}; "
                "nothing was written (wrong file or wrong chip).")
        if backup_path:
            say("Saving this ECU's current EEPROM first (the undo)...")
            current = kernel.eeprom_read(0, size)
            with open(backup_path, "wb") as fh:
                fh.write(current)
            say(f"EEPROM backup saved ({len(current)} bytes). Now writing.")
        kernel.eeprom_write(0, data)         # kernel verifies each byte on write
        check = kernel.eeprom_read(0, size)  # whole-chip read-back
        if bytes(check) != data:
            raise SubaruError(
                "the EEPROM did not read back the same after writing; it may be "
                "partly written -- do not rely on it.")
        say("EEPROM written and verified.")
        return {"written": size}


def write_clone(device, cal_id, flash_image, eeprom_data, pins=None,
                on_status=None, on_progress=None, should_stop=None,
                conn_factory=None, seed_to_key_fn=None,
                eeprom_backup_path=None, flash_backup_path=None, write_boot=False):
    """Write a clone (flash + EEPROM read from a good ECU) onto the connected
    spare ECU: EEPROM first (backing up the spare's own EEPROM), then the flash.
    Both are read back and verified. The EEPROM write is refused unless the
    spare's OWN flash carries a traced EEPROM driver signature (checked inside
    write_eeprom, on the ECU in front of us now -- a spare may run a different
    version than the donor file). `cal_id` is for messages only.

    The boot area may differ between the good ECU and the spare; by default it
    is left untouched (write_boot to include it) and any difference is reported,
    because a clone of a different hardware revision can carry a boot area the
    spare shouldn't run.
    """
    say = on_status or (lambda m: None)
    say("Cloning onto the spare ECU: EEPROM first, then the flash.")
    write_eeprom(device, cal_id, eeprom_data, pins=pins, on_status=say,
                 conn_factory=conn_factory, seed_to_key_fn=seed_to_key_fn,
                 backup_path=eeprom_backup_path)
    result = flash_firmware(device, flash_image, backup_path=flash_backup_path,
                            write_boot=write_boot, pins=pins, on_status=say,
                            on_progress=on_progress, should_stop=should_stop,
                            conn_factory=conn_factory, seed_to_key_fn=seed_to_key_fn)
    if result.get("skipped_boot") and not write_boot:
        say("Clone written. The spare's boot area was left as it is; if the "
            "spare came from a different ECU revision that is usually what you "
            "want. Turn on 'write boot area' only if you mean to copy it too.")
    else:
        say("Clone written and verified (flash + EEPROM).")
    return result


class _CanConnection:
    """Context manager: opens the adapter with an 11-bit CAN channel and yields
    the raw CanChannel for kernel work (upload + read/flash)."""

    def __init__(self, device, pins=None):
        self.device = device
        self.pins = pins
        self._lib = self._ch = None

    def __enter__(self):
        from .. import j2534
        from ..j2534 import constants as c
        from ..can.channel import J2534CanChannel
        from ..protocols.subaru import BAUD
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
        return J2534CanChannel(self._ch)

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
