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


def open_d2_channel(library, pass_all=False, pins=PINS_DEFAULT):
    """Connect a D2 (raw 29-bit CAN) channel on an opened J2534 adapter.

    `library` is an opened `j2534.J2534Library`. Returns (channel, CanChannel).

    With `pass_all=True` the receive filter lets every frame through -- used by
    the passive sniffer so we can see the whole bus. Otherwise it installs the
    same pass filter the old tool used.

    `pins` optionally selects which OBD pins the adapter's CAN uses (for the
    dual-CAN adapter); None keeps the adapter default.
    """
    if pins is None:
        # Exactly what the old tool did for P1 at 500k: plain CAN, adapter's
        # default pins (6+14 on the OBD port).
        channel = library.connect(PROTOCOL, c.CAN_29BIT_ID, BAUDRATE)
    else:
        # Non-default pins need the pin-switched protocol; J1962_PINS isn't
        # valid on plain CAN. Same order as the old tool's CAN_PS path: pick
        # the pins first, then the bus parameters.
        channel = library.connect(c.CAN_PS, c.CAN_29BIT_ID, BAUDRATE)
        channel.set_config([(c.J1962_PINS, pins)])
    # Port of setupChannelParameters(): data rate, loopback off, sample point.
    channel.set_config([
        (c.DATA_RATE, BAUDRATE),
        (c.LOOPBACK, 0),
        (c.BIT_SAMPLE_POINT, BIT_SAMPLE_POINT),
    ])
    if pass_all:
        channel.start_pass_filter([0x00, 0x00, 0x00, 0x00], [0x00, 0x00, 0x00, 0x00])
    else:
        # Mirrors openChannel(): mask/pattern {0,0,0,1}.
        channel.start_pass_filter([0x00, 0x00, 0x00, 0x01], [0x00, 0x00, 0x00, 0x01])
    channel.clear_rx_buffer()
    return channel, J2534CanChannel(channel)
