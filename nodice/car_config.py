"""Decode the Volvo P1 CEM car-configuration block into plain English.

Read-only. The CEM (Central Electronic Module, D2 address 0x50) holds the car's
programmed configuration. NoDiCE reads it with the D2 identity service:

    B9 FB   vehicle identity   (VIN, chassis, market code, ...)
    B9 FC   car configuration  (one option per byte: tyre size, trip computer,
                                language, lights, locking, ...)

CHANGING any of it is a different matter: the CEM only accepts a configuration
write after a security unlock (D2 service A3) using the car's own 6-byte CEM
PIN, and the exact write command isn't public either. NoDiCE has neither, so
this module is read + decode ONLY. Nothing here sends a write.

The option names and value lists come from MarvinParanoid/VolvoDiagToolkit's
definitions/volvo/p1/config-cem.yaml (MIT licence), which decoded them from
VIDA's own CarCom database for a P1 (EcuVariant 1175, a V50). The head of the
block (about bytes 2..45) is verified field-for-field against VIDA on a real
car; the tail drifts a little and a few value lists are incomplete, so the tail
is flagged as "less certain". Where a byte's value isn't in the known list it is
shown honestly as unknown rather than guessed. The option names apply to the P1
family (S40 / V50 / C30 / C70); other D2 Volvos read the same way but their
option layout can differ.
"""

import re

# A value of 0xFF means the option is unset / "parameter error" on every option,
# so it is handled separately rather than listed in each map below.
NOT_SET = 0xFF

# Byte 0 (length/marker, e.g. 0x8C) and byte 1 are a block header, not options.
HEADER_BYTES = (0, 1)

# The head of the block is verified against VIDA; from here on the decode is
# less certain (names/values can be off). Shown to the user as a caveat.
VERIFIED_LAST_BYTE = 45

