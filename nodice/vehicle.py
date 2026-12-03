"""Make sense of the car's VIN.

The VIN request itself (CEM 0x50, service B9 FB) and the VIN -> platform rule
are both from the old tool: D2Messages::requestVIN and getPlatfromFromVIN()
in Util.cpp. The old CLI defined them but never wired them to a command; here
they power the read-only "Read VIN" button.
"""

import re

# VINs never use I, O or Q.
_VIN_RE = re.compile(r"[A-HJ-NPR-Z0-9]{17}")


def decode_vin(raw):
    """Find the 17-character VIN in a raw D2 reply; None if there isn't one."""
    text = "".join(chr(b) if 32 <= b < 127 else " " for b in bytes(raw))
    match = _VIN_RE.search(text.upper())
    return match.group(0) if match else None


def platform_from_vin(vin):
    """Volvo platform from the VIN, per the old tool's getPlatfromFromVIN()."""
    if not vin or not vin.startswith("YV1") or len(vin) < 4:
        return None
    return {
        "A": "P3", "B": "P3",
        "L": "P80",
        "T": "P2", "R": "P2", "S": "P2", "C": "P2",
        "M": "P1",
    }.get(vin[3])
