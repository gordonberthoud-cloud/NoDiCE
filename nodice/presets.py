"""Logger preset files: the parameter list plus the Graphs setup, in one file.

NoDiCE saves its own preset type (`PRESET_EXT`), a small JSON file. The older
CSV files (.ecu / .csv) still load; what a file is gets decided by what's in
it, never by its name.

Every LogParameter property is written by name and unknown ones are ignored, so
a property added later needs nothing here, and an older NoDiCE still opens a
newer file.
"""

import dataclasses
import json
import os

from . import logging_params
from .logging_params import A2L_FIELDS, LogParameter

PRESET_EXT = ".nodice"                # the file ending: change it here only
PRESET_LABEL = "NoDiCE log setup"    # what the file dialogs call it
FORMAT = "nodice-log-setup"
VERSION = 1

_HEX_FIELDS = ("addr", "bitmask", "source_addr")
_FIELDS = {f.name: f for f in dataclasses.fields(LogParameter)}


class PresetError(ValueError):
    """The file isn't a preset NoDiCE can read (plain-English message)."""


def is_preset_name(path):
    return os.path.splitext(path or "")[1].lower() == PRESET_EXT


def new_name_for(path):
    """The name to suggest when an older file is saved as a preset."""
    return os.path.splitext(os.path.basename(path))[0] + PRESET_EXT


def _param_to_dict(p):
    out = {}
    for name, field in _FIELDS.items():
        value = getattr(p, name)
        if field.default is not dataclasses.MISSING and value == field.default:
            continue                          # defaults are left out
        if name in _HEX_FIELDS and value is not None:
            value = f"0x{value:X}"
        elif isinstance(value, (set, frozenset)):
            value = sorted(value)
        out[name] = value
    return out


def _number(value, name, kind):
    try:
        if isinstance(value, str):
            return int(value, 0) if kind is int else float(value)
        return kind(value)
    except (TypeError, ValueError):
        raise PresetError(f"\"{value}\" isn't a valid {name}.") from None


def _param_from_dict(row):
    if not isinstance(row, dict) or not str(row.get("name") or "").strip():
        raise PresetError("one of its parameters has no name.")
    if "addr" not in row:
        raise PresetError(f"{row['name']} has no address.")
    kw = {}
    for name, value in row.items():
        field = _FIELDS.get(name)
        if field is None:
            continue                          # saved by a newer NoDiCE
        if name == "source_addr":
            value = None if value is None else _number(value, name, int)
        elif name == "edited":
            value = frozenset(v for v in value or () if v in A2L_FIELDS)
        elif field.type in (int, "int"):
            value = _number(value, name, int)
        elif field.type in (float, "float"):
            value = _number(value, name, float)
        elif field.type in (bool, "bool"):
            value = bool(value)
        else:
            value = "" if value is None else str(value)
        kw[name] = value
    return LogParameter(**kw)


def save(path, params, graphs=None):
    """Write a preset. The old file is only replaced once the new one is complete."""
    doc = {"format": FORMAT, "version": VERSION, "graphs": graphs or {},
           "parameters": [_param_to_dict(p) for p in params]}
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=1, ensure_ascii=False)
            fh.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _read_json(path):
    """The preset as a dict, or None if this is one of the older CSV files."""
    with open(path, "rb") as fh:
        raw = fh.read()
    if not raw.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"{"):
        return None
    try:
        doc = json.loads(raw.decode("utf-8-sig"))
    except ValueError:
        raise PresetError("the file is damaged or incomplete.") from None
    if doc.get("format") != FORMAT or not isinstance(doc.get("parameters"), list):
        raise PresetError("it isn't a NoDiCE log setup.")
    return doc


def load(path):
    """(parameters, graphs setup or None) from a preset or an older CSV file."""
    doc = _read_json(path)
    if doc is None:
        return logging_params.load_parameters(path), logging_params.load_plot_layout(path)
    graphs = doc.get("graphs")
    return [_param_from_dict(r) for r in doc["parameters"]], graphs if isinstance(graphs, dict) else None


def plot_count(graphs, most):
    """How many plots a saved Graphs setup shows. Files from before the count
    was saved: up to the last plot that has anything on it."""
    count = (graphs or {}).get("count")
    if isinstance(count, bool) or not isinstance(count, int):
        count = 0
        for i, plot in enumerate((graphs or {}).get("plots") or []):
            axes = (plot or {}).get("axes") if isinstance(plot, dict) else None
            if any(a != "off" for a in (axes or {}).values()):
                count = i + 1
    return max(1, min(most, count))
