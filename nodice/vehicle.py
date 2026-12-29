"""Make sense of the car's VIN.

The VIN request itself (CEM 0x50, service B9 FB) and the VIN -> platform rule
are both from the old tool: D2Messages::requestVIN and getPlatfromFromVIN()
in Util.cpp. The old CLI defined them but never wired them to a command; here
they power the read-only "Read VIN" button.
"""

import re

# VINs never use I, O or Q.
_VIN_RE = re.compile(r"[A-HJ-NPR-Z0-9]{17}")


def decode_vin(raw):
    """Find the 17-character VIN in a raw D2 reply; None if there isn't one."""
    text = "".join(chr(b) if 32 <= b < 127 else " " for b in bytes(raw))
    match = _VIN_RE.search(text.upper())
    return match.group(0) if match else None


def platform_from_vin(vin):
    """Volvo platform from the VIN, per the old tool's getPlatfromFromVIN()."""
    if not vin or not vin.startswith("YV1") or len(vin) < 4:
        return None
    return {
        "A": "P3", "B": "P3",
        "L": "P80",
        "T": "P2", "R": "P2", "S": "P2", "C": "P2",
        "M": "P1",
    }.get(vin[3])


# ---------------------------------------------------------------------------
# VIN -> make / model / engine / year ("Identify"). Best effort, from the public
# Volvo VIN tables (Wikibooks "Vehicle Identification Numbers/Volvo"). Volvo
# reused engine codes over the years, so the engine is a hint, not gospel.
# ---------------------------------------------------------------------------

WMI = {
    "YV1": "Volvo Cars (passenger car)",
    "YV4": "Volvo Cars (SUV / multipurpose)",
    "LVY": "Volvo Cars (built in China)",
    "LYV": "Volvo Cars (built in China)",
    "7JR": "Volvo Cars (built in the USA)",
    "7JD": "Volvo Cars (built in the USA)",
}

# Position 4, cars from about 1998 to 2013 -> (model, platform, first, last year).
MODELS = {
    "A": ("S80 (2nd gen)", "P3", 2007, 2016),
    "B": ("V70 / XC70 (3rd gen)", "P3", 2008, 2016),
    "C": ("XC90 (1st gen)", "P2", 2003, 2014),
    "D": ("XC60", "P3", 2009, 2017),
    "F": ("S60 / V60 (2nd gen)", "P3", 2011, 2018),
    "K": ("S90 / V90 (1st gen)", "P80", 1997, 1998),
    "L": ("850 / S70 / V70 (1st gen)", "P80", 1993, 2000),
    "M": ("S40 / V50 / C30 / C70", "P1", 2004, 2013),
    "N": ("C70 (1st gen)", "P80", 1998, 2005),
    "R": ("S60 (1st gen)", "P2", 2001, 2009),
    "S": ("V70 / XC70 (2nd gen)", "P2", 2001, 2007),
    "T": ("S80 (1st gen)", "P2", 1999, 2006),
    "V": ("S40 / V40 (1st gen)", None, 1996, 2004),
}

# Position 5 narrows the P1 model down.
P1_BODY = {"S": "S40", "H": "S40 AWD", "W": "V50", "J": "V50 AWD", "K": "C30", "C": "C70"}
BODY = {"C": "convertible", "K": "coupe / hatchback", "S": "sedan", "R": "sedan", "T": "sedan AWD",
        "H": "sedan AWD", "W": "wagon", "V": "wagon AWD", "J": "wagon AWD", "M": "SUV AWD",
        "N": "SUV", "Y": "SUV 7-seat", "Z": "AWD crossover / SUV", "L": "crossover / SUV", "F": "SUV"}

