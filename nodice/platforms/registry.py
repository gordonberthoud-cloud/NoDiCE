"""Car platforms, as listed in the old tool's v1.5.0 UI ("Car Platform").

Only P1 (D2 over CAN, Bosch ME9.0 ECM) has been read, flashed and logged on a
real car. The others say plainly that they were never tested.
"""

PLATFORMS = [
    "P1", "P1_UDS", "P2", "P2_250", "P2_UDS", "P80", "P3", "SPA",
    "Ford_KWP", "Ford_UDS", "Ford_S197", "Haval_UDS", "VAG", "VAG_MED91", "VAG_MED912",
    "Subaru",
]
DEFAULT = "P1"

# How the platform list is shown (Gordon, 2026-12-14): grouped by maker, with
# names that say what each is for. The keys above stay the same (they're
# saved in settings and .ecu files); only what you see changes.
GROUPS = [
    ("Volvo", ["P1", "P1_UDS", "P2", "P2_250", "P2_UDS", "P80", "P3", "SPA"]),
    ("Ford", ["Ford_KWP", "Ford_UDS", "Ford_S197"]),
    ("VW / Audi (VAG)", ["VAG", "VAG_MED91", "VAG_MED912"]),
    ("Haval / GWM", ["Haval_UDS"]),
    ("Subaru", ["Subaru"]),
]
LABELS = {
    "P1": "P1 (D2 over CAN)",
    "P1_UDS": "P1 UDS",
    "P2": "P2 (D2 over CAN)",
    "P2_250": "P2 (250k CAN)",
    "P2_UDS": "P2 UDS",
    "P80": "P80 (250k CAN)",
    "P3": "P3 (UDS)",
    "SPA": "SPA (UDS)",
    "Ford_KWP": "Ford KWP2000",
    "Ford_UDS": "Ford UDS (European Fords)",
    "Ford_S197": "Ford S197 Mustang 4.6 (2005-10)",
    "VAG": "VAG TP2.0 (EDC17 diesel)",
    "VAG_MED91": "VAG TP2.0 MED9.1 (petrol)",
    "VAG_MED912": "VAG TP2.0 MED9.1.2 (petrol)",
    "Haval_UDS": "Haval UDS",
    "Subaru": "Subaru (Denso SH7058, CAN)",
}


def label(platform):
    """The name shown for a platform key."""
    return LABELS.get(platform, platform)


def group_of(platform):
    for name, keys in GROUPS:
        if platform in keys:
            return name
    return "Other"
SUPPORTED = {"P1"}
# Platforms where NoDiCE's read AND flash have been proven on a real car.
TESTED = {"P1"}
# Measured whole-flash read time (minutes) on a real car, per platform.
READ_MINUTES = {"P1": 49}      # P1 ME9.0, v0.3.8, 2026-12-04
READ_BYTES = {"P1": 0x1D0000}  # the bytes that read covers
# Platforms with an A2L built into NoDiCE (see nodice/autoport.py).
BUILTIN_A2L = {"P1"}


# HS CAN speed each platform's ECM normally talks at ("Default" in the
# CAN Baud Rate dropdown). P2_250 and P80 use 250k; the rest 500k.
DEFAULT_BAUD = {"P2_250": 250000, "P80": 250000}


def default_baud(platform):
    return DEFAULT_BAUD.get(platform, 500000)


def tested(platform):
    return platform in TESTED


UNTESTED_TEXT = ("NoDiCE has NEVER been tested on {p}.\n\n"
                 "Its protocol for this platform comes from other open-source work and has not been "
                 "tried AT ALL on a {p} car: not a read, not a flash. It may not work, and a flash that "
                 "goes wrong can leave the ECU unable to start until it's recovered.\n\n"
                 "Only use it with a backup ECU or a proven recovery method.")


def estimate_read_minutes(platform, nbytes):
    """Rough read time from a measured whole read, or None if never measured."""
    mins, full = READ_MINUTES.get(platform), READ_BYTES.get(platform)
    if not mins or not full:
        return None
    return max(1, round(mins * nbytes / full))


