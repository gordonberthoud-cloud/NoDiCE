"""Keep Windows (and the screen) awake while a read, flash or logging session runs.

Sleep suspends USB, which cuts the J2534 adapter mid-job. Many laptops use
"Modern Standby": once the screen turns off they drop into a low-power state
even when a program asked only for the *system* to stay awake. So NoDiCE asks
for both the system and the display, two ways:

* SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED)
* a power request (PowerCreateRequest / PowerSetRequest) for "system",
  "display" and "execution required" -- what Modern Standby actually honours

`keep_awake(True)` is also safe to call again every so often (the app does,
while a job runs) to reset the idle timers. Does nothing on other systems.
"""

import sys

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002

# POWER_REQUEST_TYPE
PowerRequestDisplayRequired = 0
PowerRequestSystemRequired = 1
PowerRequestExecutionRequired = 3
_REQUEST_TYPES = (PowerRequestDisplayRequired, PowerRequestSystemRequired, PowerRequestExecutionRequired)

POWER_REQUEST_CONTEXT_VERSION = 0
POWER_REQUEST_CONTEXT_SIMPLE_STRING = 0x1

_request = None     # handle while held


def _power_request(on):
    global _request
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.windll.kernel32
    if on and _request is None:
        class REASON_CONTEXT(ctypes.Structure):
            _fields_ = [("Version", wintypes.ULONG), ("Flags", wintypes.DWORD),
                        ("SimpleReasonString", wintypes.LPWSTR)]
        k32.PowerCreateRequest.restype = wintypes.HANDLE
        ctx = REASON_CONTEXT(POWER_REQUEST_CONTEXT_VERSION, POWER_REQUEST_CONTEXT_SIMPLE_STRING,
                             "NoDiCE is talking to the car")
        handle = k32.PowerCreateRequest(ctypes.byref(ctx))
        if handle and handle != wintypes.HANDLE(-1).value:
            for t in _REQUEST_TYPES:
                k32.PowerSetRequest(wintypes.HANDLE(handle), t)
            _request = handle
    elif not on and _request is not None:
        for t in _REQUEST_TYPES:
            k32.PowerClearRequest(wintypes.HANDLE(_request), t)
        k32.CloseHandle(wintypes.HANDLE(_request))
        _request = None
    return _request is not None


def keep_awake(on):
    """True while a job runs (call again any time to refresh), False after. Never raises."""
    if sys.platform != "win32":
        return False
    ok = False
    try:
        import ctypes
        flags = ES_CONTINUOUS | ((ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED) if on else 0)
        ok = bool(ctypes.windll.kernel32.SetThreadExecutionState(flags))
    except Exception:  # noqa: BLE001 - best effort
        pass
    try:
        ok = _power_request(on) or ok
    except Exception:  # noqa: BLE001 - best effort
        pass
    return ok
