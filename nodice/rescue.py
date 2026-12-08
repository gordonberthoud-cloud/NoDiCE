"""Ways out when NoDiCE itself is stuck.

Nothing here touches Tk, so it still works when the window has frozen (the
v0.5.9 popup loop needed Task Manager, and even blocked Check for Updates):

* hang_report()  - writes every thread's stack to the Error Log, so the cause
                   of a freeze can be found afterwards.
* native_ask()   - a plain Windows message box, shown from any thread.
* reinstall()    - downloads the newest NoDiCE-Setup.exe and runs it, without
                   any NoDiCE window. Used by the freeze rescue, by a crash
                   at start-up, and by the "Repair NoDiCE" Start Menu entry
                   (NoDiCE.exe --repair).
"""

import os
import sys
import threading
import time
import traceback

from . import __version__
from .paths import error_log_path

DOWNLOAD_PAGE = "https://github.com/gordonberthoud-cloud/NoDiCE/releases/latest"

# MessageBoxW flags / answers
MB_OK, MB_YESNO, MB_YESNOCANCEL = 0x0, 0x4, 0x3
MB_ICONWARNING, MB_ICONERROR, MB_ICONINFO = 0x30, 0x10, 0x40
MB_TOPMOST, MB_SETFOREGROUND = 0x40000, 0x10000
IDYES, IDNO, IDCANCEL = 6, 7, 2


def _append_log(text):
    path = error_log_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8", errors="replace") as fh:
            fh.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')}  NoDiCE v{__version__} ===\n")
            fh.write(text if text.endswith("\n") else text + "\n")
        return path
    except Exception:
        return None


def stacks_text():
    """Every running thread's current stack, as text."""
    names = {t.ident: t.name for t in threading.enumerate()}
    parts = []
    for ident, frame in sys._current_frames().items():
        parts.append(f"--- thread {names.get(ident, ident)} ---\n")
        parts.append("".join(traceback.format_stack(frame)))
    return "".join(parts)


def hang_report(reason):
    """Log a freeze, with where every thread was, to the Error Log."""
    return _append_log(f"NoDiCE STOPPED RESPONDING: {reason}\n{stacks_text()}")


def native_ask(text, title="NoDiCE", flags=MB_YESNOCANCEL | MB_ICONWARNING, default=IDCANCEL):
    """A Windows message box that needs no NoDiCE window. Returns IDYES /
    IDNO / IDCANCEL / IDOK(1). Off Windows (tests, source runs) it prints and
    returns `default`."""
    if sys.platform == "win32":
        try:
            import ctypes
            return ctypes.windll.user32.MessageBoxW(None, str(text), str(title),
                                                    flags | MB_TOPMOST | MB_SETFOREGROUND)
        except Exception:
            pass
    print(f"[{title}] {text}", file=sys.stderr)
    return default


def reinstall(tell=native_ask):
    """Download and run the newest installer. Returns True if it started.

    The installer (silent, /CLOSEAPPLICATIONS /RELAUNCH=1) closes any NoDiCE
    still running, installs, and starts the new one.
    """
    from . import updater
    if not updater.is_frozen():
        tell("This copy of NoDiCE runs from source, so it can't reinstall itself.\n\n"
             f"Download the installer from:\n{DOWNLOAD_PAGE}", "NoDiCE", MB_OK | MB_ICONINFO, 1)
        return False
    info = updater.latest_installer()
    if info.get("status") == "available":
        result = updater.apply_update(info)
        if result.get("status") in ("installer_started", "ok"):
            return True
        msg = result.get("message", "")
    else:
        msg = info.get("message", "")
    _append_log(f"Repair/reinstall failed: {msg}")
    tell("NoDiCE couldn't download the installer by itself:\n\n" + msg
         + f"\n\nDownload NoDiCE-Setup.exe yourself from:\n{DOWNLOAD_PAGE}",
         "NoDiCE", MB_OK | MB_ICONERROR, 1)
    return False


def run_repair():
    """NoDiCE.exe --repair (Start Menu: "Repair NoDiCE")."""
    answer = native_ask("Download and reinstall the latest NoDiCE?\n\n"
                        "Use this if NoDiCE freezes, won't start, or can't update itself. "
                        "Your settings, logs and files are kept.",
                        "Repair NoDiCE", MB_YESNO | MB_ICONINFO, IDNO)
    if answer == IDYES:
        reinstall()


def startup_crash(exc):
    """NoDiCE failed before its window came up: log it and offer a repair."""
    _append_log("NoDiCE FAILED TO START:\n"
                + "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))
    answer = native_ask(f"NoDiCE couldn't start:\n\n{exc}\n\n"
                        "The details are in the Error Log:\n" + error_log_path()
                        + "\n\nDownload and reinstall the latest NoDiCE now?",
                        "NoDiCE", MB_YESNO | MB_ICONERROR, IDNO)
    if answer == IDYES:
        reinstall()
