"""Bosch EDC17 (VAG) read profile -- candidate facts for the TP2.0 read path.

This is step one of the slow EDC17/TP2.0 flasher: read-only. The goal is to
prove the transport (TP2.0 session + KWP2000 service layer, security unlock,
read-out) against a real car and a known-good read of the owner's OWN ECU,
NOT to write anything yet.

NOTHING here has been tried on a car. The numbers below are a STARTING POINT
drawn from public descriptions of EDC17 (a Bosch Tricore ECU reached over the
VAG TP2.0 diagnostic session) -- they are deliberately conservative and are
expected to be corrected once the owner's stock/decoded file and a bench read
are available to validate against. Treat every value here as unverified.

References (read for approach only, no code copied):
  - ISO 14230 (KWP2000) and the VAG TP2.0 transport (nodice/protocols/tp20.py).
  - Public EDC17 flash write-ups (e.g. bri3d/VW_Flash for the sibling Simos
    platform) describe the block layout; the EDC17 map differs per variant and
    must be confirmed from the owner's file.
"""

# TP2.0 logical module address of the engine ECU (the "01 Engine" channel).
ENGINE_MODULE = 0x01

# KWP readECUIdentification option bytes worth trying for the VW part number /
# system name. 0x80 is the generic record; VAG ECUs also answer specific
# option bytes. The identify step tries 0x80 and reports whatever comes back.
IDENT_OPTIONS = (0x80, 0x9B, 0x91)

# Candidate whole-flash read: EDC17 on these cars is a 4 MB Tricore part, but
# the memory-mapped flash and the addressing the ECU accepts over the upload
# service are NOT confirmed. Left as None so the UI does NOT offer a one-click
# "whole" read for EDC17 until a validated map exists. Until then, read small
# known ranges by custom address to prove the transport.
WHOLE_READ_REGIONS = None
FULL_IMAGE_SIZE = None

# A tiny, safe probe read to confirm the upload service answers at all. Reading
# a few bytes can't harm the ECU; it just proves TP2.0 + KWP upload works end to
# end before anyone attempts a larger read. Address is a guess to be confirmed.
PROBE_ADDRESS = 0x000000
PROBE_SIZE = 0x10

NOTES = (
    "EDC17 read is NEVER TESTED. Prove it in stages on a car you can recover: "
    "(1) identify (part number), (2) a few-byte probe read, (3) a full read, "
    "then compare that read byte-for-byte against the owner's known-good file "
    "before trusting it. No writing at this stage."
)


# ---------------------------------------------------------------------------
# Logger channels (RAM measurement addresses)
# ---------------------------------------------------------------------------
# NoDiCE ships a RAM-channel list for the coworker's C1152 ECU (Bosch
# 1037544704, 2.0 TDI CJAA). It was recovered OFFLINE, with no live car, by
# matching the code around each RAM access in a reference C908 map pack
# (03L906019DA, SW 1037508370) against the C1152 flash, then porting the
# addresses. There is no A2L for this ECU, so these addresses are NOT from the
# manufacturer -- each carries a confidence tier (the `match` field), measured
# by hiding known channels and re-finding them:
#
#   confirmed  the code around the access matches uniquely in both builds
#   likely     a strong single match, or interpolated right next to a confirmed
#              channel (<0x20 bytes): ~80-90% land exactly right
#   tentative  interpolated across a 0x20-0x100 gap: ~40-60% right -- a lead to
#              check on the car, not a fact
#
# Reading these live over TP2.0 (KWP2000 Read Memory By Address 0x23) is NEVER
# TESTED and some EDC17 restrict 0x23 at runtime. Treat a value that doesn't
# make sense as a wrong address, confirm it on the car, and Edit it by hand.

import csv as _csv
import gzip as _gzip
import os as _os

CHANNELS_FILE = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)),
                              "..", "data", "edc17", "c1152_channels.csv.gz")

# Confidence tiers worth showing in the picker, best first.
CHANNEL_TIERS = ("confirmed", "likely", "tentative")


def channels_available():
    return _os.path.isfile(CHANNELS_FILE)


def load_channels():
    """The bundled C1152 RAM channels as LogParameters, newest-match first.

    Each parameter's `match` holds its confidence tier and `source_addr` the
    reference-file address it was ported from. Returns [] if the list is
    missing. Never touches a car.
    """
    from ..logging_params import LogParameter
    if not channels_available():
        return []
    out = []
    with _gzip.open(CHANNELS_FILE, "rt", newline="", encoding="utf-8") as fh:
        for row in _csv.DictReader(fh):
            addr = (row.get("c1152_addr") or "").strip()
            if not addr:
                continue
            try:
                out.append(LogParameter(
                    name=(row.get("name") or "").strip(),
                    addr=int(addr, 16),
                    size=int(row.get("size") or 1),
                    data_type=("float" if (row.get("data_type") or "").strip() == "float" else "int"),
                    unit=(row.get("unit") or "").strip(),
                    is_signed=(str(row.get("signed") or "0").strip() == "1"),
                    factor=float(row.get("factor") or 1.0),
                    offset=float(row.get("offset") or 0.0),
                    match=(row.get("confidence") or "").strip(),
                    source_addr=(int(row["c908_addr"], 16) if (row.get("c908_addr") or "").strip() else None),
                    description=f"EDC17 C1152 ({(row.get('confidence') or '').strip()})",
                ))
            except (ValueError, KeyError):
                continue
    return out