# Positions 6-7: engine (cars from about 1998 on).
ENGINES = {
    "04": "B4204S4 2.0 Flexifuel", "08": "B4184S8 1.8 Flexifuel", "10": "B4164S2 1.6",
    "14": "B4184S2 1.8", "16": "B4204S 2.0", "17": "B4204S2 2.0", "20": "B4164S3 1.6",
    "21": "B4184S11 1.8", "25": "B4204T2 1.9/2.0 turbo", "27": "B4204T4 1.9 turbo",
    "29": "B4204T3 1.9/2.0 turbo", "30": "D5244T18 2.4 diesel", "31": "D5204T7 2.0 diesel",
    "37": "B4204T5 2.0 turbo", "38": "B5244S4 2.4i (5-cyl)", "39": "B5244S7 2.4i (5-cyl, PZEV)",
    "43": "B5204T3 2.0 turbo (5-cyl) / B4204S3 2.0", "50": "B5234T4 2.3 turbo",
    "52": "B5254T4 2.5 turbo (R)", "53": "B5234T3 2.3 turbo (T5)", "54": "B5244T5 2.4 turbo (T5)",
    "56": "B5244T 2.4 light-pressure turbo", "57": "B5234T 2.3 turbo", "58": "B5244T3 2.4 turbo",
    "59": "B5254T2 2.5 turbo", "60": "B5254T10 2.5 turbo", "61": "B5244S 2.4 (5-cyl)",
    "63": "B5244T7 2.4 turbo", "64": "B5244S6 2.4 (5-cyl)", "65": "B5244S2 2.4 (5-cyl)",
    "66": "B5244S5 2.4 (5-cyl)", "67": "B5254T7 2.5 turbo (T5, 227 hp)",
    "68": "B5254T3 2.5 turbo (T5, 218-220 hp)", "69": "D5244T5 2.4 diesel",
    "71": "D5244T4 2.4 D5 diesel", "75": "D4204T 2.0 diesel", "76": "D4164T 1.6 diesel",
    "77": "D5244T8 2.4 D5 diesel", "79": "D5244T 2.4 D5 diesel", "81": "D5244T7 2.4 D5 diesel",
    "84": "D4162T 1.6 diesel", "85": "B8444S 4.4 V8", "90": "B6284T 2.8 T6 twin-turbo",
    "91": "B6294T 2.9 T6 twin-turbo", "92": "B6294S2 2.9", "94": "B6294S 2.9", "97": "B6304S 2.9",
    "98": "B6324S 3.2", "99": "B6304T2/T4 3.0 T6 turbo",
}

# 2010+ North American VINs use their own engine list (only the sure ones here).
ENGINES_2010 = {
    "26": "B4204T12 2.0 T5 Drive-E", "27": "B4204T10 2.0 T6 Drive-E", "38": "B5244S4 2.4i (5-cyl)",
    "39": "B5244S7 2.4i (5-cyl, PZEV)", "40": "B4204T11 2.0 T5 Drive-E",
}

# Petrol 5-cylinders and 2.0T of the P1 era run the Bosch ME9.0 (Gordon's ECU).
ME9_ENGINES = {"38", "39", "61", "64", "65", "66", "67", "68"}

_YEAR_CODES = "ABCDEFGHJKLMNPRSTVWXY123456789"   # 1980..2009, then repeats from 2010


def model_year(code, first=None, last=None):
    """Position 10 -> model year; uses the model's years to pick the right cycle."""
    if not code or code.upper() not in _YEAR_CODES:
        return None
    i = _YEAR_CODES.index(code.upper())
    choices = [1980 + i, 2010 + i]
    if first and last:
        fit = [y for y in choices if first - 1 <= y <= last + 1]
        if fit:
            return fit[0]
    return choices[1] if choices[1] <= 2030 and i < 20 else choices[0]


def describe_vin(vin):
    """{make, model, body, engine, engine_code, year, platform, me9} -- best effort.

    Handles the 2010+ North American layout too, where Volvo moved the model
    letters to positions 7-8 and the engine code to 4-5.
    """
    out = {"make": None, "model": None, "body": None, "engine": None,
           "engine_code": None, "year": None, "platform": platform_from_vin(vin), "me9": False}
    if not vin or len(vin) != 17:
        return out
    vin = vin.upper()
    wmi = vin[:3]
    out["make"] = "Volvo" if wmi in WMI else None
    model_c, body_c, eng_c = vin[3], vin[4], vin[5:7]
    engines = ENGINES
    if model_c not in MODELS and vin[6] in MODELS:      # 2010+ US/Canada layout
        model_c, body_c, eng_c = vin[6], vin[7], vin[3:5]
        engines = ENGINES_2010
    m = MODELS.get(model_c)
    if m:
        name, plat, first, last = m
        if plat == "P1" and body_c in P1_BODY:
            name = P1_BODY[body_c]
        out["model"] = name
        out["platform"] = out["platform"] or plat
        out["year"] = model_year(vin[9], first, last)
    else:
        out["year"] = model_year(vin[9])
    out["body"] = BODY.get(body_c)
    out["engine_code"] = eng_c
    out["engine"] = engines.get(eng_c)
    out["me9"] = out["platform"] == "P1" and eng_c in ME9_ENGINES
    return out


