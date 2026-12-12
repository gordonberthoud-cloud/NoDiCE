"""Ways out when NoDiCE itself is stuck.

Nothing here touches Tk, so it still works when the window has frozen (the
v0.5.9 popup loop needed Task Manager, and even blocked Check for Updates):

* hang_report()  - writes every thread's stack to the Error Log, so the cause
                   of a freeze can be found afterwards.
* native_ask()   - a plain Windows message box, shown from any thread.
* reinstall()    - downloads the newest NoDiCE-Setup.exe and runs it, without
                   any NoDiCE window. run_repair() also lets you pick an
                   OLDER version to go back to. Used by the freeze rescue, by a crash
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


def log_note(text):
    """Add a one-off note to the Error Log."""
    return _append_log(text)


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


def install_version(info, tell=native_ask):
    """Download and run one specific release's installer (repair, or go back
    to an older NoDiCE). Returns True if the installer started."""
    from . import updater
    if not updater.is_frozen():
        tell("This copy of NoDiCE runs from source, so it can't reinstall itself.\n\n"
             f"Download the installer from:\n{DOWNLOAD_PAGE}", "NoDiCE", MB_OK | MB_ICONINFO, 1)
        return False
    result = updater.apply_update(dict(info, kind="installer"))
    if result.get("status") in ("installer_started", "ok"):
        return True
    msg = result.get("message", "")
    _append_log(f"Installing {info.get('version')} failed: {msg}")
    tell(f"Couldn't install NoDiCE {info.get('version')}:\n\n{msg}\n\n"
         f"You can download it yourself from:\n{DOWNLOAD_PAGE}", "NoDiCE", MB_OK | MB_ICONERROR, 1)
    return False


# Versions with a known serious bug, flagged in the list (not hidden).
KNOWN_BAD = {"0.5.9": "popups freeze NoDiCE - avoid"}


def describe(info, installed=__version__):
    """One line of the version list: 'v0.5.10   2026-12-08   (installed)'."""
    from . import updater
    v = info.get("version", "?")
    note = ""
    if updater._parse(v) == updater._parse(installed):
        note = "   (installed now)"
    elif updater._parse(v) < updater._parse(installed):
        note = "   (older)"
    bad = KNOWN_BAD.get(v.lstrip("vV"))
    if bad:
        note += f"   ({bad})"
    return f"{v:<10} {info.get('published', '')}{note}"


def pick_version(releases):
    """A plain tkinter list to pick a version (a fresh process: none of the
    main window's themed code, so it still works if that is what's broken).
    Returns the chosen release dict, or None."""
    import tkinter as tk
    chosen = {"v": None}
    root = tk.Tk()
    root.title("Repair NoDiCE")
    try:
        from .ui.icon import apply_main_icon     # Gordon's icon, as on every window
        apply_main_icon(root)
    except Exception:
        pass
    tk.Label(root, justify="left", anchor="w", padx=12, pady=8,
             text="Pick the NoDiCE version to install.\n"
                  "The newest one repairs a broken install; an older one takes you back to it.\n"
                  "Your settings, logs and files are kept.\n"
                  "Versions before v0.5.11 have no Repair: come back with their Check for Updates.").pack(fill="x")
    box = tk.Listbox(root, width=46, height=min(14, max(4, len(releases))), font=("Consolas", 10),
                     activestyle="dotbox", exportselection=False)
    for r in releases:
        box.insert("end", describe(r))
    box.pack(fill="both", expand=True, padx=12)
    box.selection_set(0)
    box.focus_set()

    def go(_e=None):
        sel = box.curselection()
        if sel:
            chosen["v"] = releases[sel[0]]
        root.destroy()

    row = tk.Frame(root)
    row.pack(fill="x", padx=12, pady=10)
    tk.Button(row, text="Cancel", width=10, command=root.destroy).pack(side="right", padx=(6, 0))
    tk.Button(row, text="Install selected", width=16, command=go).pack(side="right")
    box.bind("<Double-Button-1>", go)
    root.bind("<Return>", go)
    root.bind("<Escape>", lambda _e: root.destroy())
    root.attributes("-topmost", True)
    root.mainloop()
    return chosen["v"]


def run_repair(pick=None, tell=native_ask):
    """NoDiCE.exe --repair (Start Menu: "Repair NoDiCE"): reinstall the newest
    NoDiCE, or install an older one."""
    from . import updater
    releases, err = updater.list_releases()
    if not releases:
        msg = (err or {}).get("message", "No NoDiCE releases were found.")
        tell("Couldn't get the list of NoDiCE versions:\n\n" + msg
             + f"\n\nYou can download the installer yourself from:\n{DOWNLOAD_PAGE}",
             "Repair NoDiCE", MB_OK | MB_ICONERROR, 1)
        return False
    choice = None
    try:
        choice = (pick or pick_version)(releases)
    except Exception:
        # No window possible at all: fall back to "reinstall the newest?".
        latest = releases[0]
        if tell(f"Reinstall the newest NoDiCE ({latest['version']})?\n\n"
                "Your settings, logs and files are kept.",
                "Repair NoDiCE", MB_YESNO | MB_ICONINFO, IDNO) == IDYES:
            choice = latest
    if not choice:
        return False
    return install_version(choice, tell=tell)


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
