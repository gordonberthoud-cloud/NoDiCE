"""Unit conversion for the Logger ("Show as") and the Convert tab.

Every group is a set of linear units: base = value * scale + shift. The
first unit of a group is its base. Temperature uses the shift; everything
else is a plain scale.

The A2L spells some units its own way ("Grad C", "us", "1/min"); `canonical`
maps those to the names used here. Lambda has no unit in the A2L (it's "-"),
so it is recognised by the label's name (lamsoni_w, lamsbg_w, ...).
"""

STOICH_PETROL = 14.7        # AFR at lambda 1 for petrol (gasoline)

# group -> [(unit, scale, shift)]  (base unit first)
GROUPS = {
    "Time": [("s", 1, 0), ("ms", 1e-3, 0), ("µs", 1e-6, 0), ("min", 60, 0), ("h", 3600, 0)],
    "Temperature": [("°C", 1, 0), ("°F", 5 / 9, -32 * 5 / 9), ("K", 1, -273.15)],
    "Pressure": [("hPa", 1, 0), ("mbar", 1, 0), ("kPa", 10, 0), ("bar", 1000, 0),
                 ("psi", 68.9475729, 0), ("inHg", 33.8638866, 0), ("Pa", 0.01, 0)],
    "Torque": [("Nm", 1, 0), ("ft·lb", 1.35581795, 0), ("in·lb", 0.112984829, 0)],
    "Speed": [("km/h", 1, 0), ("mph", 1.609344, 0), ("m/s", 3.6, 0)],
    "Mass flow": [("kg/h", 1, 0), ("g/s", 3.6, 0), ("lb/min", 27.2155422, 0),
                  ("lb/h", 0.45359237, 0), ("kg/s", 3600, 0), ("mg/s", 0.0036, 0)],
    "Fuel flow": [("l/h", 1, 0), ("gal/h", 3.78541178, 0), ("ml/s", 3.6, 0), ("cc/min", 0.06, 0)],
    "Power": [("kW", 1, 0), ("hp", 0.745699872, 0), ("PS", 0.73549875, 0)],
    "Distance": [("km", 1, 0), ("mi", 1.609344, 0), ("m", 1e-3, 0), ("cm", 1e-5, 0),
                 ("mm", 1e-6, 0), ("ft", 0.0003048, 0), ("in", 0.0000254, 0)],
    "Volume": [("l", 1, 0), ("ml", 1e-3, 0), ("cc", 1e-3, 0), ("gal", 3.78541178, 0), ("qt", 0.946352946, 0)],
    "Mass": [("kg", 1, 0), ("g", 1e-3, 0), ("mg", 1e-6, 0), ("lb", 0.45359237, 0), ("oz", 0.0283495231, 0)],
    "Acceleration": [("m/s²", 1, 0), ("g", 9.80665, 0)],
    "Lambda / AFR": [("λ", 1, 0), ("AFR", 1 / STOICH_PETROL, 0)],
    "Injector flow": [("cc/min", 1, 0), ("lb/h", 10.5, 0)],   # petrol rule of thumb
}

# Groups the Logger may offer (the converter tab offers them all). "Mass"
# would turn mg/stroke into lb, and Acceleration's "g" clashes with grams.
_LOGGER_GROUPS = ("Time", "Temperature", "Pressure", "Torque", "Speed", "Mass flow",
                  "Fuel flow", "Power", "Distance", "Volume", "Lambda / AFR")

# How the A2L (German Bosch) or people write a unit -> our name.
_ALIASES = {
    "grad c": "°C", "°c": "°C", "degc": "°C", "deg c": "°C", "c": "°C",
    "°f": "°F", "degf": "°F", "f": "°F", "grad k": "K",
    "us": "µs", "usec": "µs", "μs": "µs", "sec": "s", "msec": "ms",
    "nm": "Nm", "ftlb": "ft·lb", "ft-lb": "ft·lb", "ft lb": "ft·lb", "lbft": "ft·lb", "lb-ft": "ft·lb",
    "inlb": "in·lb", "in-lb": "in·lb",
    "kmh": "km/h", "kph": "km/h", "hpa": "hPa", "kpa": "kPa", "mbar": "mbar", "bar": "bar",
    "psi": "psi", "kg/h": "kg/h", "g/s": "g/s", "l/h": "l/h", "kw": "kW", "hp": "hp", "ps": "PS",
    "afr": "AFR", "lambda": "λ",
}


def canonical(unit):
    """Our name for `unit` (A2L spellings included), or the unit unchanged."""
    u = (unit or "").strip()
    return _ALIASES.get(u.lower(), u)


def _is_lambda(unit, name):
    """Lambda labels have unit "-" (or none) in the A2L; spot them by name."""
    return (unit or "").strip() in ("", "-", "1", "λ") and (name or "").lower().startswith("lam")


def group_of(unit, name="", logger=True):
    """(group name, our unit name) for a label's unit, or (None, unit)."""
    if _is_lambda(unit, name):
        return "Lambda / AFR", "λ"
    u = canonical(unit)
    for g in (_LOGGER_GROUPS if logger else GROUPS):
        if any(u == x[0] for x in GROUPS[g]):
            return g, u
    return None, u


def targets(unit, name=""):
    """The units a Logger label with `unit` (and `name`) can be shown in,
    its own unit first. Empty when there's nothing to convert to."""
    g, u = group_of(unit, name)
    if g is None:
        return []
    return [u] + [x[0] for x in GROUPS[g] if x[0] != u]


def _row(group, unit):
    for x in GROUPS[group]:
        if x[0] == unit:
            return x
    raise KeyError(f"{unit!r} is not a {group} unit")


def convert_in(group, value, frm, to):
    """Convert within a named group (the Convert tab)."""
    if frm == to:
        return value
    _, a, b = _row(group, frm)
    _, c, d = _row(group, to)
    return (value * a + b - d) / c


def convert(value, unit, to, name=""):
    """Convert a Logger value from its label's unit to display unit `to`.
    Returns the value unchanged when `to` is empty or not reachable."""
    if not to:
        return value
    g, u = group_of(unit, name)
    if g is None or u == to:
        return value
    try:
        return convert_in(g, value, u, to)
    except KeyError:
        return value
