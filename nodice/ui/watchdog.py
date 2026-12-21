"""Notices when NoDiCE's window stops responding, and offers a way out.

A background thread (no Tk calls from it) watches two things:

* a heartbeat the window ticks every 250 ms. No tick for FREEZE_S seconds
  means the window is stuck (something blocking the UI).
* how often a window gets shown. The v0.5.9 freeze was a popup being hidden
  and re-shown endlessly: the heartbeat kept ticking, but more than
  STORM_MAPS shows in STORM_WINDOW_S seconds is never normal.

Either way it writes where every thread was to the Error Log, then shows a
plain Windows message box: reinstall the latest NoDiCE (repairs a broken
update even when Check for Updates can't open), close NoDiCE, or keep waiting.
"""

import collections
import os
import threading
import time

from .. import rescue

FREEZE_S = 15.0          # no heartbeat this long = frozen
BEAT_MS = 250
STORM_MAPS = 30          # this many window shows ...
STORM_WINDOW_S = 5.0     # ... within this many seconds = show/hide loop
SNOOZE_S = 60.0          # after "keep waiting", don't ask again for this long
POLL_S = 1.0


class Watchdog:
    def __init__(self, clock=time.monotonic):
        self._clock = clock
        now = clock()
        self.last_beat = now
        self._last_poll = now
        self._maps = collections.deque()
        self._quiet_until = 0.0
        self._lock = threading.Lock()

    # -- called on the Tk thread ---------------------------------------------------
    def beat(self):
        self.last_beat = self._clock()

    def window_shown(self):
        with self._lock:
            self._maps.append(self._clock())

    # -- called on the watchdog thread -----------------------------------------------
    def check(self):
        """A reason string if NoDiCE looks stuck now, else None."""
        now = self._clock()
        if now - self._last_poll > 5 * POLL_S:
            # The watchdog itself didn't run for a while (PC asleep): not a freeze.
            self.last_beat = now
        self._last_poll = now
        with self._lock:
            while self._maps and now - self._maps[0] > STORM_WINDOW_S:
                self._maps.popleft()
            storm = len(self._maps)
        if now < self._quiet_until:
            return None
        if now - self.last_beat > FREEZE_S:
            return f"the window hasn't responded for {now - self.last_beat:.0f} seconds"
        if storm > STORM_MAPS:
            return (f"a window was shown {storm} times in {STORM_WINDOW_S:.0f} seconds "
                    "(a popup stuck opening and closing)")
        return None

    def snooze(self):
        now = self._clock()
        self._quiet_until = now + SNOOZE_S
        self.last_beat = now
        with self._lock:
            self._maps.clear()


def rescue_prompt(reason, ask=rescue.native_ask, reinstall=rescue.reinstall, exit_=os._exit):
    """Log the freeze and ask what to do. Returns "waiting" if the user chose
    to keep waiting (otherwise NoDiCE is closed)."""
    rescue.hang_report(reason)
    answer = ask("NoDiCE has stopped responding:\n" + reason + ".\n\n"
                 "Yes  =  close NoDiCE and reinstall the latest version\n"
                 "          (repairs a broken update; settings and files are kept)\n"
                 "No  =  close NoDiCE now\n"
                 "Cancel  =  keep waiting\n\n"
                 "Details were saved to the Error Log.",
                 "NoDiCE is not responding")
    if answer == rescue.IDYES:
        reinstall()
        rescue.mark_clean_exit()        # the freeze is already logged
        exit_(0)
    elif answer == rescue.IDNO:
        rescue.mark_clean_exit()
        exit_(1)
    return "waiting"


# A popup that holds the "grab" (every other NoDiCE window ignores clicks
# until it closes) but can't be seen makes NoDiCE look frozen while the window
# is in fact fine, so the heartbeat never notices. Gordon hit this opening
# "Add from A2L" (v0.5.12). After HIDDEN_GRAB_S of that, show the popup again
# and bring it to the front; if it still can't be shown, let go of the grab.
HIDDEN_GRAB_S = 1.5


class GrabGuard:
    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._since = None
        self._tries = 0

    @staticmethod
    def _visible(w):
        try:
            return bool(w.winfo_viewable()) and w.state() not in ("withdrawn", "iconic")
        except Exception:
            return True

    def check(self, root):
        """Called on the Tk thread. Returns what it did, or None."""
        try:
            w = root.grab_current()
        except Exception:
            w = None
        if w is None or w is root:
            self._since, self._tries = None, 0
            return None
        try:
            top = w.winfo_toplevel()
        except Exception:
            return None
        if self._visible(top):
            self._since, self._tries = None, 0
            return None
        now = self._clock()
        if self._since is None:
            self._since = now
            return None
        if now - self._since < HIDDEN_GRAB_S:
            return None
        self._since = now
        self._tries += 1
        if self._tries <= 2:
            try:
                top.deiconify()
                top.lift()
                top.focus_force()
            except Exception:
                pass
            return f"showed '{self._title(top)}' again"
        try:
            w.grab_release()
        except Exception:
            pass
        self._tries = 0
        return f"let go of '{self._title(top)}' (it still couldn't be shown)"

    @staticmethod
    def _title(top):
        try:
            return top.title()
        except Exception:
            return "a popup"


