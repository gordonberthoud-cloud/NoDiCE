"""Car platforms, as listed in the old tool's v1.5.0 UI ("Car Platform").

Only P1 (D2 over CAN, Bosch ME9.0 ECM) can be read, flashed and logged by
NoDiCE today. The others are listed so the choice is there (and the Logger
can keep an A2L for each), but car actions say plainly they aren't supported.
"""

PLATFORMS = [
    "P1", "P1_UDS", "P2", "P2_250", "P2_UDS", "P80", "P3", "SPA",
    "Ford_KWP", "Ford_UDS", "Haval_UDS", "VAG", "VAG_MED91", "VAG_MED912",
]
DEFAULT = "P1"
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


def supported(platform):
    return platform in SUPPORTED


def unsupported_message(platform):
    return (f"NoDiCE can't talk to {platform} cars yet. Reading, flashing, logging and the other car "
            "actions only work on P1 (D2 over CAN, ME9.0) for now. The CAN tab works on any car.")
