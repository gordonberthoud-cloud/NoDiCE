"""Find A2L labels in the user's own binary with NoDiCE's built-in masters.

NoDiCE ships two "masters" (binaries whose RAM labels are known):

* Ford Focus RS ME9.0C P050F100 with its A2L (13,101 RAM labels);
* Volvo P010BC00, whose labels were found from the Ford one (rpm_w and
  cluana proven on a car). Its code is much closer to other Volvo software,
  so it's tried for every label it knows.

For each label the best answer wins (proven > high > medium > layout > low).
A label found through the Volvo master can't be more certain than it was in
the Volvo master itself.
"""

import gzip
import hashlib
import json
import os

from . import a2l as a2l_mod
from . import xref

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "xref")
A2L_FILE = os.path.join(DATA, "ford_focus_rs_P050F100.a2l.gz")
FORD_BIN = os.path.join(DATA, "ford_focus_rs_P050F100.bin.gz")
VOLVO_BIN = os.path.join(DATA, "volvo_P010BC00.bin.gz")
VOLVO_LABELS = os.path.join(DATA, "volvo_P010BC00_labels.json")
BUILTIN_A2L_NAME = "Built-in: Ford Focus RS ME9.0C P050F100"

RANK = {"confirmed": 6, "high": 5, "medium": 4, "layout": 3, "low": 2, "not found": 0}

_cache = {}


def available():
    return all(os.path.isfile(p) for p in (A2L_FILE, FORD_BIN, VOLVO_BIN, VOLVO_LABELS))


def _gz(path):
    with gzip.open(path, "rb") as fh:
        return fh.read()


def builtin_a2l():
    if "a2l" not in _cache:
        _cache["a2l"] = a2l_mod.parse(_gz(A2L_FILE).decode("utf-8", errors="replace"))
    return _cache["a2l"]


def ford_master():
    if "ford" not in _cache:
        _cache["ford"] = xref.Binary(_gz(FORD_BIN))
    return _cache["ford"]


def volvo_master():
    """(Binary, {label name: (address, how sure)})."""
    if "volvo" not in _cache:
        with open(VOLVO_LABELS, encoding="utf-8") as fh:
            labels = {n: (int(a), c) for n, (a, c) in json.load(fh)["labels"].items()}
        _cache["volvo"] = (xref.Binary(_gz(VOLVO_BIN)), labels)
    return _cache["volvo"]


def file_hash(data):
    return hashlib.sha256(bytes(data)).hexdigest()


def _level(conf):
    return conf.split(":")[0]


class AutoPorter:
    """Ports built-in A2L labels into `target` (an xref.Binary)."""

    def __init__(self, target, proven=None):
        """`proven`: {label name: address in target} the user checked on the car."""
        self.target = target
        self.proven = dict(proven or {})
        self.a2l = builtin_a2l()
        self.ford = xref.Porter(ford_master(), target, self._ford_proven())
        vbin, self.vlabels = volvo_master()
        self.volvo = xref.Porter(vbin, target, self._volvo_proven())
        self.ford_known = sorted({m.address for m in self.a2l.measurements})
        self.volvo_known = sorted({a for a, _c in self.vlabels.values()})
        self.prepared = False
        self.closeness = {"volvo": 1, "ford": 0}
        th = file_hash(target.data)
        self.same_as = ("ford" if th == file_hash(self.ford.master.data) else
                        "volvo" if th == file_hash(self.volvo.master.data) else None)

    def _ford_proven(self):
        out = {}
        for name, addr in self.proven.items():
            m = self.a2l.get(name)
            if m is not None:
                out[m.address] = addr
        return out

    def _volvo_proven(self):
        _b, labels = volvo_master()
        return {labels[n][0]: a for n, a in self.proven.items() if n in labels}

    def prepare(self, cache_dir=None, on_status=None):
        say = on_status or (lambda m: None)
        if self.same_as == "ford":
            self.prepared = True
            return
        # How much code each master shares with the target: on a tie, the
        # closer master's answer wins (e.g. a Volvo file follows the Volvo
        # master, whose labels already reflect how Volvo wired its inputs).
        say("Comparing your file with the built-in masters…")
        self.closeness = {"volvo": len(xref._anchors(self.volvo.master, self.target)[0]),
                          "ford": len(xref._anchors(self.ford.master, self.target)[0])}
        for label, porter, known in (("the Volvo master", self.volvo, self.volvo_known),
                                     ("the Ford master", self.ford, self.ford_known)):
            if cache_dir and porter.load_cache(cache_dir, known):
                continue
            porter.prepare(known, lambda m, w=label: say(f"{m} ({w})"))
            if cache_dir:
                try:
                    porter.save_cache(cache_dir, known)
                except OSError:
                    pass
        self.prepared = True

    def port(self, measurement):
        """{"address", "match", "how"} for one A2L label (address None if not found)."""
        name = measurement.name
        if name in self.proven:
            return {"address": self.proven[name], "match": "confirmed", "how": "proven on your car"}
        best = {"address": None, "match": "not found", "how": ""}
        if self.same_as == "ford":       # it IS the A2L's own software
            return {"address": measurement.address, "match": "as A2L", "how": "same software as the A2L"}
        if self.same_as == "volvo" and name in self.vlabels:
            vaddr, vconf = self.vlabels[name]
            return {"address": vaddr, "match": "high" if vconf == "confirmed" else vconf,
                    "how": "same software as NoDiCE's Volvo P010BC00 master"}

        if name in self.vlabels:
            vaddr, vconf = self.vlabels[name]
            r = self.volvo.port(vaddr, self.volvo_known)
            lvl = _level(xref.confidence(r))
            if r["address"] is not None and lvl in RANK:
                if lvl != "confirmed" and RANK[lvl] > RANK.get(vconf, 0):
                    lvl = vconf                       # no surer than the Volvo master's own answer
                if lvl == "confirmed":
                    lvl = "high"                      # proven on Gordon's car, not this one
                best = {"address": r["address"], "match": lvl,
                        "how": f"via Volvo P010BC00 ({r['votes']} code matches)" if r["votes"]
                        else "via Volvo P010BC00 (layout)"}

        r = self.ford.port(measurement.address, self.ford_known)
        lvl = _level(xref.confidence(r))
        ford_closer = self.closeness["ford"] > self.closeness["volvo"]
        better = RANK.get(lvl, 0) > RANK.get(best["match"], 0)
        tie = RANK.get(lvl, 0) == RANK.get(best["match"], 0) and ford_closer
        if r["address"] is not None and (better or tie):
            best = {"address": r["address"], "match": lvl,
                    "how": f"via Ford A2L binary ({r['votes']} code matches)" if r["votes"]
                    else "via Ford A2L binary (layout)"}
        return best
