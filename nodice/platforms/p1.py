"""P1 platform (non-UDS) — Gordon's car. Bosch ME9.0 engine ECU.

Confirmed from the old tool: P1 speaks the D2 protocol over raw 29-bit CAN at
500 kbit/s, on one fixed identifier (0xFFFFE). The engine ECU (ECM) answers at
D2 address 0x7A.

The channel-opening sequence below is ported from the old tool's openChannel()
(Util.cpp): connect CAN with the 29-bit flag, then set the data rate, turn
loopback off, and set the bit sample point. That last value was 80 for a
500 kbit/s bus in the old code.

Dual-CAN note: Gordon's adapter (MongoosePro clone) has two CAN transceivers
because his car routes the ECM on a specific bus. Standard J2534 connects to
the adapter's default CAN pins; if we don't see the ECM there, the adapter may
need a pin/channel selection. That's the first thing to check on-car, so the
sniffer prints whatever it sees regardless of identifier.
"""

import os

from .. import j2534
from ..j2534 import constants as c
from ..can.channel import J2534CanChannel

# Bus parameters for P1.
PROTOCOL = c.CAN
BAUDRATE = 500000
EXTENDED_IDS = True
BIT_SAMPLE_POINT = 80  # old tool used 80 at 500k, 68 otherwise

# D2 engine ECU address on P1.
ECM_ADDRESS = 0x7A


# Dual-CAN pin presets for the J1962 (OBD) connector. The MongoosePro has two
# CAN transceivers; which physical pins reach the ECM varies, so we let the UI
# pick. The value packs two pin numbers (high byte, low byte). 0x060E is the
# standard CAN pins 6 and 14; 0x030B is the alternate pins 3 and 11.
PINS_DEFAULT = None          # let the adapter use its default CAN pins
PINS_6_14 = 0x060E
PINS_3_11 = 0x030B

PIN_CHOICES = [
    ("Default (adapter decides)", PINS_DEFAULT),
    ("CAN pins 6 + 14 (standard HS-CAN)", PINS_6_14),
    ("CAN pins 3 + 11 (alternate)", PINS_3_11),
]


# CAN speeds a J2534 adapter accepts for CAN. The old UI also listed 57600,
# 38400, 19200 and 9600, but those are K-line speeds: CAN can't run at them.
CAN_BAUDRATES = (500000, 250000, 125000)


def sample_point_for(baud):
    """Bit sample point the old tool used: 80% at 500k, 68% otherwise."""
    return BIT_SAMPLE_POINT if int(baud) == 500000 else 68


def open_d2_channel(library, pass_all=False, pins=PINS_DEFAULT, baudrate=None):
    """Connect a D2 (raw 29-bit CAN) channel on an opened J2534 adapter.

    `library` is an opened `j2534.J2534Library`. Returns (channel, CanChannel).

    With `pass_all=True` the receive filter lets every frame through -- used by
    the passive sniffer so we can see the whole bus. Otherwise it installs the
    same pass filter the old tool used.

    `pins` optionally selects which OBD pins the adapter's CAN uses (for the
    dual-CAN adapter); None keeps the adapter default.

    `baudrate` is the HS bus speed in bit/s; None means P1's 500000.
    """
    baud = int(baudrate or BAUDRATE)
    sample_point = sample_point_for(baud)
    if pins is None:
        # Exactly what the old tool did for P1 at 500k: plain CAN, adapter's
        # default pins (6+14 on the OBD port).
        channel = library.connect(PROTOCOL, c.CAN_29BIT_ID, baud)
    else:
        # Non-default pins need the pin-switched protocol; J1962_PINS isn't
        # valid on plain CAN. Same order as the old tool's CAN_PS path: pick
        # the pins first, then the bus parameters.
        channel = library.connect(c.CAN_PS, c.CAN_29BIT_ID, baud)
        channel.set_config([(c.J1962_PINS, pins)])
    # Port of setupChannelParameters(): data rate, loopback off, sample point.
    channel.set_config([
        (c.DATA_RATE, baud),
        (c.LOOPBACK, 0),
        (c.BIT_SAMPLE_POINT, sample_point),
    ])
    if pass_all:
        channel.start_pass_filter([0x00, 0x00, 0x00, 0x00], [0x00, 0x00, 0x00, 0x00])
    else:
        # Mirrors openChannel(): mask/pattern {0,0,0,1}.
        channel.start_pass_filter([0x00, 0x00, 0x00, 0x01], [0x00, 0x00, 0x00, 0x01])
    channel.clear_rx_buffer()
    return channel, J2534CanChannel(channel)


