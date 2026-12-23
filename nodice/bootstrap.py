"""First-run dependency bootstrap (used only when running from source).

The styled window (customtkinter) and the live plots (matplotlib) are not part
of Python's standard library. The NoDiCE.bat launcher runs this first: it checks
the Python version and tkinter, then pip-installs whatever is missing, showing
pip's progress on screen AND copying everything into the launcher's log file so
a failure can be diagnosed. The packaged NoDiCE.exe doesn't need any of this.

Usage: python -m nodice.bootstrap [path-to-log-file]
"""

import importlib.util
import subprocess
import sys

# module name -> pip package name
REQUIRED = {
    "customtkinter": "customtkinter",
    "matplotlib": "matplotlib",
    "bleak": "bleak",            # Bluetooth adapters
    "serial": "pyserial",        # USB adapters of the ELM327 type
}

_log_path = None


def _say(text=""):
    print(text, flush=True)
    if _log_path:
        try:
            with open(_log_path, "a", encoding="utf-8", errors="replace") as fh:
                fh.write(text + "\n")
        except Exception:
            pass


def missing_packages():
    return [pip for mod, pip in REQUIRED.items() if importlib.util.find_spec(mod) is None]


def ensure_dependencies():
    if sys.version_info < (3, 9):
        _say(f"       NoDiCE needs Python 3.9 or newer; this is {sys.version.split()[0]}.")
        return False
    if importlib.util.find_spec("tkinter") is None:
        _say("       This Python is missing tkinter (the window toolkit).")
        _say("       Re-run the Python installer, choose Modify, and tick 'tcl/tk and IDLE'.")
        return False

    missing = missing_packages()
    if not missing:
        _say("       Everything needed is already installed.")
        return True

    _say("       Installing: " + ", ".join(missing) + "  (one-time, needs internet)")
    cmd = [sys.executable, "-m", "pip", "install", "--upgrade",
           "--disable-pip-version-check", "--timeout", "60", *missing]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, errors="replace")
        for line in proc.stdout:
            _say("       " + line.rstrip())
        rc = proc.wait()
    except Exception as exc:
        _say(f"       Automatic setup failed: {exc}")
        rc = 1
    if rc != 0:
        _say("")
        _say("       Automatic setup failed. You can try it by hand with:")
        _say(f"         \"{sys.executable}\" -m pip install " + " ".join(missing))
        return False
    _say("       Setup complete.")
    return True


if __name__ == "__main__":
    if len(sys.argv) > 1:
        _log_path = sys.argv[1]
    sys.exit(0 if ensure_dependencies() else 1)
