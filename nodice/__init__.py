"""NoDiCE — a ground-up tool for logging and flashing Volvo ECUs.

This package is organised in clean layers, from the hardware up:

    platforms/   -> which buses/ECUs a given car (e.g. P1) has
    protocols/   -> the ECU "languages" (D2 today; UDS/KWP/TP20 later)
    can/         -> CAN frames and an abstract CAN channel
    j2534/       -> talks to the physical J2534 adapter via its Windows driver

The user interface (added later) will call into these layers directly, in the
same Python process -- it will NOT launch a separate command-line program.
"""

__version__ = "0.5.12"
