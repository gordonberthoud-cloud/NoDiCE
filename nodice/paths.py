"""Where NoDiCE keeps its files, the way normal Windows programs do.

    Error log   %LOCALAPPDATA%\\NoDiCE\\logs\\NoDiCE-errors.log
    CAN logs    %LOCALAPPDATA%\\NoDiCE\\can-logs (every frame of each Read / Flash)
    Settings    %APPDATA%\\NoDiCE\\settings.json (+ the GitHub key)
    Data logs   Documents\\NoDiCE\\Logs        (default; you can pick another)

On Linux/macOS (tests, source checkouts) the same layout goes under ~/.local
and ~/.config so nothing ever lands loose in the home folder.
"""

import os
import sys

APP = "NoDiCE"


def _home():
    return os.path.expanduser("~")


def local_data_dir():
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.path.join(_home(), "AppData", "Local")
    else:
        base = os.environ.get("XDG_STATE_HOME") or os.path.join(_home(), ".local", "state")
    return os.path.join(base, APP)


def config_dir():
    """Roaming per-user settings (%APPDATA%\\NoDiCE on Windows)."""
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or os.path.join(_home(), "AppData", "Roaming")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(_home(), ".config")
    return os.path.join(base, APP)


def settings_path():
    return os.path.join(config_dir(), "settings.json")


def log_dir():
    return os.path.join(local_data_dir(), "logs")


def error_log_path():
    return os.path.join(log_dir(), "NoDiCE-errors.log")


def temp_log_dir():
    """Where Start Logging keeps its sessions until Save Log (out of the user's way)."""
    return os.path.join(local_data_dir(), "temp-logs")


def can_log_dir():
    """CAN traffic recorded during each Read and Flash."""
    return os.path.join(local_data_dir(), "can-logs")


def xref_cache_dir():
    """Cross-reference results, one file per pair of binaries (rebuilt only if they change)."""
    return os.path.join(local_data_dir(), "xref-cache")


def default_datalog_folder():
    return os.path.join(_home(), "Documents", APP, "Logs")


def open_in_explorer(path):
    """Show a folder (or select a file) in Explorer / the system file browser."""
    import subprocess
    folder = path if os.path.isdir(path) else os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    if sys.platform == "win32":
        if os.path.isfile(path):
            subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
        else:
            os.startfile(folder)  # noqa: S606 -- user's own folder
    elif sys.platform == "darwin":
        subprocess.Popen(["open", folder])
    else:
        subprocess.Popen(["xdg-open", folder])
