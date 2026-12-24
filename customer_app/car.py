"""The pretend car. Its software is made-up bytes, not a real Volvo's.

It has the few calls the app needs from a car, so the real one can take its
place: open, voltage, identify, read, write and live.
"""

import math
import random
import threading
import time

from . import package

# The pretend situations in the demo bar: (key, label). One word per key is
# also what decides which car is plugged in, see CARS.
SITUATIONS = [
    ("normal", "Everything works (automatic gearbox)"),
    ("manual", "Everything works (manual gearbox)"),
    ("no_adapter", "Adapter not plugged in"),
    ("low_battery", "Low battery"),
    ("other_tune", "Someone else already tuned the car"),
    ("unknown", "Software you have no tunes for"),
    ("no_internet", "No internet"),
    ("cable", "Cable comes loose while flashing"),
]

CARS = {
    "auto": dict(vin="YV1DEMO0AUT000001", name="2008 Volvo V50 T5 AWD", serial="DEMO0001",
                 ecu="DEMO-ENG-A", tcu="DEMO-GBX-A"),
    "manual": dict(vin="YV1DEMO0MAN000002", name="2008 Volvo V50 T5 AWD", serial="DEMO0002",
                   ecu="DEMO-ENG-A", tcu=None),
    "tuned": dict(vin="YV1DEMO0TUN000003", name="2007 Volvo C30 T5", serial="DEMO0003",
                  ecu="DEMO-ENG-A", tcu=None),
    "unknown": dict(vin="YV1DEMO0NEW000004", name="2011 Volvo C70 T5", serial="DEMO0004",
                    ecu="DEMO-ENG-Z", tcu=None),
}
_CAR_FOR = {"manual": "manual", "other_tune": "tuned", "unknown": "unknown"}


class CarError(Exception):
    """Something the customer can fix; `kind` picks the help shown with it."""

    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


def pretend_software(name, part):
    """The same made-up bytes for a software name every time."""
    return random.Random(name).randbytes(package.SIZES[part])


def _with_serial(image, serial):
    out = bytearray(image)
    out[0x6000:0x6000 + len(serial)] = serial.encode()
    return bytes(out)


# name, unit, digits, lowest, highest: the gauges every customer gets
GAUGES = [
    ("Engine speed", "rpm", 0, 0, 7000),
    ("Vehicle speed", "mph", 0, 0, 140),
    ("Boost", "psi", 1, -12, 20),
    ("Air/fuel ratio", "AFR", 1, 10, 20),
    ("Ignition timing", "°", 1, -10, 40),
    ("Coolant", "°F", 0, 50, 260),
    ("Intake air", "°F", 0, 30, 200),
    ("Throttle", "%", 0, 0, 100),
]


class PretendCar:
    def __init__(self, folder, pace=1.0):
        self._folder = folder            # what's flashed survives closing the app
        self._pace = pace                # 0 = no waiting (tests)
        self._lock = threading.Lock()
        self.situation = "normal"
        self.cable_was_loose = False
        self._images = {}
        self._load()

    # -- the demo bar --
    def set_situation(self, key):
        with self._lock:
            before = self._key()
            self.situation = key
            self.cable_was_loose = False
            if self._key() != before:
                self._load()

    def _key(self):
        return _CAR_FOR.get(self.situation, "auto")

    @property
    def about(self):
        return CARS[self._key()]

    def _file(self, part):
        return self._folder / f"pretend-car-{self._key()}-{part}.bin"

    def _load(self):
        self._images = {}
        for part in ("ecu", "tcu"):
            if not self.about[part]:
                continue
            path = self._file(part)
            if path.exists() and path.stat().st_size == package.SIZES[part]:
                self._images[part] = path.read_bytes()
                continue
            image = pretend_software(self.about[part], part)
            if self._key() == "tuned":
                image = bytearray(image)
                image[0x1C4000:0x1C4040] = b"\x55" * 0x40
            self._images[part] = _with_serial(bytes(image), self.about["serial"])

    def _wait(self, seconds):
        if self._pace:
            time.sleep(seconds * self._pace)

    # -- what the app asks of a car --
    def open(self):
        self._wait(0.7)
        if self.situation == "no_adapter":
            raise CarError("adapter", "The app can't see the adapter.")

    def voltage(self):
        return 11.4 if self.situation == "low_battery" else 12.7

    def identify(self):
        self._wait(0.7)
        a = self.about
        return {"vin": a["vin"], "name": a["name"], "serial": a["serial"], "parts": [p for p in ("ecu", "tcu") if a[p]]}

    def read(self, part, on_progress=lambda f: None):
        image = self._images[part]
        for i in range(40):
            self._wait(0.12 if part == "ecu" else 0.04)
            on_progress((i + 1) / 40)
        return image

    def write(self, part, image, on_progress=lambda f: None):
        """Write and check. A loose cable leaves it half written, like a real one."""
        if len(image) != package.SIZES[part]:
            raise ValueError("wrong size")
        steps, now = 60, bytearray(self._images[part])
        for i in range(steps):
            if self.situation == "cable" and not self.cable_was_loose and i == 25:
                self.cable_was_loose = True
                self._store(part, bytes(now))
                raise CarError("cable", "The car is only partly written. It won't start until this is finished.")
            self._wait(0.12 if part == "ecu" else 0.05)
            for lo, hi in package.AREAS[part]:
                a, b = (lo + (hi - lo) * n // steps for n in (i, i + 1))
                now[a:b] = image[a:b]
            on_progress((i + 1) / steps)
        self._store(part, bytes(now))
        if package.fingerprint(part, self._images[part]) != package.fingerprint(part, image):
            raise CarError("verify", "The software in the car didn't match after writing.")

    def _store(self, part, image):
        self._images[part] = image
        self._file(part).write_bytes(image)

    def live(self, t):
        """All gauges at `t` seconds: a made-up drive, in GAUGES order."""
        if self.situation == "no_adapter":
            raise CarError("adapter", "The app can't see the adapter.")
        pull = max(0.0, math.sin(t / 4.0)) ** 2
        rpm = 850 + 5200 * pull + 25 * math.sin(t * 7)
        return [rpm, 3 + 85 * (0.5 + 0.5 * math.sin(t / 4.0 - 0.8)), -9.5 + 24 * pull,
                14.7 - 2.9 * pull + 0.15 * math.sin(t * 5), 12 + 10 * math.sin(t / 2.5),
                min(196.0, 120 + t * 1.5), 78 + 22 * pull, 4 + 92 * pull]