# ---------------------------------------------------------------------------
# Medium-speed (MS) CAN bus -- 125 kbit/s on OBD pins 3 + 11.
#
# P1 ("P1x (D2) - Elsys 1" in the old tool's data.yaml) has two buses: CAN HS
# (500k, engine ECU) and CAN MS (125k, body modules). For reading/flashing the
# old tool put BOTH buses to sleep and woke BOTH afterwards. Its low-speed
# channel (Util.cpp openLowSpeedChannel) tried a vendor protocol first, then
# fell back to the standard pin-switched CAN on pins 3+11, which is what we use.
# ---------------------------------------------------------------------------

MS_BAUDRATE = 125000
MS_BIT_SAMPLE_POINT = 68
MS_PINS = PINS_3_11


def open_ms_channel(library, pass_all=False):
    """Connect the 125k MS bus; returns (channel, CanChannel).

    `pass_all=True` lets every frame on the bus through (used by Set clock so
    its CAN log shows whether the body bus is alive and what the DIM answers);
    otherwise the old tool's two pass filters are used."""
    channel = library.connect(c.CAN_PS, c.CAN_29BIT_ID, MS_BAUDRATE)
    try:
        channel.set_config([(c.J1962_PINS, MS_PINS)])
        channel.set_config([
            (c.DATA_RATE, MS_BAUDRATE),
            (c.LOOPBACK, 0),
            (c.BIT_SAMPLE_POINT, MS_BIT_SAMPLE_POINT),
        ])
        if pass_all:
            channel.start_pass_filter([0x00, 0x00, 0x00, 0x00], [0x00, 0x00, 0x00, 0x00])
        else:
            channel.start_pass_filter([0x00, 0x00, 0x00, 0x01], [0x00, 0x00, 0x00, 0x01])
            channel.start_pass_filter([0x00, 0x00, 0x07, 0x00], [0x00, 0x00, 0x07, 0x00])
        channel.clear_rx_buffer()
    except Exception:
        # Don't leave the adapter's channel open: the Mongoose has few, and a
        # leaked one made the next open fail with "hardware is busy".
        try:
            channel.disconnect()
        except Exception:
            pass
        raise
    return channel, J2534CanChannel(channel)


def ms_bus_possible(pins):
    """The MS bus uses pins 3+11, so it can't be opened if HS already does."""
    return pins != PINS_3_11


# Secondary bootloader (SBL) for the P1 Bosch ME9.0 engine ECU.
#
# This is the "P1_ME9_SBL" the old tool carried (Volvo part 30641755, loads
# and starts at 0x7F81D0). The old CLI never actually used it: its read and
# flash commands asked for the SBL without saying "me9_p1", so it fell back to
# the P2 ME7 one (part 30653257 at 0x31C000) -- an address that doesn't exist
# on ME9.0, which is why the ECU never answered the 0x9C "set address" step.
ME9_SBL_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                             "data", "p1_me9_sbl.vbf")
ME9_SBL_ADDRESS = 0x7F81D0


def default_sbl_path(ecu_addr):
    """The built-in SBL for this ECU, or None if we don't have one."""
    return ME9_SBL_PATH if ecu_addr == ECM_ADDRESS else None

# What the P1 ME9.0 SBL will accept. Worked out by disassembling the SBL
# (PowerPC code at 0x7F81D0):
#   * commands it understands: 0x9C set address, 0xA8-0xAE write data,
#     0xB4 checksum, 0xF8 erase, 0xC8 reset (and 0x88/0x90/0xC0 passed on).
#     There is NO 0xBC "read" command -- that one only exists in the P2 ME7
#     SBL, so reading has to use the checksum trick (0x9C then 0xB4 per byte).
#   * 0x9C is only answered for addresses 0x20000-0x1FFFFF, and never for
#     0x90000-0x9FFFF. Anything else is silently ignored.
ME9_SBL_ALLOWED = (0x20000, 0x200000)        # [start, end)
ME9_SBL_BLOCKED = (0x90000, 0xA0000)         # [start, end)


