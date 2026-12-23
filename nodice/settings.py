"""Remembered choices between sessions (adapter, CAN pins, ECU, sort order).

Stored as a small JSON file in %APPDATA%\\NoDiCE\\settings.json. Reading never
fails: a missing or damaged file just means "use the defaults".
"""

import json
import os

from .paths import settings_path

SORT_AZ = "az"
SORT_USED = "used"

DEFAULTS = {
    "link": "Wired",         # Connection: Wired | Wireless
    "device": "",
    "wireless": "",
    "wireless_seen": [],     # the wireless adapters found last time
    "elm_tests": {},         # {address: what elm_test.py found out about that Bluetooth adapter}
    "pins": "",
    "ecu": "",
    "platform": "",
    "baud": "",              # CAN Baud Rate dropdown label ("" = Default)
    "a2l_by_platform": {},
    "sort": SORT_USED,
    "flash_warning": True,
    "appearance": "System",  # Light / Dark / System (System follows the OS)
    "record_traffic": True,
    "xref_proven": {},
    "xref_a2l": "",
    "xref_master": "",
    "xref_target": "",
    "share_choice": "",
    "browse_dirs": {},       # each Browse button's own folder, by button key
    "auto_platform": True,   # Connection: Auto-select platform after Identify
    "last_dir": "",          # folder of the last file opened or saved (every Browse/Save starts there)   # the "Flashing failures can happen" popup
    "pane_heights": {},      # the message areas you dragged to another height
    "column_widths": {},     # table columns you dragged to another width, by table
    "usage": {"device": {}, "wireless": {}, "pins": {}, "ecu": {}, "platform": {}, "baud": {}},
}


class Settings:
    def __init__(self, path=None):
        self.path = path or settings_path()
        self.data = json.loads(json.dumps(DEFAULTS))
        try:
            with open(self.path, encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                # Keep every saved choice, even ones this version doesn't list
                # in DEFAULTS, so nothing remembered is lost when it's saved again
                # (the per-button folders were dropped this way on each restart).
                for key, value in loaded.items():
                    if key not in DEFAULTS:
                        self.data[key] = value
                for key in DEFAULTS:
                    if key in loaded and isinstance(loaded[key], type(DEFAULTS[key])):
                        self.data[key] = loaded[key]
                for kind in DEFAULTS["usage"]:
                    self.data["usage"].setdefault(kind, {})
        except (OSError, ValueError):
            pass

    def get(self, key):
        return self.data.get(key, DEFAULTS.get(key))

    def set(self, key, value):
        self.data[key] = value

    def count_use(self, kind, label):
        if label:
            bucket = self.data["usage"].setdefault(kind, {})
            bucket[label] = int(bucket.get(label, 0)) + 1

    def sort_labels(self, kind, labels):
        """A-Z, or most used first (ties A-Z), per the saved preference."""
        labels = list(labels)
        if self.get("sort") == SORT_USED:
            used = self.data["usage"].get(kind, {})
            return sorted(labels, key=lambda s: (-int(used.get(s, 0)), s.lower()))
        return sorted(labels, key=str.lower)

    def save(self):
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(self.data, fh, indent=2)
            os.replace(tmp, self.path)
        except OSError:
            pass
