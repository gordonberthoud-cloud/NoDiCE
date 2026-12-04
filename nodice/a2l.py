"""Read RAM measurement labels from an ASAP2 (.a2l) file for the Logger.

Only what the Logger needs is read:

* every ``MEASUREMENT`` (a RAM variable): name, description, data type,
  address (``ECU_ADDRESS``), ``BIT_MASK``, ``ARRAY_SIZE`` and its conversion;
* every ``COMPU_METHOD``: the unit and the scaling, turned into the Logger's
  ``factor`` / ``offset`` (physical = raw * factor + offset).

ASAP2 ``RAT_FUNC`` coefficients a..f describe raw = (a*x^2 + b*x + c) /
(d*x^2 + e*x + f) for physical x. The usual linear case (a = d = e = 0) gives
x = raw * f/b - c/b. ``LINEAR`` (COEFFS_LINEAR a b) is x = a*raw + b. Tables
and verbal tables show the raw number. Anything else is flagged as "raw".
"""

import re
from dataclasses import dataclass, field

from .logging_params import LogParameter

SIZES = {"UBYTE": (1, False), "SBYTE": (1, True), "UWORD": (2, False), "SWORD": (2, True),
         "ULONG": (4, False), "SLONG": (4, True), "FLOAT32_IEEE": (4, True)}

_TOKEN = re.compile(r'"((?:[^"]|"")*)"|/\*.*?\*/|//[^\n]*|(\S+)', re.S)


@dataclass
class Conversion:
    name: str
    unit: str = ""
    factor: float = 1.0
    offset: float = 0.0
    linear: bool = True
    kind: str = "IDENTICAL"


@dataclass
class Measurement:
    name: str
    description: str
    data_type: str
    conversion: str
    address: int = None
    bitmask: int = 0
    array_size: int = 1
    unit: str = ""
    factor: float = 1.0
    offset: float = 0.0
    scaled: bool = True          # False: the conversion isn't linear, value shown raw
    extra: dict = field(default_factory=dict)

    @property
    def size(self):
        return SIZES.get(self.data_type, (1, False))[0]

    @property
    def signed(self):
        return SIZES.get(self.data_type, (1, False))[1]

    def to_parameter(self):
        note = self.description
        if self.array_size > 1:
            note = (note + " " if note else "") + f"[first of {self.array_size} values]"
        if not self.scaled:
            note = (note + " " if note else "") + "[raw value: scaling not linear]"
        return LogParameter(
            name=self.name, addr=self.address or 0, size=self.size,
            data_type="float" if self.data_type == "FLOAT32_IEEE" else "int",
            bitmask=self.bitmask, unit=self.unit, is_signed=self.signed,
            factor=self.factor, offset=self.offset, description=note,
            source_addr=self.address, match="as A2L")


@dataclass
class A2L:
    project: str = ""
    epk: str = ""
    ecu: str = ""
    byte_order: str = ""
    measurements: list = field(default_factory=list)

    def search(self, text, limit=500):
        """Names/descriptions containing every word of `text` (case-insensitive).
        Name matches come first."""
        words = [w for w in text.lower().split() if w]
        out_name, out_desc = [], []
        for m in self.measurements:
            n, d = m.name.lower(), m.description.lower()
            if all(w in n for w in words):
                out_name.append(m)
            elif all(w in n or w in d for w in words):
                out_desc.append(m)
        out_name.sort(key=lambda m: (len(m.name), m.name.lower()))
        return (out_name + out_desc)[:limit]

    def get(self, name):
        for m in self.measurements:
            if m.name == name:
                return m
        return None


def _tokens(text):
    for m in _TOKEN.finditer(text):
        if m.group(1) is not None:
            yield ("s", m.group(1).replace('""', '"'))
        elif m.group(2) is not None:
            yield ("w", m.group(2))


def _num(tok):
    t = tok.strip()
    return int(t, 16) if t.lower().startswith("0x") else float(t)


def _rat_func(c):
    a, b, cc, d, e, f = c
    if a == 0 and d == 0 and e == 0 and b != 0 and f != 0:
        return f / b, (-cc / b) + 0.0, True
    return 1.0, 0.0, False