def me9_sbl_range_problem(start, size):
    """Plain-English reason the ME9.0 SBL won't read this range, or None."""
    end = start + size
    lo, hi = ME9_SBL_ALLOWED
    if size <= 0:
        return "Size must be more than 0."
    if start < lo or end > hi:
        return (f"The P1 ME9.0 bootloader only gives access to 0x{lo:X}-0x{hi - 1:X}. "
                f"0x{start:X}-0x{end - 1:X} is outside that (the first 0x{lo:X} bytes are "
                "the ECU's own boot area).")
    b_lo, b_hi = ME9_SBL_BLOCKED
    if start < b_hi and end > b_lo:
        return (f"The P1 ME9.0 bootloader blocks 0x{b_lo:X}-0x{b_hi - 1:X}. "
                "Read the parts before and after it separately.")
    return None


# Flashing with the ME9.0 SBL: one erase (at 0x20000) wipes both of these, so
# a flash must always write the WHOLE program, never just a patch.
ME9_FLASH_REGIONS = ((0x20000, 0x90000), (0xA0000, 0x200000))   # [start, end)
ME9_FULL_IMAGE_SIZE = 0x200000


def me9_vbf_covers_flash(chunks):
    """True if a VBF's chunks fill both ME9.0 flash regions completely."""
    have = sorted((a, a + len(d)) for a, d in chunks)
    for lo, hi in ME9_FLASH_REGIONS:
        pos = lo
        for a, b in have:
            if a <= pos < b:
                pos = b
        if pos < hi:
            return False
    return True


# Where the stock ME9.0 SBL can erase. From its F8 handler (0x7F849C): the
# address set with 9C must be exactly 0x020000 or 0x1E0000; anything else gets
# F9 02 before anything is erased.
#   0x020000 -> erases 0x20000-0x8FFFF and 0xA0000-0x1FFFFF (whole program area)
#   0x1E0000 -> erases 0x1E0000-0x1EFFFF only
ME9_ERASE_TARGETS = {
    0x020000: ME9_FLASH_REGIONS,
    0x1E0000: ((0x1E0000, 0x1F0000),),
}
ME9_START_CHOICES = (
    ("0x020000 - whole program area (full flash)", 0x020000),
    ("0x1E0000 - only block 0x1E0000-0x1EFFFF", 0x1E0000),
)
CUSTOM_LABEL = "Custom address..."


def me9_regions_for(start):
    """[start, end) regions written for an erase at `start` with the ME9.0 SBL.

    A custom address writes from there to the end of its flash region; the
    stock SBL will refuse it (F9 02), which NoDiCE reports as a failure.
    """
    if start in ME9_ERASE_TARGETS:
        return ME9_ERASE_TARGETS[start]
    for lo, hi in ME9_FLASH_REGIONS:
        if lo <= start < hi:
            return ((start, hi),)
    raise ValueError(
        f"0x{start:X} is outside the area the ME9.0 bootloader can write "
        "(0x20000-0x8FFFF and 0xA0000-0x1FFFFF).")


def me9_flash_chunks(image, base_address=0, start=0x020000):
    """Cut a full 2 MB ME9.0 image (.bin) into the regions for this erase start.

    Raises ValueError (plain English) if the file isn't a full image.
    """
    if base_address != 0 or len(image) != ME9_FULL_IMAGE_SIZE:
        raise ValueError(
            "For the P1 ME9.0, flash a complete 2 MB (0x200000-byte) .bin that starts at "
            f"address 0 -- this one is 0x{len(image):X} bytes at 0x{base_address:X}. "
            "NoDiCE takes the part it writes from the matching place in the file.")
    return [(lo, bytes(image[lo:hi])) for lo, hi in me9_regions_for(start)]


def cut_chunks(chunks, regions):
    """Take exactly `regions` out of a file's chunks, or None if any byte is missing."""
    out = []
    for lo, hi in regions:
        buf = bytearray(hi - lo)
        have = [False] * (hi - lo)
        for a, d in chunks:
            s, e = max(a, lo), min(a + len(d), hi)
            if s < e:
                buf[s - lo:e - lo] = d[s - a:e - a]
                for i in range(s - lo, e - lo):
                    have[i] = True
        if not all(have):
            return None
        out.append((lo, bytes(buf)))
    return out
