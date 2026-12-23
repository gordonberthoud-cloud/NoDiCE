"""D2 request catalog — ported from the old tool's D2Messages.cpp.

Each helper returns the CAN frames for one request, ready to send on the D2
channel. ECU addresses come from the old D2ECUType enum.

Read-only requests (identity, VIN, config, read-by-address) are safe to send:
the worst case is no reply. Write/erase/bootloader requests are intentionally
NOT included here yet -- those belong to the later, carefully-guarded flashing
work.
"""

from .framing import encode_request


class ECU:
    """D2 ECU addresses (from D2ECUType)."""

    BCM = 0x01
    CPM = 0x18
    DEM = 0x1A      # Differential Electronic Module (Haldex AWD)
    CCM = 0x29      # climate control
    CEM = 0x50
    DIM = 0x51
    ICM = 0x54
    ECM_ME = 0x7A   # engine ECU (petrol) -- Gordon's ME9.0 target
    TCM = 0x6E
    SRS = 0x58


# ---- read-only requests ------------------------------------------------------

def request_vin():
    """Ask the CEM for the VIN (0xB9 0xFB)."""
    return encode_request(ECU.CEM, [0xB9, 0xFB])


def request_vehicle_configuration():
    """Ask the CEM for the vehicle configuration (0xB9 0xFC)."""
    return encode_request(ECU.CEM, [0xB9, 0xFC])


def enable_communication():
    """CEM 'enable communication' (0xD8) -- the old tool's first contact step."""
    return encode_request(ECU.CEM, [0xD8])


def read_data_by_address(ecu_id, addr, size):
    """Read `size` bytes at `addr` from `ecu_id` (0xB4 21 34 ...).

    The old tool's createReadDataByAddrMsg() sends 21 34 as decimal numbers, a
    typo: its TF80 gearbox reader sends the same request in hex.
    """
    b1 = (addr >> 24) & 0xFF
    b2 = (addr >> 16) & 0xFF
    b3 = (addr >> 8) & 0xFF
    b4 = addr & 0xFF
    return encode_request(ecu_id, [0xB4, 0x21, 0x34], [b1, b2, b3, b4, size & 0xFF])


def read_data_by_offset(ecu_id, offset, size):
    """Read by offset (0xA7 ...). Port of createReadDataByOffsetMsg()."""
    return encode_request(
        ecu_id,
        [0xA7],
        [(offset >> 16) & 0xFF, (offset >> 8) & 0xFF, offset & 0xFF, 1, size & 0xFF],
    )


def register_memory_request(addr, data_length):
    """Register a RAM address for live logging (0xAA 0x50 ...).

    Port of makeRegisterAddrRequest(); addressed to the engine ECU. This is
    the core of how D2 logging subscribes to live values.
    """
    b1 = (addr >> 16) & 0xFF
    b2 = (addr >> 8) & 0xFF
    b3 = addr & 0xFF
    return encode_request(ECU.ECM_ME, [0xAA, 0x50], [b1, b2, b3, data_length & 0xFF])


def unregister_all_memory():
    """Clear all registered logging addresses (0xAA 0x00)."""
    return encode_request(ECU.ECM_ME, [0xAA, 0x00])


def read_dtcs(ecu_id):
    """Read a module's Volvo D2 trouble codes (0xAE 0x11).

    The engine-ECU case (ECM_ME) is what Gordon's car was proven on; the same
    request works for any module that keeps a 2-byte D2 code list (DEM/Haldex,
    CEM, SRS, ...). Read-only.
    """
    return encode_request(ecu_id, [0xAE, 0x11])


def clear_dtcs(ecu_id):
    """Clear a module's D2 trouble codes (0xAF 0x11). Port of clearDTCMsgs()."""
    return encode_request(ecu_id, [0xAF, 0x11])


# ---- dashboard (DIM) display settings ---------------------------------------
# EXPERIMENTAL. These come from a VIDA capture noted in research, not from the
# old tool's source, and have NOT been confirmed on a car. They are writes to
# the cluster on the 125k (MS) bus; the DIM acknowledges with 0xF8. The UI
# marks them experimental and they are gated to platforms with a DIM.

def dim_set_temp_unit(celsius):
    """Outside-temperature unit: True = Celsius, False = Fahrenheit (B8 ...)."""
    return encode_request(ECU.DIM, [0xB8, 0x02, 0x01, 0x01 if celsius else 0x00])


def dim_set_clock_24h(h24):
    """Clock format: True = 24-hour, False = 12-hour (B8 ...)."""
    return encode_request(ECU.DIM, [0xB8, 0x03, 0x01, 0x01 if h24 else 0x00])


def dim_gauge_sweep():
    """Sweep the gauges once (B2 02) -- a visible self-test."""
    return encode_request(ECU.DIM, [0xB2, 0x02])


def dim_lamp_test():
    """Turn on the cluster warning lamps briefly (B0 09 IO control)."""
    return encode_request(ECU.DIM, [0xB0, 0x09, 0x01, 0xFF])


def set_dim_time(hours, minutes):
    """Set the instrument-cluster clock (DIM, 0xB0 07 01 FF + minutes-of-day).

    Port of D2Messages::setCurrentTime. The old flasher sends it on the 125k
    (MS) bus after every read/flash, because sleeping the network resets it.
    """
    value = minutes + hours * 60
    return encode_request(ECU.DIM, [0xB0, 0x07, 0x01, 0xFF], [(value >> 8) & 0xFF, value & 0xFF])