# byte -> (option name, {raw value: plain-English meaning}).
# Generated from config-cem.yaml (MIT, MarvinParanoid/VolvoDiagToolkit).
CAR_CONFIG_OPTIONS = {
    2: ('Vehicle sub type', {1: 'S40', 2: 'C30', 3: 'V50', 4: 'C70', 5: 'Sports Leisure Vehicle'}),
    3: ('Doors', {2: '5 doors', 3: '4 doors', 6: '2 doors', 7: '3 doors'}),
    4: ('Gearbox', {1: 'M56', 2: 'Faulty value', 3: 'Faulty value', 4: 'AW50', 5: 'AW50 AWD', 7: 'M66', 8: 'M66 AWD', 9: 'MTX75', 16: 'MMT6', 17: 'IB5', 18: 'Faulty value', 19: 'Faulty value'}),
    5: ('Gearbox type', {1: 'Manual gearbox', 2: 'Automatic gearbox'}),
    6: ('Tyre circumference', {1: '1905 mm', 2: '1920 mm', 3: '1935 mm', 4: '1950 mm', 5: '1965 mm', 6: '1980 mm', 7: '1995 mm', 8: '2010 mm', 9: '2025 mm', 16: '2040 mm'}),
    7: ('Brake system', {3: 'STC', 4: 'DSTC', 16: 'Standard brakes'}),
    8: ('Cruise control', {1: 'No', 2: 'Yes'}),
    9: ('Speed warning device', {1: 'No', 2: 'Yes'}),
    10: ('Instrument cluster calibration', {1: 'Parameter file for USA', 2: 'Parameter file for ENGLAND', 3: 'Parameter file for CANADA', 4: 'Parameter file for OVERSEAS', 5: 'Parameter file for EUROPE'}),
    11: ('Steering position', {1: 'Left hand drive', 2: 'Right hand drive'}),
    12: ('Climate unit', {1: 'Standard', 2: 'Air Condition', 3: 'ECC'}),
    13: ('Additional heater', {1: 'No', 2: 'Yes', 3: 'With timer'}),
    14: ('Extra Heater', {1: 'No', 2: 'Yes'}),
    15: ('Light in outer mirrors', {1: 'No', 2: 'Yes'}),
    16: ('Belt reminder', {1: 'EU type', 2: 'US type incl. key warning', 3: 'EU type, -5 star EURO-NCAP log', 4: 'EU type, -5 star logic, front system', 5: 'EU type, -5 star logic, driver and rear system', 6: 'EU type, -5 star logic, only driver system', 7: 'US type, US logic', 8: 'US type, US logic, front system', 9: 'US type, US logic, driver and rear system'}),
    17: ('Inside rear view mirror type', {1: 'Manual dimming', 2: 'Automatic dimming'}),
    18: ('Bifuel', {1: 'No', 2: 'Bifuel, LPG', 3: 'Bifuel, CNG'}),
    19: ('Rear view mirrors', {1: 'Manual retractable mirror', 2: 'Electrical retractable mirror'}),
    20: ('Memory function', {1: 'No', 2: 'Yes', 3: 'Yes, on driver and passenger side'}),
    21: ('Fuel', {1: 'Petrol', 2: 'Diesel'}),
    22: ('Lock type Central locking', {1: 'Standard', 2: 'Double locking', 3: 'Double locking US, CAB'}),
    23: ('Engine', {6: 'B4164S3', 7: 'B4204S3', 18: 'B5254T3', 19: 'Faulty value', 20: 'Faulty value', 21: 'Faulty value', 22: 'B4184S8', 23: 'B4184S11', 25: 'B5244S5', 35: 'B5244S7', 36: 'B5244S4', 37: 'D4204T', 38: 'D5244T3', 39: 'D5244T8', 40: 'D4204T2', 41: 'D4164T', 48: 'Faulty value', 49: 'Faulty value', 50: 'Faulty value', 51: 'D5244T9'}),
    24: ('Frequency remote', {16: '433.92 Mhz', 17: '433.92 Mhz, without panic function', 19: '315.00 Mhz, without panic function', 20: '315.00 Mhz, Low effect without panic function for Japan', 21: '315.00 Mhz, High effect with panic function', 23: '315.00 Mhz, High effect with limited panic function for Hong Kong', 24: '868.00 MHz'}),
    25: ('Trip computer', {1: 'No', 2: 'Yes', 3: 'Extended with MPH'}),
    26: ('Automatic locking', {1: 'No', 2: 'Yes'}),
    27: ('Acknowl. Signal Lock/Alarm', {1: 'Lock acknowledge (not unlock)', 2: 'Lock/unlock acknowledge'}),
    28: ('Private locking', {1: 'No', 2: 'Yes'}),
    29: ('Alarm', {1: 'No', 2: 'Yes'}),
    30: ('Massmovement sensor for alarm', {1: 'No', 2: 'Yes', 3: 'With 2 massmovement sensors', 4: 'Interior Movement Sensor'}),
    31: ('Level sensor alarm', {1: 'No', 2: 'Yes'}),
    32: ('Alternator', {1: '120A PWM', 2: '150A PWM', 3: '150A MFR', 4: '150A LIN, Bosch', 5: '150A LIN, Denso'}),
    33: ('Neutral control automatic gear', {1: 'No', 2: 'Yes'}),
    34: ('Headlights, symmetry', {1: 'US symmetry', 2: 'Left asymmetry', 3: 'Right asymmtery', 4: 'Left asymmetry POLICE'}),
    35: ('Day running lights', {1: 'Always dipped headlight except in position P', 2: 'Standard', 3: 'Dipped light in all positions'}),
    36: ('Head lamp adjuster', {1: 'No', 2: 'Manual', 3: 'Automatic'}),
    37: ('Foglights in spoiler', {1: 'No', 2: 'Yes'}),
    38: ('Rear foglight towfunction', {1: 'Foglights running even when trailer is connected', 2: 'Only trailers foglights are running'}),
    39: ('Seat heat calibration', {1: 'No', 2: 'Low 28C-High 35C', 4: 'Low 30C-High 36C', 5: 'Low 30C-High 37C', 6: 'Low 31C-High 37C', 7: 'Low 31C-High 38C', 8: 'Low 32C-High 38C', 16: 'Low 33C-High 39C', 18: 'Low 34C-High 40C', 20: 'Low 35C-High 41C', 22: 'Low 36C-High 43C'}),
    40: ('Language', {1: 'Swedish', 2: 'Danish', 3: 'Finnish', 4: 'English (GB)', 5: 'German', 6: 'Dutch', 7: 'French', 8: 'Italian', 9: 'Spanish', 16: 'Portuguese', 17: 'English (US)', 18: 'Canadian french', 19: 'Japanese (Katakana)', 20: 'Portuguese (Brazil)', 21: 'English with number codes', 22: 'Hungarian', 23: 'Turkish', 24: 'Czech', 25: 'Russian', 32: 'Polish'}),
    41: ('Fuel tank, capacity', {1: '55 L', 2: '55 L PZEV', 3: '58 L AWD', 4: '62 L'}),
    42: ('Child lock', {2: 'Manual', 3: 'Electrical'}),
    43: ('Startinhibitor manual gearbox', {1: 'No', 2: 'Yes'}),
    44: ('12 volt outlet luggage', {1: 'No', 2: 'Yes'}),
    45: ('Coupé filter', {2: 'With pollen filter', 3: 'Air Quality System'}),
    47: ('Rain sensor', {1: 'No', 2: 'Yes'}),
    48: ('Passive entry/go', {1: 'No', 2: 'Yes'}),
    49: ('Passive alarm activation', {1: 'No', 2: 'Yes'}),
    50: ('Occupant weight sensor (OWS)', {1: 'No', 2: 'Yes'}),
    51: ('Airbag passenger side', {1: 'No', 2: 'Yes'}),
    52: ('Frequency band and step radio', {1: 'Frequency band and step for EU', 2: 'Frequency band and step for USA', 3: 'Frequency band and step for Australia', 4: 'Frequency band and step for Japan'}),
    53: ('Audio equipment', {17: 'Faulty value', 18: "'High Performance'", 19: "'Premium Sound'", 20: "'Premium Sound'", 32: 'Without external amplifier'}),
    54: ('RTI', {1: 'No', 2: 'Yes'}),
    55: ('Road and traffic info, RTI', {1: 'No', 2: 'RTI USA/Canada', 3: 'RTI EU', 4: 'RTI Japan', 5: 'RTI Australia'}),
    56: ('Subwoofer', {1: 'No', 2: 'Yes'}),
    57: ('Parking assistance rear', {1: 'No', 2: 'Yes', 3: 'Front and rear'}),
    60: ('Power train', {1: '2 wheel drive', 2: '4 wheel drive'}),
    61: ('Electrical car heater', {1: 'No', 2: 'With timer', 3: 'Without timer'}),
    62: ('Cupe ventilation', {1: 'No', 2: 'Yes'}),
    63: ('Waste heat utilizer', {1: 'No', 2: 'Yes'}),
    64: ('Accessory electronic module', {1: 'No', 2: 'Yes'}),
    65: ('Call start of parking heater', {1: 'No', 2: 'Yes, via pager', 3: 'Yes, via radio'}),
    66: ('External alarm unit supply', {1: 'No', 2: 'Yes'}),
    67: ('Handsfree telemute function', {1: 'No', 2: 'Yes'}),
    69: ('Driver seat', {1: 'Mechanically adjustable', 2: 'Power driver seat', 3: 'Faulty value'}),
    70: ('Media player', {1: 'Faulty value', 2: 'Faulty value', 3: 'Faulty value', 4: 'Faulty value', 5: 'Player with CD, tuner and integrated amplifier', 6: "CD-player for 6 CD's with integrated tuner", 7: 'Faulty value'}),
    71: ('Telephone', {1: 'No', 2: 'Yes', 3: 'Volvo On Call', 4: 'Volvo On Call Plus preparation', 5: 'Telephone preparation'}),
    72: ('Road friction detection', {1: 'No', 2: 'Yes'}),
    73: ('Redundant brake information', {1: 'With redundant brake switch', 2: 'With brake pedal position sensor', 3: 'With brake pressure sensor'}),
    74: ('Mobile office', {1: 'No', 2: 'Yes'}),
    75: ('Retrigg enabling, If alarm', {1: 'No', 2: 'Yes'}),
    76: ('Headlights, type', {1: 'Halogen lamp without adjuster', 2: 'Halogen lamp with adjuster', 3: 'Gas discharge lamp'}),
    77: ('Speed limitation', {1: '250 km/h', 2: '190 Km/h', 3: '210 Km/h', 4: '220 km/h'}),
    78: ('Cut off switch passenger airbag', {1: 'No', 2: 'Yes'}),
    79: ('Headlamp washer', {1: 'No', 3: 'Yes'}),
    80: ('Unlock setting', {1: '1-step opening', 2: '2-step opening', 3: '1- step opening with slam lock', 4: '2-step opening with slam lock'}),
    81: ('Side windows', {1: 'Hardened glass', 2: 'Laminated glass'}),
    82: ('Foglight function', {1: 'No', 2: 'Without restrictions', 3: 'Not together with high beam'}),
    83: ('Safety belt', {1: 'US type', 2: 'EU/OS type'}),
    84: ('Adaptive steering column', {1: 'No', 2: 'Yes'}),
    85: ('Service interval', {1: 'User defined', 2: '15000 km/12 months/750 h', 3: '7500 miles/12 months/500 h', 4: '12500 miles/12 months/750 h', 5: '12000 km/12 months/500 h', 6: '5000 km/12 months/500 h', 7: '10000 km/12 months/500 h', 8: '30000 km/12 months/650 h', 9: '20000 km/12 months/750 h', 16: '18000 miles/12 months/1100 h', 17: '20000 km/12 months/750 h', 18: '9000 miles/12 months/500 h', 19: '12500 miles/12 months/750 h', 20: '30000 km/12 months/1100 h', 21: '18000 miles/12 months/650 h', 22: '20000 km/12 months/500 h', 23: '6500 miles/12 months/500 h', 24: '15000 km/12 months/500 h', 25: '10000 km/6 months/500 h', 32: '10000 km/12 months/500 h', 33: '20000 km/12 months/750 h', 34: '20000 km/12 months/650 h'}),
    86: ('Trailer Module', {1: 'No', 2: '7-pos socket, rear foglight', 3: '7-pos socket, reverselight', 4: '7-pos socket, power supply', 5: '13-pos socket', 6: '4-pos socket'}),
    87: ('Steering Wheel Module', {1: 'Without steering wheel switches audio', 2: 'With steering wheel switches audio'}),
    88: ('Roof hatch', {1: 'No', 2: 'Yes', 3: 'Retractable roof'}),
    89: ('Voice control', {1: 'No', 2: 'Yes'}),
    90: ('Oil level sensor', {1: 'No', 2: 'Yes'}),
    91: ('Dipped beam', {1: 'No', 2: 'Yes'}),
    92: ('Handset telephone', {1: 'No', 2: 'Yes'}),
    93: ('Microphone', {1: 'No', 2: 'Yes'}),
    94: ('GPS (Global positioning system)', {1: 'No', 2: 'Yes'}),
    95: ('TMC (Traffic Message Channel)', {1: 'No', 2: 'Yes'}),
    96: ('Sunroof included in Comfort closing', {1: 'No', 2: 'Yes'}),
    97: ('Power Steering Type', {1: 'Hydraulic steering gear', 2: 'Electro hydraulic steering gear'}),
    98: ('Particle Filter For Diesel', {1: 'No', 2: 'Yes, with ADM', 3: 'Yes, without ADM'}),
    99: ('Security on MOST', {1: 'No', 2: 'Yes'}),
    100: ('Air condition valve', {1: 'No', 2: 'Yes'}),
    101: ('Brakes diameter/front', {1: '15 inches', 2: '16 inches', 3: '16.5 inches, FNR'}),
    102: ('Blind Spot Information System', {1: 'No', 2: 'Yes'}),
    103: ('Satellite Radio Receiver', {1: 'No', 2: 'Yes'}),
    106: ('Remote lock with open doors', {1: 'No', 2: 'Yes'}),
}