# ---------------------------------------------------------------------------
# Per-platform capabilities and modules -- what the UI shows for each platform.
#
# Gordon's rule: only features that apply to the SELECTED platform are visible.
# A capability here means "this platform has this kind of feature", not "NoDiCE
# has proven it on a car" (that is SUPPORTED/TESTED). The sidebar and each page
# ask has_cap() to decide what to show; the action itself still checks
# supported() before touching a car.
#
# Capabilities:
#   read       read ECU/module memory
#   flash      write ECU memory
#   checksum   checksum tables (P1 petrol ME9, P2 / P80 petrol ME7)
#   logger     live value logging
#   obd        legislated OBD-II DTCs / readiness / freeze frame
#   d2dtc      Volvo D2 trouble codes on modules (AE 11 / AF 11)
#   dimclock   set the dashboard clock
#   dimset     dashboard display settings (units, clock format, tests)
#   config     read + decode VIN / vehicle configuration from the CEM
#   carconfig  the Car Config page (full plain-English CEM config decode)
#   tcu        automatic gearbox computer: AW55 live values + read + flash, TF-80SC read -- never tested
#   pin        PIN / security-access page
# The CAN sniffer is always available and is not gated.
# `carconfig` is D2-only: the full option decode reads the CEM with the D2
# identity service (B9 FC). The option names are the P1 family's (S40/V50/C30/
# C70); other D2 Volvos read the same way but can differ, which the page says.

_D2_CAPS = {"read", "flash", "logger", "obd", "d2dtc", "dimclock", "dimset", "config", "carconfig"}
_UDS_CAPS = {"read", "flash", "logger", "obd", "config"}
# The PIN page only appears, and only works, where NoDiCE can actually recover a
# security PIN: the Volvo UDS platforms (P1_UDS/P2_UDS/P3/SPA). Those use a
# seed/key login whose key is the Volvo algorithm over a 5-byte car PIN, so the
# page can brute-force it. D2 cars have no seed/key login at all (nothing to
# crack); Ford/Haval UDS and VAG use different, unknown key maths. So none of
# those show the page.
_VOLVO_UDS_CAPS = _UDS_CAPS | {"pin"}

CAPS = {
    "P1":        _D2_CAPS | {"checksum", "haldex", "tcu"},   # petrol ME9: checksum tables too; passive Haldex log; AW55 TCU
    "P2":        _D2_CAPS | {"checksum", "tcu"},              # petrol ME7: its own checksum table; AW55/TF-80SC TCU
    "P2_250":    _D2_CAPS | {"checksum", "tcu"},
    "P80":       {"read", "flash", "checksum", "logger", "d2dtc", "config", "tcu"},   # oldest; no legislated OBD
    "P1_UDS":    _VOLVO_UDS_CAPS,
    "P2_UDS":    _VOLVO_UDS_CAPS,
    "P3":        _VOLVO_UDS_CAPS,
    "SPA":       _VOLVO_UDS_CAPS,
    "Ford_KWP":  {"read", "flash", "obd"},
    "Ford_UDS":  _UDS_CAPS,
    # 2005-2010 Mustang PCM: identify + generic OBD-II codes (step 1) and
    # OBD-II / Ford mode 22 logging (step 2). read/flash arrive with later
    # steps (nodice/platforms/ford_s197.py).
    "Ford_S197": {"obd", "logger"},
    "Haval_UDS": _UDS_CAPS,
    "VAG":       {"read", "flash", "logger"},   # EDC17 diesel: RAM logging over TP2.0
    "VAG_MED91": {"read", "flash"},
    "VAG_MED912": {"read", "flash"},
    # Subaru Denso SH7058 over CAN. Logging + identify work in the stock ECU;
    # read/flash need a RAM kernel that isn't built yet (platforms/subaru.py),
    # so they show but stop with a plain message before any car traffic. The
    # SH7058 checksum table is handled (checksums_subaru.py) but not surfaced
    # as a tool until flashing is wired, so "checksum" is not a cap yet.
    "Subaru": {"read", "flash", "logger", "obd"},
}


