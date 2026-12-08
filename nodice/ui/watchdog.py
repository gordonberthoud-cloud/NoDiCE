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

FREEZE_S = 20.0          # no heartbeat this long = frozen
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
        exit_(0)
    elif answer == rescue.IDNO:
        exit_(1)
    return "waiting"


def start(root):
    """Attach a watchdog to the main window and start its thread."""
    dog = Watchdog()

    def tick():
        dog.beat()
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
                reason = dog.check()
                if reason:
                    rescue_prompt(reason)
                    dog.snooze()
            except Exception:
                pass

    threading.Thread(target=loop, name="nodice-watchdog", daemon=True).start()
    return dog
