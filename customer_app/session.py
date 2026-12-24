"""What the app does with a car and a store, without any screens.

Every flash is one job: the finished software for each part, worked out and
checked before the car is touched, and written down on this PC first. If it
stops half-way the job is still there, so it can be finished, even after the
app or the PC was restarted.
"""

import csv
import datetime
import json

from . import package
from .car import GAUGES, CarError

MIN_VOLTS = 12.0          # placeholder: to be set from real flashes


class Session:
    def __init__(self, folder, car, store):
        self.folder, self.car, self.store = folder, car, store
        self.info = None          # who the car is
        self.images = {}          # what was read out of it
        self.found = None         # the store's answer

    # -- files --
    def _dir(self):
        d = self.folder / "cars" / f"{self.info['vin']}-{self.info['serial']}"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _original(self, part):
        return self._dir() / f"original-{part}.bin"

    def original(self, part):
        """The saved original software, or None."""
        path = self._original(part)
        return path.read_bytes() if path.exists() else None

    # -- check my car --
    def check(self, on_step=lambda text, fraction: None):
        """Identify and read the car, save its original, ask the store."""
        self.info, self.images, self.found = None, {}, None
        on_step("Looking for the adapter", 0.02)
        self.car.open()
        self._battery()
        on_step("Asking the car who it is", 0.08)
        info = self.car.identify()
        self.info = info
        if self.unfinished():
            return
        share = 0.85 / len(info["parts"])
        images = {}
        for n, part in enumerate(info["parts"]):
            text = f"Reading the {package.PART_NAMES[part]} software"
            start = 0.1 + share * n
            on_step(text, start)
            images[part] = self.car.read(part, lambda f, s=start, t=text: on_step(t, s + share * f))
        self.images = images
        self.ask_store(on_step)

    def ask_store(self, on_step=lambda text, fraction: None):
        """Only the store part again: after paying, or when internet is back."""
        on_step("Looking up tunes for this car", 0.97)
        prints = {p: package.fingerprint(p, i) for p, i in self.images.items()}
        self.found = self.store.find(self.info["vin"], self.info["serial"], prints)
        for part, image in self.images.items():
            state = self.found["parts"][part]
            if state["software"] and not state["tune"] and self.original(part) is None:
                self._save(self._original(part), image)

    @staticmethod
    def _save(path, data):
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(data)
        tmp.replace(path)

    def _battery(self):
        volts = self.car.voltage()
        if volts < MIN_VOLTS:
            raise CarError("battery", f"The battery is at {volts:.1f} V. It needs at least {MIN_VOLTS:.1f} V.")
        return volts

    def installed(self):
        """The tune in the car now, or None."""
        return next((t for t in (self.found or {}).get("tunes", []) if t["installed"]), None)

    def is_tuned(self):
        return any(p["tune"] for p in (self.found or {}).get("parts", {}).values())

    # -- jobs --
    def _job_file(self):
        return self._dir() / "job.json"

    def unfinished(self):
        """The job that stopped half-way on this car, or None."""
        try:
            return json.loads(self._job_file().read_text())
        except (OSError, ValueError):
            return None

    def _stock_now(self, part):
        """The original software for `part`: saved, or worked out of what's in the car."""
        saved = self.original(part)
        if saved is not None:
            return saved
        state = self.found["parts"][part]
        image = self.images[part]
        if state["software"] and not state["tune"]:
            return image
        if state["tune"]:
            for pkg in self._packages(state["tune"]):
                if pkg["part"] == part:
                    return package.undo(pkg, image)
        raise package.PackageError("The original software isn't saved on this PC.")

    def _packages(self, tune_id):
        return package.loads(self.store.download(self.info["vin"], self.info["serial"], tune_id))

    def prepare_tune(self, tune):
        """Download, check and write down everything. The car isn't touched."""
        targets = {}
        for pkg in self._packages(tune["id"]):
            targets[pkg["part"]] = package.apply(pkg, self._stock_now(pkg["part"]))
        # A part this tune leaves alone goes back to original if another tune is in it.
        for part, state in self.found["parts"].items():
            if part not in targets and state["tune"]:
                targets[part] = self._stock_now(part)
        return self._prepare(tune["name"], targets)

    def prepare_original(self):
        targets = {p: self._stock_now(p) for p, s in self.found["parts"].items() if s["tune"]}
        return self._prepare("Original software", targets)

    def _prepare(self, name, targets):
        parts = []
        for part, image in targets.items():
            if package.fingerprint(part, image) == package.fingerprint(part, self.images[part]):
                continue
            self._save(self._dir() / f"next-{part}.bin", image)
            parts.append({"part": part, "print": package.fingerprint(part, image)})
        return {"name": name, "parts": parts}

    def flash(self, job, on_step=lambda text, fraction: None):
        """Write a prepared (or unfinished) job. Raises CarError if it stops."""
        on_step("Checking the car", 0.0)
        self.car.open()
        self._battery()
        images = {}
        for p in job["parts"]:            # all of it is good before anything is written
            image = (self._dir() / f"next-{p['part']}.bin").read_bytes()
            if package.fingerprint(p["part"], image) != p["print"]:
                raise package.PackageError("The saved tune is damaged. Nothing was changed.")
            images[p["part"]] = image
        self._save(self._job_file(), json.dumps(job).encode())
        self.found = None                 # no longer true once writing starts: check the car again
        share = 1 / max(1, len(images))
        for n, (part, image) in enumerate(images.items()):
            text = f"Writing the {package.PART_NAMES[part]} software"
            self.car.write(part, image, lambda f, s=n * share, t=text: on_step(t, s + share * f))
            self.images[part] = image
        self._job_file().unlink(missing_ok=True)
        for part in images:
            (self._dir() / f"next-{part}.bin").unlink(missing_ok=True)


class Recording:
    """Gauge values kept in memory until they're saved."""

    def __init__(self):
        self.rows = []

    def add(self, t, values):
        self.rows.append((t, list(values)))

    def save(self, path):
        """Same layout as NoDiCE's datalogs."""
        first = self.rows[0][0] if self.rows else 0.0
        with open(path, "w", newline="", encoding="utf-8") as fh:
            out = csv.writer(fh, lineterminator="\n")
            out.writerow(["Time (s)"] + [f"{g[0]} ({g[1]})" for g in GAUGES])
            for t, values in self.rows:
                out.writerow([f"{t - first:.4f}"] + [f"{v:g}" for v in values])

    @staticmethod
    def file_name():
        return datetime.datetime.now().strftime("Datalog_%Y-%m-%d_%H-%M-%S.csv")
