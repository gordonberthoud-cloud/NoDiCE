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