def decode_ecu_ident(raw):
    """Part numbers out of an ECU identification reply (B9 F0).

    Volvo sends 8-digit part numbers as 4 BCD bytes; anything printable is kept
    as text too. Returns (part_numbers, text)."""
    raw = bytes(raw)
    parts = []
    i = 0
    while i + 4 <= len(raw):
        chunk = raw[i:i + 4]
        if all((b >> 4) <= 9 and (b & 0xF) <= 9 for b in chunk):
            pn = "".join(f"{b:02X}" for b in chunk)
            if pn.strip("0"):
                parts.append(pn)
            i += 4
        else:
            i += 1
    text = "".join(chr(b) if 32 <= b < 127 else " " for b in raw)
    words = [w for w in text.split() if len(w) >= 4]
    return parts, " ".join(words)


def decode_module_ident(raw):
    """Part numbers out of a body D2 module's software reply (B9 F0).

    Some modules (seen on the Haldex DEM) return each part number as BCD digits
    followed by an ASCII revision letter after a space or two, e.g. "8667461  A".
    The fixed 4-byte BCD rule straddles that boundary and invents numbers, so
    when such a revision pattern is present we split on the revision letters
    instead; otherwise we fall back to the engine rule (``decode_ecu_ident``).
    A revision is an ASCII A-Z that directly follows a space, which tells a real
    revision letter apart from the byte 0x41 ('A') merely being the digits "41".
    Returns (part_numbers, text)."""
    raw = bytes(raw)
    has_rev = any(0x41 <= b <= 0x5A and i > 0 and raw[i - 1] == 0x20
                  for i, b in enumerate(raw))
    if not has_rev:
        return decode_ecu_ident(raw)
    parts, digits = [], ""
    for i, b in enumerate(raw):
        if 0x41 <= b <= 0x5A and i > 0 and raw[i - 1] == 0x20:   # revision letter
            pn = digits.lstrip("0")
            if pn:
                parts.append(f"{pn} {chr(b)}")
            digits = ""
        elif b == 0x20:                                          # padding space
            continue
        elif (b >> 4) <= 9 and (b & 0xF) <= 9:                   # BCD digit pair
            digits += f"{b:02X}"
        else:                                                   # other separator
            pn = digits.lstrip("0")
            if pn:
                parts.append(pn)
            digits = ""
    pn = digits.lstrip("0")
    if pn:
        parts.append(pn)
    text = "".join(chr(b) if 32 <= b < 127 else " " for b in raw)
    words = [w for w in text.split() if len(w) >= 4]
    return parts, " ".join(words)


# P1 CEM "Tyre circumference" option. Values 1..9 map to 1905..2025 mm in 15 mm
# steps; 16 = 2040 mm. From MarvinParanoid/VolvoDiagToolkit's config-cem.yaml
# (MIT). These are the only factory steps. The byte position in the B9 FC reply
# is not yet confirmed on a car, so the decode is best-effort and labelled so.
TYRE_CIRCUMFERENCE_MM = {i: 1905 + (i - 1) * 15 for i in range(1, 10)}
TYRE_CIRCUMFERENCE_MM[16] = 2040
_TYRE_CFG_BYTE = 6


def tyre_circumference_mm(index):
    """mm for a P1 tyre-circumference option index, or None if not a known step."""
    return TYRE_CIRCUMFERENCE_MM.get(index)


def decode_vehicle_config(raw):
    """Best-effort decode of the CEM vehicle-configuration reply (B9 FC).

    Volvo's full option list isn't public, so this keeps the raw bytes (what
    VIDA/VDASH decode against their own tables) and pulls out the one option
    whose mapping is known and factory-limited: tyre circumference. The byte
    position isn't confirmed on a car yet, so `tyre` is marked unverified.
    Returns a dict the Identify screen renders.
    """
    raw = bytes(raw)
    hexstr = " ".join(f"{b:02X}" for b in raw)
    out = {"raw": raw, "hex": hexstr, "tyre": None}
    if len(raw) > _TYRE_CFG_BYTE:
        idx = raw[_TYRE_CFG_BYTE]
        out["tyre"] = {"index": idx, "mm": tyre_circumference_mm(idx)}
    return out
