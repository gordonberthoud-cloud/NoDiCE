"""Discover installed J2534 adapters from the Windows registry.

Every J2534 adapter installer registers itself under a well-known registry
key defined by the standard:

    HKEY_LOCAL_MACHINE\\SOFTWARE\\PassThruSupport.04.04\\<device name>

On 64-bit Windows a 32-bit Python also sees them under the WOW6432Node mirror.
Each device key stores its display name, vendor, and -- most importantly --
`FunctionLibrary`, the full path to the driver .dll we need to load.

This is the same information the old tool read; we read it directly rather
than guessing a path.
"""

from dataclasses import dataclass

try:
    import winreg  # Windows only
    _HAVE_WINREG = True
except ImportError:  # developing on non-Windows
    winreg = None
    _HAVE_WINREG = False


PASSTHRU_KEY = r"SOFTWARE\PassThruSupport.04.04"
PASSTHRU_KEY_WOW = r"SOFTWARE\WOW6432Node\PassThruSupport.04.04"


@dataclass
class InstalledDevice:
    """One J2534 adapter the system knows about."""

    name: str              # e.g. "Mongoose Pro JLR"
    vendor: str            # e.g. "Drew Technologies, Inc."
    function_library: str  # full path to the driver .dll
    registry_key: str      # where this was found (for debugging)

    def __str__(self):
        return f"{self.name}  [{self.vendor}]  -> {self.function_library}"


def _read_devices_under(root_path):
    devices = []
    try:
        root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, root_path)
    except OSError:
        return devices
    try:
        index = 0
        while True:
            try:
                subname = winreg.EnumKey(root, index)
            except OSError:
                break
            index += 1
            full = root_path + "\\" + subname
            try:
                sub = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, full)
            except OSError:
                continue
            try:
                name = _value(sub, "Name", subname)
                vendor = _value(sub, "Vendor", "")
                lib = _value(sub, "FunctionLibrary", "")
                if lib:
                    devices.append(
                        InstalledDevice(
                            name=name,
                            vendor=vendor,
                            function_library=lib,
                            registry_key=full,
                        )
                    )
            finally:
                sub.Close()
    finally:
        root.Close()
    return devices


def _value(key, value_name, default):
    try:
        data, _type = winreg.QueryValueEx(key, value_name)
        return str(data)
    except OSError:
        return default


def list_installed_devices():
    """Return every installed J2534 adapter (both native and WOW6432Node).

    Returns an empty list on non-Windows systems or when none are installed.
    """
    if not _HAVE_WINREG:
        return []
    seen = {}
    for root_path in (PASSTHRU_KEY, PASSTHRU_KEY_WOW):
        for dev in _read_devices_under(root_path):
            # De-duplicate on the driver path.
            seen.setdefault(dev.function_library.lower(), dev)
    return list(seen.values())
