"""Generic CAN channel + ISO-TP addressing for the non-D2 platforms.

D2 (P1/P2/P80) has its own channel opener in p1.py. The UDS and KWP platforms
talk ISO-TP on ordinary CAN, so they need a plain channel and a tester/ECU
identifier pair rather than D2's single 0xFFFFE id.

The identifiers here are the ISO-15765 defaults (11-bit 0x7E0/0x7E8, 29-bit
normal-fixed 0x18DA..F1). They are a starting point, NOT confirmed per car --
every non-P1 platform is flagged NEVER TESTED, and the right ids are the first
thing to check on a real car.
"""

from .. import j2534
from ..j2534 import constants as c
from ..can.channel import J2534CanChannel


def open_can_channel(library, baud=500000, extended=False, pins=None,
                     sample_point=None):
    """Open a plain CAN channel (no D2 framing). Returns (channel, CanChannel)."""
    baud = int(baud)
    sp = sample_point if sample_point is not None else (80 if baud == 500000 else 68)
    flags = c.CAN_29BIT_ID if extended else 0
    if pins is None:
        channel = library.connect(c.CAN, flags, baud)
    else:
        channel = library.connect(c.CAN_PS, flags, baud)
        channel.set_config([(c.J1962_PINS, pins)])
    channel.set_config([(c.DATA_RATE, baud), (c.LOOPBACK, 0),
                        (c.BIT_SAMPLE_POINT, sp)])
    # Pass everything; ISO-TP filters by id itself.
    channel.start_pass_filter([0, 0, 0, 0], [0, 0, 0, 0])
    channel.clear_rx_buffer()
    return channel, J2534CanChannel(channel)


# ISO-TP tester/ECU identifiers per protocol family. `ecu` is the logical
# module (engine ECM by default). 11-bit uses the OBD diagnostic ids; 29-bit
# uses normal-fixed addressing with the tester at 0xF1.
def iso_tp_ids(protocol, ecu=0x10, extended=None):
    """Return (tx_id, rx_id, extended) for a protocol family.

    `protocol` is 'uds', 'kwp' or 'tp20'. `ecu` is the target module address
    used for 29-bit normal-fixed addressing.
    """
    if extended is None:
        # Volvo/Ford UDS on P1_UDS/P2_UDS/P3/SPA use 29-bit; default KWP to 11-bit.
        extended = protocol == "uds"
    if extended:
        tx = 0x18DA0000 | (ecu << 8) | 0xF1      # tester -> ECU
        rx = 0x18DA0000 | (0xF1 << 8) | ecu      # ECU -> tester
        return tx, rx, True
    return 0x7E0, 0x7E8, False