# Gordon (v0.5.12, Add from A2L): the popup showed as a blank white window
# in the taskbar preview and NoDiCE ignored clicks, yet no "not responding"
# box came up. That fits Tk being kept busy by a flood of window events: timers
# (the heartbeat) still run, but redrawing (done only when Tk is idle) never
# happens. StarveGuard notices that from the Tk thread itself: Tk not idle for
# STARVE_S seconds. It writes which events were flooding to the Error Log and,
# if a popup is holding the app, closes that popup so NoDiCE is usable again.
STARVE_S = 6.0
TICK_GAP_S = 1.0      # ticks further apart = the window was blocked (busy working), not flooded
WATCHED_EVENTS = ("<Configure>", "<Map>", "<Unmap>", "<FocusIn>", "<FocusOut>",
                  "<Visibility>", "<Expose>", "<Enter>", "<Leave>")


class StarveGuard:
    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self.pending_since = None          # an idle probe is waiting since then
        self.events = collections.Counter()
        self._window_start = clock()

    def probe_sent(self):
        if self.pending_since is None:
            self.pending_since = self._clock()
            return True
        return False

    def idle_reached(self):
        self.pending_since = None

    def saw(self, kind, widget):
        self.events[(kind, widget)] += 1

    def starving(self):
        """Seconds Tk hasn't been idle, if over STARVE_S, else None."""
        if self.pending_since is None:
            return None
        waited = self._clock() - self.pending_since
        return waited if waited > STARVE_S else None

    def report(self):
        secs = max(0.001, self._clock() - self._window_start)
        top = self.events.most_common(8)
        lines = [f"  {n:6d} x {kind} on {w}  ({n / secs:.0f}/s)" for (kind, w), n in top]
        return "\n".join(lines) or "  (no window events counted)"

    def reset_counts(self):
        self.events.clear()
        self._window_start = self._clock()


def _rescue_from_starving(root, starve, waited):
    """Tk thread: log the flood and close a popup that's holding the app."""
    note = (f"NoDiCE stopped redrawing for {waited:.0f} s (Tk never got idle), "
            f"but it was still running. Busiest window events:\n{starve.report()}")
    try:
        w = root.grab_current()
    except Exception:
        w = None
    if w is not None and w is not root:
        try:
            top = w.winfo_toplevel()
            title = GrabGuard._title(top)
            try:
                w.grab_release()
            except Exception:
                pass
            top.destroy()
            note += f"\nClosed the popup '{title}' that was holding NoDiCE."
        except Exception as exc:  # noqa: BLE001
            note += f"\nCouldn't close the popup: {exc}"
    rescue.log_note(note)
    return note


def start(root):
    """Attach a watchdog to the main window and start its thread."""
    dog = Watchdog()
    guard = GrabGuard()
    starve = StarveGuard()

    def idle():
        starve.idle_reached()

    def counted(kind):
        def handler(event):
            try:
                w = event.widget
                starve.saw(kind, w.winfo_class() + " " + str(w)[:60])
            except Exception:
                pass
        return handler

    for kind in WATCHED_EVENTS:
        try:
            root.bind_all(kind, counted(kind), add="+")
        except Exception:
            pass

    last_tick = [time.monotonic()]

    def tick():
        if getattr(root, "_closing", False):
            return
        dog.beat()
        now = time.monotonic()
        if now - last_tick[0] > TICK_GAP_S:
            # NoDiCE was busy working (a long load) rather than flooded with
            # window events: start the idle check afresh.
            starve.idle_reached()
            starve.reset_counts()
        last_tick[0] = now
        try:
            what = guard.check(root)
            if what:
                rescue.log_note(f"A popup was holding NoDiCE but couldn't be seen: {what}.")
        except Exception:
            pass
        try:
            waited = starve.starving()
            if waited:
                note = _rescue_from_starving(root, starve, waited)
                status = getattr(root, "_status", None)
                if status and "Closed the popup" in note:
                    status("A popup stopped NoDiCE from redrawing, so it was closed. "
                           "Details are in Settings > Error Log; please send them to me.")
                starve.idle_reached()
                starve.reset_counts()
            elif starve.pending_since is None:
                starve.reset_counts()
            if starve.probe_sent():
                root.after_idle(idle)
        except Exception:
            pass
        try:
            root.after(BEAT_MS, tick)
        except Exception:
            pass

    def shown(event):
        w = event.widget
        try:
            if not isinstance(w, str) and w.winfo_toplevel() is w:
                dog.window_shown()
        except Exception:
            pass

    root.after(BEAT_MS, tick)
    try:
        root.bind_all("<Map>", shown, add="+")
    except Exception:
        pass

    def loop():
        while True:
            time.sleep(POLL_S)
            try:
                if getattr(root, "_closing", False):
                    continue            # closing: exit_if_stuck handles a slow teardown
                reason = dog.check()
                if reason:
                    try:
                        rescue.log_note("Busiest window events before the freeze:\n" + starve.report())
                    except Exception:
                        pass
                    rescue_prompt(reason)
                    dog.snooze()
            except Exception:
                pass

    threading.Thread(target=loop, name="nodice-watchdog", daemon=True).start()
    return dog
