"""Share one opened adapter between everything in NoDiCE that needs it.

Most J2534 drivers only let a device be opened once at a time. A read, the
Logger or the CAN page open it for as long as they run; the battery voltage
reader only needs it for a moment. `acquire` hands out the already-open
adapter when there is one, and the adapter is closed when the last user
releases it.
"""

import threading

from .api import J2534Library

_lock = threading.Lock()
_open = {}          # dll path -> [J2534Library, users]


def acquire(dll_path):
    """The opened adapter for this driver (opening it if nobody has it open)."""
    with _lock:
        entry = _open.get(dll_path)
        if entry is not None:
            entry[1] += 1
            return entry[0]
        # A wireless adapter brings its own library (see wican_j2534.py).
        lib = dll_path.library() if hasattr(dll_path, "library") else J2534Library(dll_path)
        lib.load()
        lib.open()
        _open[dll_path] = [lib, 1]
        return lib


def lend(lib):
    """Hand out this library, which is open already, until its release()."""
    with _lock:
        if lib.dll_path in _open:
            raise RuntimeError("this adapter is open already")
        _open[lib.dll_path] = [lib, 1]


def acquire_if_open(dll_path):
    """Like acquire, but only when someone already has the adapter open."""
    with _lock:
        entry = _open.get(dll_path)
        if entry is None:
            return None
        entry[1] += 1
        return entry[0]


def release(lib):
    with _lock:
        entry = _open.get(lib.dll_path)
        if entry is None or entry[0] is not lib:
            lib.close()
            return
        entry[1] -= 1
        if entry[1] > 0:
            return
        del _open[lib.dll_path]
    lib.close()


def is_open(dll_path):
    with _lock:
        return dll_path in _open