# How many options NoDiCE knows how to name.
N_OPTIONS = len(CAR_CONFIG_OPTIONS)

# VINs never use I, O or Q.
_VIN_RE = re.compile(r"[A-HJ-NPR-Z0-9]{17}")

# The identity (B9 FB) fields, in the order Volvo stores them after the header.
IDENTITY_ORDER = [
    "Configuration issue number", "VIN", "FYON", "Type", "Chassis",
    "Factory code", "Structure week", "Package identity", "Market code",
]


def _find_vin(raw):
    text = "".join(chr(b) if 32 <= b < 127 else " " for b in bytes(raw))
    m = _VIN_RE.search(text.upper())
    return m.group(0) if m else None


def decode_option(byte_index, value):
    """Decode one config byte.

    Returns (name, text, status) where status is one of:
      "header"        -- a block-header byte, not a setting
      "ok"            -- value decoded to a known meaning
      "not_set"       -- 0xFF, the option is unset / parameter error
      "unknown_value" -- a known option but a value not in its list
      "unmapped"      -- a byte with no known option here
    """
    if byte_index in HEADER_BYTES:
        return ("Block header", f"0x{value:02X}", "header")
    opt = CAR_CONFIG_OPTIONS.get(byte_index)
    if opt is None:
        return (f"Unmapped byte {byte_index}", f"0x{value:02X} ({value})", "unmapped")
    name, values = opt
    if value == NOT_SET:
        return (name, "Not set / parameter error", "not_set")
    text = values.get(value)
    if text is None:
        return (name, f"Unknown value 0x{value:02X} ({value})", "unknown_value")
    return (name, text, "ok")


