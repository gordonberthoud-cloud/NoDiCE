"""The K-line message that goes with a 250k Volvo network (P2 before 2004 week 20, and P80).

The old tool kept a K-line channel open (OBD pin 7, 10400 baud) for as long as
it worked on such a car, and let the adapter repeat 84 40 13 B2 F0 03 on it
every 2 seconds. It never said why. The likely reason: it is a request to the
central module (address 40) to keep the engine network connected to the OBD
port. Same settings and same message here. NEVER TRIED ON A CAR.
"""

from ..j2534 import constants as c

BAUDRATE = 250000          # the CAN speed of the cars that need it
KLINE_BAUD = 10400
MESSAGE = bytes([0x84, 0x40, 0x13, 0xB2, 0xF0, 0x03])      # the adapter adds the checksum
EVERY_MS = 2000


def missing(reason):
    """What to tell the user when the message can't run. Nothing has been sent to the car then."""
    return ("Stopped before anything was sent to the car. A Volvo with a 250k network also needs a message on the K-line "
            f"(OBD pin 7), and that couldn't be started on this adapter ({reason}). Use an adapter with a K-line "
            "(ISO 9141). If the car isn't a 250k one, press Identify car.")


def open_bridge(library):
    """The open K-line channel; it works until its disconnect()."""
    channel = library.connect(c.ISO9141, c.ISO9141_K_LINE_ONLY, KLINE_BAUD)
    try:
        channel.set_config([(c.PARITY, 0), (c.W0, 60), (c.W1, 600), (c.P4_MIN, 0)])
        channel.start_periodic(MESSAGE, EVERY_MS, c.ISO9141_K_LINE_ONLY)
    except Exception:
        try:
            channel.disconnect()
        except Exception:
            pass
        raise
    return channel
