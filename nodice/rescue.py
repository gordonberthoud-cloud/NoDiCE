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


# ---------------------------------------------------------------------------
# Surviving crashes (Gordon, 2026-12-14: v0.5.13 crashed once while his PC's
# memory was unstable). Python errors are caught and logged instead of closing
# NoDiCE; a hard crash that kills the process (bad memory can do that) still
# leaves a trace in the crash file, and the next start says so and rescues any
# datalog that was being recorded.
# ---------------------------------------------------------------------------

import faulthandler as _faulthandler

_crash_fh = None


def crash_file_path():
    return os.path.join(os.path.dirname(error_log_path()), "NoDiCE-crash.log")


def running_flag_path():
    return os.path.join(os.path.dirname(error_log_path()), "running.flag")


def log_exception(exc, where=""):
    """Write an error and its traceback to the Error Log (never raises)."""
    try:
        text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    except Exception:
        text = f"{type(exc).__name__}: {exc}\n"
    return _append_log((f"Error in {where} (NoDiCE kept running):\n" if where else "") + text)


def install_crash_logging():
    """Log errors in background threads and stray errors, and have Python
    write a native crash (access violation, bad memory) to the crash file."""
    global _crash_fh
    try:
        os.makedirs(os.path.dirname(crash_file_path()), exist_ok=True)
        _crash_fh = open(crash_file_path(), "a", encoding="utf-8", errors="replace")
        _crash_fh.write(f"\n--- NoDiCE v{__version__} started {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n")
        _crash_fh.flush()
        _faulthandler.enable(file=_crash_fh, all_threads=True)
    except Exception:
        pass

    def thread_hook(args):
        if args.exc_type is SystemExit:
            return
        name = getattr(args.thread, "name", "?")
        log_exception(args.exc_value or args.exc_type(), f"background job '{name}'")

    def main_hook(exc_type, exc, tb):
        if issubclass(exc_type, KeyboardInterrupt):
            return
        log_exception(exc, "NoDiCE")

    try:
        threading.excepthook = thread_hook
        sys.excepthook = main_hook
    except Exception:
        pass


def mark_running():
    """Note that NoDiCE is running. Returns what the previous run left behind:
    None after a clean close, else {"when", "version", "crash"}."""
    prev = None
    try:
        if os.path.exists(running_flag_path()):
            with open(running_flag_path(), encoding="utf-8", errors="replace") as fh:
                info = fh.read().strip().split("|")
            pid = int(info[2]) if len(info) > 2 and info[2].isdigit() else None
            if pid and pid != os.getpid() and _pid_alive(pid):
                return None             # another NoDiCE is open right now: not a crash
            prev = {"when": info[0] if info else "?", "version": info[1] if len(info) > 1 else "?",
                    "crash": _last_crash_dump()}
        os.makedirs(os.path.dirname(running_flag_path()), exist_ok=True)
        with open(running_flag_path(), "w", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}|{__version__}|{os.getpid()}")
    except Exception:
        pass
    if prev is not None:
        _append_log(f"NoDiCE closed unexpectedly last time (started {prev['when']}, v{prev['version']})."
                    + (f"\nWhat Python recorded as it went down:\n{prev['crash']}" if prev["crash"]
                       else "\nNothing was recorded: the PC or Windows probably ended it "
                            "(power loss, a freeze, Task Manager or unstable memory)."))
    return prev


def _pid_alive(pid):
    if sys.platform == "win32":
        try:
            import ctypes
            k32 = ctypes.windll.kernel32
            h = k32.OpenProcess(0x1000, False, int(pid))     # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return False
            code = ctypes.c_ulong()
            ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
            k32.CloseHandle(h)
            return bool(ok) and code.value == 259            # STILL_ACTIVE
        except Exception:
            return False
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


def mark_clean_exit():
    try:
        os.remove(running_flag_path())
    except OSError:
        pass


def _last_crash_dump(limit=6000):
    """The crash file's text after its last start line, if any (a hard crash's stacks)."""
    try:
        with open(crash_file_path(), encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return ""
    tail = text.rsplit("\n--- NoDiCE v", 1)[-1]
    body = tail.split("\n", 1)[1] if "\n" in tail else ""
    return body.strip()[-limit:]


def trim_crash_file(max_bytes=200_000):
    """Keep the crash file small (called at start, before it is opened)."""
    try:
        if os.path.getsize(crash_file_path()) > max_bytes:
            with open(crash_file_path(), "rb") as fh:
                fh.seek(-max_bytes // 2, os.SEEK_END)
                data = fh.read()
            with open(crash_file_path(), "wb") as fh:
                fh.write(data)
    except OSError:
        pass


def recover_temp_logs(temp_dir, dest_dir):
    """Datalogs left recording when NoDiCE died: move them to `dest_dir` as
    Recovered_<date>_NNN.csv so the next run can't overwrite them. Returns the
    new paths."""
    out = []
    try:
        names = sorted(n for n in os.listdir(temp_dir)
                       if n.startswith("tempLog_") and n.lower().endswith(".csv"))
    except OSError:
        return out
    stamp = time.strftime("%Y%m%d_%H%M")
    for i, name in enumerate(names, 1):
        src = os.path.join(temp_dir, name)
        try:
            if os.path.getsize(src) == 0:
                os.remove(src)
                continue
            os.makedirs(dest_dir, exist_ok=True)
            dst = os.path.join(dest_dir, f"Recovered_{stamp}_{i:03d}.csv")
            n = 1
            while os.path.exists(dst):
                n += 1
                dst = os.path.join(dest_dir, f"Recovered_{stamp}_{i:03d}_{n}.csv")
            import shutil
            shutil.move(src, dst)
            out.append(dst)
        except OSError:
            continue
    return out


def run_mainloop(app, max_restarts=20):
    """Run the window; if an error ever escapes Tk's own loop, log it and
    carry on rather than close (up to max_restarts in a row within a minute)."""
    recent = []
    while True:
        try:
            app.mainloop()
            return                       # closed normally
        except (KeyboardInterrupt, SystemExit):
            raise
        except BaseException as exc:  # noqa: BLE001 - keep NoDiCE alive
            log_exception(exc, "the main window loop")
            now = time.time()
            recent = [t for t in recent if now - t < 60] + [now]
            try:
                alive = bool(app.winfo_exists())
            except Exception:
                alive = False
            if not alive or len(recent) > max_restarts:
                return


def exit_if_stuck(seconds, exit_=os._exit):
    """Closing: if the process is still here after `seconds`, end it. Started
    just before the window is destroyed; a normal close ends the process
    first, so this never fires then."""
    def fire():
        try:
            _append_log(f"Closing took over {seconds:.0f} s (the window got stuck tearing down); "
                        "NoDiCE ended itself. Settings were saved first.")
        except Exception:
            pass
        exit_(0)
    t = threading.Timer(seconds, fire)
    t.daemon = True
    t.start()
    return t