def decode_car_config(raw):
    """Decode a whole B9 FC reply, every byte, into labelled items.

    Returns a dict the Car Config page renders:
      items   -- one entry per byte: {byte, name, raw, value, status, verified}
      hex     -- the raw block as hex
      n_bytes, n_known (fully decoded), n_mapped (known option, incl. unset),
      n_unknown (known option, unrecognised value), n_unmapped (no option here)
    """
    raw = bytes(raw)
    items = []
    for i, value in enumerate(raw):
        name, text, status = decode_option(i, value)
        verified = (
            i <= VERIFIED_LAST_BYTE
            and status in ("ok", "not_set", "unknown_value")
        )
        items.append({"byte": i, "name": name, "raw": value,
                      "value": text, "status": status, "verified": verified})
    n = {"ok": 0, "not_set": 0, "unknown_value": 0, "unmapped": 0, "header": 0}
    for it in items:
        n[it["status"]] += 1
    return {
        "hex": " ".join(f"{b:02X}" for b in raw),
        "items": items,
        "n_bytes": len(raw),
        "n_known": n["ok"],
        "n_mapped": n["ok"] + n["not_set"] + n["unknown_value"],
        "n_unknown": n["unknown_value"],
        "n_unmapped": n["unmapped"],
    }


def decode_identity(raw):
    """Best-effort decode of a B9 FB reply (vehicle identity).

    byte 0 is a length marker, bytes 1-5 the configuration document number in
    BCD, then printable CRLF-separated fields. The VIN is pulled out by pattern
    as the anchor; the rest are labelled in Volvo's documented order, with any
    extra tokens shown honestly as unlabelled.
    Returns {vin, fields: [(label, value)], hex}.
    """
    raw = bytes(raw)
    vin = _find_vin(raw)
    fields = []
    if len(raw) >= 6:
        doc = "".join(f"{b >> 4}{b & 0xF}" for b in raw[1:6])
        if doc.strip("0"):
            fields.append(("Configuration document number", doc))
    text = "".join(chr(b) if 32 <= b < 127 else "\n" for b in raw[6:])
    tokens = [t.strip() for t in re.split(r"\n+", text) if t.strip()]
    for label, tok in zip(IDENTITY_ORDER, tokens):
        fields.append((label, tok))
    for i, tok in enumerate(tokens[len(IDENTITY_ORDER):], 1):
        fields.append((f"Extra field {i}", tok))
    return {"vin": vin, "fields": fields, "hex": " ".join(f"{b:02X}" for b in raw)}
