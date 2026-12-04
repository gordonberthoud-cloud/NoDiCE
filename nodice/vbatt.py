"""Battery voltage from the J2534 adapter (OBD pin 16), read in the background.

Reading the voltage never gets in the way of a job: when a read, flash, the
Logger or the CAN page already has the adapter open, the reader borrows that
open adapter (one driver call at a time, see J2534Library.lock). When nothing
has it open, the reader opens it for a moment, reads, and closes it again.
"""

import threading
import time

from .j2534 import shared

LOW = 11.2           # below this: suggest a charger / warn during a job
GOOD = 12.4          # at or above this: healthy (or on a charger)
HIGH_OK = 14.8       # a charger's top end
HIGH_BAD = 15.5      # above this something is wrong with the charging

SCALE_MIN, SCALE_MAX = 9.0, 16.0   # range the meter shows

IDLE_PERIOD_S = 3.0    # nothing using the adapter
BUSY_PERIOD_S = 2.0    # a job / Logger / CAN page has it open
FAIL_PERIOD_S = 6.0    # adapter missing or unplugged


def zone(volts):
    """'bad' | 'okay' | 'good' | None (no reading)."""
    if volts is None:
        return None
    if volts < LOW or volts > HIGH_BAD:
        return "bad"
    if volts < GOOD or volts > HIGH_OK:
        return "okay"
    return "good"


def describe(volts):
    z = zone(volts)
    if z is None:
        return "No reading (adapter not connected?)"
    if volts > HIGH_BAD:
        return "Too high: check the charger."
    if z == "bad":
        return "Low: connect a battery charger."
    if z == "okay":
        return "OK, but a charger is safer for a flash." if volts < GOOD else "High, but OK."
    return "Good."


def read_once(dll_path, open_if_idle=True):
    """One reading in volts, or None if it couldn't be read."""
    lib = shared.acquire_if_open(dll_path)
    if lib is None:
        if not open_if_idle:
            return None
        lib = shared.acquire(dll_path)
    try:
        return round(lib.read_vbatt(), 2)
    finally:
        shared.release(lib)


class VoltageMonitor:
    """Polls the selected adapter's battery voltage on a background thread.

    `get_dll` returns the selected adapter's driver path (or None).
    `on_reading(volts_or_None)` is called from the background thread.
    """

    def __init__(self, get_dll, on_reading, reader=read_once):
        self._get_dll = get_dll
        self._on_reading = on_reading
        self._reader = reader
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = None
        self.last = None
        self.last_time = 0.0

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, daemon=True, name="vbatt")
            self._thread.start()

    def stop(self):
        self._stop.set()
        self._wake.set()

    def poke(self):
        """Read again now (e.g. a different adapter was picked)."""
        self._wake.set()

    def fresh(self, max_age_s=5.0):
        """The last reading if it's recent, else None."""
        if self.last is not None and time.monotonic() - self.last_time <= max_age_s:
            return self.last
        return None

    def poll(self):
        """Take one reading now; returns it (None on failure)."""
        dll = self._get_dll()
        volts = None
        if dll:
            try:
                volts = self._reader(dll)
            except Exception:   # noqa: BLE001 - unplugged adapter etc.
                volts = None
        self.last, self.last_time = volts, time.monotonic()
        try:
            self._on_reading(volts)
        except Exception:       # noqa: BLE001 - the UI may be closing
            pass
        return volts

    def _loop(self):
        while not self._stop.is_set():
            volts = self.poll()
            dll = self._get_dll()
            if volts is None:
                period = FAIL_PERIOD_S
            elif dll and shared.is_open(dll):
                period = BUSY_PERIOD_S
            else:
                period = IDLE_PERIOD_S
            self._wake.wait(period)
            self._wake.clear()
