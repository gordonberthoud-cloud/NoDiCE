"""J2534 layer: find the adapter's Windows driver and talk to it.

A J2534 adapter (DiCE, Mongoose, Tactrix, ...) ships with a Windows driver
file (a ".dll"). Windows records where that file is in the registry. This
layer finds those drivers, loads one, and exposes the standard J2534 calls
(open the device, connect a channel, read/write CAN messages).

Nothing here is Volvo- or protocol-specific; it is a thin, faithful wrapper
around the J2534 v04.04 API.
"""

from .errors import J2534Error
from .registry import InstalledDevice, list_installed_devices
from .api import J2534Library, J2534Channel
from . import shared

__all__ = [
    "J2534Error",
    "InstalledDevice",
    "list_installed_devices",
    "J2534Library",
    "J2534Channel",
    "shared",
]