def parse(text):
    """Parse A2L text. Returns an A2L with every RAM measurement that has an address."""
    toks = list(_tokens(text))
    out = A2L()
    convs, meas = {}, []
    i, n = 0, len(toks)

    def skip_block(j):
        depth = 0
        while j < n:
            kind, val = toks[j]
            if kind == "w" and val == "/begin":
                depth += 1
            elif kind == "w" and val == "/end":
                depth -= 1
                j += 2
                if depth == 0:
                    return j
                continue
            j += 1
        return j

    # Look only at the blocks we need, wherever they sit; a confusing block
    # elsewhere (A2ML, IF_DATA ...) can't throw the reading off.
    while i < n - 1:
        kind, val = toks[i]
        if kind == "w" and val == "/begin":
            block = toks[i + 1][1]
            if block == "MEASUREMENT":
                i = _measurement(toks, i + 2, meas, skip_block)
                continue
            if block == "COMPU_METHOD":
                i = _compu_method(toks, i + 2, convs)
                continue
            if block == "PROJECT" and not out.project and i + 2 < n:
                out.project = toks[i + 2][1]
        elif kind == "w" and i + 1 < n:
            if val == "BYTE_ORDER" and not out.byte_order:
                out.byte_order = toks[i + 1][1]
            elif val == "EPK" and toks[i + 1][0] == "s" and not out.epk:
                out.epk = toks[i + 1][1]
            elif val == "ECU" and toks[i + 1][0] == "s" and not out.ecu:
                out.ecu = toks[i + 1][1]
        i += 1

    for m in meas:
        c = convs.get(m.conversion)
        if c:
            m.unit, m.factor, m.offset, m.scaled = c.unit, c.factor, c.offset, c.linear
    out.measurements = sorted((m for m in meas if m.address is not None), key=lambda m: m.name.lower())
    return out


def _measurement(toks, i, meas, skip_block):
    vals = []
    while len(vals) < 8 and i < len(toks):
        vals.append(toks[i][1])
        i += 1
    if len(vals) < 4:
        return i
    m = Measurement(name=vals[0], description=vals[1], data_type=vals[2], conversion=vals[3])
    n = len(toks)
    while i < n:
        kind, val = toks[i]
        if kind == "w" and val == "/end":
            meas.append(m)
            return i + 2
        if kind == "w" and val == "/begin":
            i = skip_block(i)
            continue
        try:
            if val == "ECU_ADDRESS":
                m.address = int(_num(toks[i + 1][1])); i += 2; continue
            if val == "BIT_MASK":
                m.bitmask = int(_num(toks[i + 1][1])); i += 2; continue
            if val in ("ARRAY_SIZE", "MATRIX_DIM"):
                m.array_size = max(1, int(_num(toks[i + 1][1]))); i += 2; continue
        except (ValueError, IndexError):
            pass
        i += 1
    meas.append(m)
    return i


def _compu_method(toks, i, convs):
    vals = []
    while len(vals) < 5 and i < len(toks):
        vals.append(toks[i][1])
        i += 1
    if len(vals) < 5:
        return i
    c = Conversion(name=vals[0], kind=vals[2], unit=vals[4])
    if c.kind in ("TAB_INTP", "TAB_NOINTP", "FORM"):
        c.linear = False
    n = len(toks)
    while i < n:
        kind, val = toks[i]
        if kind == "w" and val == "/end":
            i += 2
            break
        try:
            if val == "COEFFS" and c.kind == "RAT_FUNC":
                c.factor, c.offset, c.linear = _rat_func([float(_num(toks[i + k][1])) for k in range(1, 7)])
                i += 7; continue
            if val == "COEFFS_LINEAR":
                c.factor, c.offset = float(_num(toks[i + 1][1])), float(_num(toks[i + 2][1]))
                i += 3; continue
        except (ValueError, IndexError):
            c.linear = False
        i += 1
    convs[c.name] = c
    return i


def load(path):
    with open(path, encoding="utf-8", errors="replace") as fh:
        return parse(fh.read())