def has_cap(platform, cap):
    """Does the selected platform have this kind of feature (for UI visibility)?"""
    return cap in CAPS.get(platform, set())


# Platforms whose security PIN the PIN page can brute-force: Volvo UDS, which
# use the Volvo seed/key algorithm (nodice.protocols.security.volvo_uds_key).
PIN_PLATFORMS = {"P1_UDS", "P2_UDS", "P3", "SPA"}


def pin_crackable(platform):
    """True where the PIN page can recover the security PIN (Volvo UDS seed/key).
    Matches has_cap(platform, 'pin')."""
    return platform in PIN_PLATFORMS


# Which protocol stack each platform talks. This is metadata the UI uses to say
# how a platform works and to pick the right client once a platform is proven;
# the car actions themselves stay gated by supported() (P1 only) until each
# stack has been tried on a real car.
#   d2    Volvo proprietary D2 over CAN  (nodice.protocols.d2)       -- P1, P2, P80
#   uds   ISO 14229 over ISO-TP          (nodice.protocols.uds)      -- *_UDS, P3, SPA
#   kwp   KWP2000 over ISO-TP            (nodice.protocols.kwp)      -- Ford_KWP
#   tp20  KWP2000 over VAG TP2.0         (nodice.protocols.tp20)     -- VAG
#   ford  pre-UDS Ford CAN PCM, 11-bit 0x7E0/0x7E8 (platforms/ford_s197) -- Ford_S197
PROTOCOL = {
    "P1": "d2", "P2": "d2", "P2_250": "d2", "P80": "d2",
    "P1_UDS": "uds", "P2_UDS": "uds", "P3": "uds", "SPA": "uds",
    "Ford_UDS": "uds", "Haval_UDS": "uds",
    "Ford_KWP": "kwp",
    "Ford_S197": "ford",
    "VAG": "tp20", "VAG_MED91": "tp20", "VAG_MED912": "tp20",
    "Subaru": "subaru",
}


def protocol(platform):
    """The protocol stack a platform uses: 'd2', 'uds', 'kwp', 'tp20' or 'ford'."""
    return PROTOCOL.get(platform, "d2")


# D2 modules that answer trouble-code requests, per platform. Each entry is
# (address, label, bus) with bus "hs" (engine, 500k/250k) or "ms" (body, 125k).
# Addresses are the old tool's D2ECUType values; buses are from its data.yaml
# ("P1x (D2) - Elsys 1"): TCM 0x6E, DEM 0x1A, CEM 0x50 and ECM 0x7A sit on CAN HS, while
# SRS 0x58, CCM 0x29 and DIM 0x51 sit on CAN MS. A module that isn't fitted
# just doesn't answer -- the read reports that plainly rather than failing.
_P1_DTC_MODULES = [
    (0x7A, "Engine (ECM)", "hs"),
    (0x6E, "Transmission (TCM)", "hs"),
    (0x1A, "AWD / Haldex (DEM)", "hs"),
    (0x50, "Central electronics (CEM)", "hs"),
    (0x58, "Airbag (SRS)", "ms"),
    (0x29, "Climate (CCM)", "ms"),
    (0x51, "Dashboard (DIM)", "ms"),
]

DTC_MODULES = {
    "P1": _P1_DTC_MODULES,
    "P2": _P1_DTC_MODULES,
    "P2_250": _P1_DTC_MODULES,
    "P80": _P1_DTC_MODULES,
}


def dtc_modules(platform):
    """D2 modules to offer in the trouble-code module picker, or [] if none."""
    return DTC_MODULES.get(platform, [])


def supported(platform):
    return platform in SUPPORTED


def unsupported_message(platform):
    return (f"NoDiCE can't talk to {label(platform)} cars yet. Reading, flashing, logging and the other car "
            "actions only work on P1 (D2 over CAN, ME9.0) for now. The CAN tab works on any car.")
