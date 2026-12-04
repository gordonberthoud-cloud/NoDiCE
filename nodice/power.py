"""Keep Windows from sleeping while a read or flash runs.

Sleep suspends USB, which cuts the J2534 adapter mid-job. SetThreadExecutionState
with ES_CONTINUOUS holds the request until it's cleared (the screen may still
turn off; that's harmless). Does nothing on other systems.
"""

import sys

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001


def keep_awake(on):
    """True while a job runs, False after. Never raises."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        flags = ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if on else 0)
        return bool(ctypes.windll.kernel32.SetThreadExecutionState(flags))
    except Exception:  # noqa: BLE001 - best effort
        return False
