"""ctypes mirrors of the J2534 C structures.

ctypes is Python's built-in way to call functions in a Windows .dll and to lay
out C structures in memory exactly as the driver expects. These three structs
are defined by the J2534 v04.04 spec; the field order and types must match
exactly or the driver will misread the data.
"""

import ctypes

from .constants import PASSTHRU_MSG_DATA_SIZE


class PASSTHRU_MSG(ctypes.Structure):
    """One message to or from the adapter.

    For raw CAN, the first 4 bytes of `Data` are the CAN identifier in
    big-endian order, followed by the CAN payload bytes. `DataSize` is the
    total number of valid bytes in `Data` (so 4 + payload length). This is the
    exact layout the old VolvoTools code used.
    """

    _fields_ = [
        ("ProtocolID", ctypes.c_ulong),
        ("RxStatus", ctypes.c_ulong),
        ("TxFlags", ctypes.c_ulong),
        ("Timestamp", ctypes.c_ulong),
        ("DataSize", ctypes.c_ulong),
        ("ExtraDataIndex", ctypes.c_ulong),
        ("Data", ctypes.c_ubyte * PASSTHRU_MSG_DATA_SIZE),
    ]


class SCONFIG(ctypes.Structure):
    """A single configuration parameter + value (e.g. DATA_RATE = 500000)."""

    _fields_ = [
        ("Parameter", ctypes.c_ulong),
        ("Value", ctypes.c_ulong),
    ]


class SCONFIG_LIST(ctypes.Structure):
    """A list of SCONFIG items, passed to the SET_CONFIG ioctl."""

    _fields_ = [
        ("NumOfParams", ctypes.c_ulong),
        ("ConfigPtr", ctypes.POINTER(SCONFIG)),
    ]


def make_sconfig_list(params):
    """Build an SCONFIG_LIST from a list of (parameter_id, value) pairs.

    Returns (sconfig_list, backing_array). Keep a reference to BOTH while the
    ioctl runs, or Python may free the backing array early.
    """
    arr = (SCONFIG * len(params))()
    for i, (parameter, value) in enumerate(params):
        arr[i].Parameter = parameter
        arr[i].Value = value
    cfg = SCONFIG_LIST()
    cfg.NumOfParams = len(params)
    cfg.ConfigPtr = ctypes.cast(arr, ctypes.POINTER(SCONFIG))
    return cfg, arr
