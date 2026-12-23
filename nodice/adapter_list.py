"""The list of supported adapters: nodice/data/supported_adapters.csv.

That file is the only place to change. GitHub shows it as a table, and the app
shows it on the Connection page (ui/adapters_dialog.py). "Tested and confirmed"
is only for what really ran on a car.
"""

import csv
import os
import shutil

from .paths import local_data_dir

PATH = os.path.join(os.path.dirname(__file__), "data", "supported_adapters.csv")
KINDS, BY_NAME, CONFIRMED = LISTS = ("Kinds", "Added by name", "Tested and confirmed")


def load():
    """{list: [row, ...]}, each row {column: text}."""
    out = {name: [] for name in LISTS}
    with open(PATH, encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            out[row["List"]].append(row)
    return out


def copy_for_user():
    """A copy to open in a spreadsheet program: the original goes with the app."""
    path = os.path.join(local_data_dir(), "NoDiCE supported adapters.csv")
    try:
        shutil.copyfile(PATH, path)
    except PermissionError:                 # still open in Excel
        if not os.path.exists(path):
            raise
    return path
