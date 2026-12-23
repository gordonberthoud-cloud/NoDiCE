"""Every popup, on a real window: it shows, sits still, moves, resizes, closes,
reopens where it was left, and gives the main window back.

v0.5.9 froze as soon as a popup opened: asking CustomTkinter whether it could be
resized hid and re-showed it, which asked again, without end. A popup that isn't
touched must therefore not keep getting "you were moved" events. Runs on the
Windows build too, which is where that happened. Skipped where there is no screen.
"""

import inspect
import pkgutil
import sys
import time
import unittest
from unittest import mock

import nodice.ui
from tests import test_ui_layout as layout

SETTLE = 1.2            # CustomTkinter colours and re-shows a popup within ~0.3 s; ours lifts it at 0.8 s
QUIET = 0.5


def popup_classes():
    """Every popup window class in nodice.ui."""
    import importlib
    import customtkinter as ctk
    found = set()
    for info in pkgutil.iter_modules(nodice.ui.__path__):
        mod = importlib.import_module("nodice.ui." + info.name)
        for _n, cls in inspect.getmembers(mod, inspect.isclass):
            if issubclass(cls, ctk.CTkToplevel) and cls.__module__ == mod.__name__:
                found.add(cls.__name__)
    return found


@unittest.skipUnless(layout.SCREEN, "needs a screen")
class Popups(layout.RealWindow):
    def openers(self):
        from nodice.a2l import Measurement
        from nodice.ui import a2l_dialog, dialogs, edc17_dialog, flash_warning, key_dialog, liveplot
        from nodice.ui import param_dialog, vbatt_dialog
        a = self.app
        several = Measurement(name="wkr", description="Knock", data_type="SBYTE", conversion="")
        several.array_size = 5
        return {
            "message": lambda: dialogs.askyesnocancel("Title", "A question. " * 20, parent=a),
            "choice": lambda: dialogs.askchoice("Title", "Which one?", parent=a, choices=[("A", 1), ("B", 2)]),
            "FlashWarningDialog": lambda: flash_warning.FlashWarningDialog(a).show(),
            "ParamDialog": lambda: param_dialog.ParamDialog(a, title="Add Parameter").show(),
            "ProvenDialog": lambda: a2l_dialog.ProvenDialog(a, "nmot_w = 0x7FB3BC").show(),
            "ArrayDialog": lambda: a2l_dialog.ArrayDialog(a, several).show(),
            "ShareDialog": lambda: a2l_dialog.ShareDialog(a, "my.bin").show(),
            "A2LPicker": lambda: a2l_dialog.A2LPicker(a, a2l_dialog.A2LState("P1")).show(),
            "Edc17Picker": lambda: edc17_dialog.Edc17Picker(a).show(),
            "GitHubKeyDialog": lambda: key_dialog.GitHubKeyDialog(a, reason="why").show(),
            "VoltageDialog": a._show_vbatt,
            "voltage before a job": lambda: vbatt_dialog.VoltageDialog(
                a, mode=vbatt_dialog.PRESTART, volts=11.4).show_modal(),
            "ErrorLogDialog": a._on_error_log,
            "CanLogDialog": a._on_can_logs,
            "AdaptersDialog": a._on_adapters,
            "AxisRangeDialog": lambda: liveplot.AxisRangeDialog(
                a, "Plot 1: Y1 range", (0, 7000), True, lambda _r: None),
        }

    def wait(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.app.update()
            time.sleep(0.005)

    def drive(self, open_it, steps):
        """Open a popup and run `steps(popup)` (a generator of waits in seconds)
        while it is up, the way it works for real: a modal one keeps the call busy."""
        import tkinter as tk
        a, done = self.app, []
        before = set(map(str, a.winfo_children()))

        def popups():
            return [w for w in a.winfo_children() if isinstance(w, tk.Toplevel) and str(w) not in before]

        def begin():
            new = popups()
            if not new:
                done.append(RuntimeError("no popup opened"))
                return
            top, gen = new[-1], steps(new[-1])

            def advance():
                try:
                    a.after(int(next(gen) * 1000), advance)
                except StopIteration:
                    done.append(None)
                except BaseException as exc:  # noqa: BLE001 - raised again below
                    done.append(exc)
                    top.destroy()
            advance()
        a.after(60, begin)
        open_it()
        end = time.monotonic() + 30
        while not done:
            self.assertLess(time.monotonic(), end, "the popup never finished")
            a.update(); time.sleep(0.005)
        if done[0] is not None:
            raise done[0]
        self.wait(0.15)
        self.assertEqual(popups(), [], "still there after closing")
        self.assertIsNone(a.grab_current(), "the main window stayed blocked")

    @staticmethod
    def spot(top):
        return top.winfo_x(), top.winfo_y()

    def check(self, name, open_it):
        from nodice.ui import placement
        left = {}
        moves = [0]

        def sits_still(top):
            moves[0] = 0
            start = time.monotonic()
            for _ in range(10):
                yield QUIET / 10
            self.assertLessEqual(moves[0], 2, f"{name}: keeps being moved or re-shown")
            self.assertLess(time.monotonic() - start, QUIET * 4, f"{name}: NoDiCE is too busy to answer")

        def showing(top):
            self.assertTrue(top.winfo_viewable(), f"{name}: not showing")
            self.assertEqual(top.state(), "normal", name)

        def first(top):
            top.bind("<Configure>", lambda e: moves.__setitem__(0, moves[0] + (e.widget is top)), add="+")
            yield SETTLE
            showing(top)
            yield from sits_still(top)
            x, y = self.spot(top)
            for i in range(1, 11):                       # dragged by its title bar
                top.wm_geometry(f"+{x + 6 * i}+{y + 4 * i}")
                yield 0.015
            if placement._is_resizable(top):
                w, h = top.winfo_width(), top.winfo_height()
                for i in range(1, 11):                   # and by its corner
                    top.wm_geometry(f"{w - 8 * i}x{h - 6 * i}")
                    yield 0.015
            yield 0.3
            yield from sits_still(top)
            showing(top)
            left["spot"] = self.spot(top)
            self.assertNotEqual(left["spot"], (x, y), f"{name}: didn't move")
            left["size"] = top.winfo_width(), top.winfo_height()
            top.tk.call(*top.tk.splitlist(top.protocol("WM_DELETE_WINDOW")) or ("destroy", top._w))

        def again(top):
            yield SETTLE
            showing(top)
            got = self.spot(top) + (top.winfo_width(), top.winfo_height())
            for was, now in zip(left["spot"] + left["size"], got):
                self.assertAlmostEqual(was, now, delta=12, msg=f"{name}: {left} then {got}")
            top.tk.call(*top.tk.splitlist(top.protocol("WM_DELETE_WINDOW")) or ("destroy", top._w))

        self.drive(open_it, first)
        self.drive(open_it, again)

    def test_every_popup(self):
        openers = self.openers()
        self.assertEqual(popup_classes() - set(openers), set(), "a popup this test doesn't open")
        for name, open_it in openers.items():
            with self.subTest(name):
                self.check(name, open_it)

    def test_the_wanted_box_gets_the_cursor_and_keeps_it(self):
        import tkinter as tk
        from nodice.ui import placement
        top = tk.Toplevel(self.app)
        self.addCleanup(top.destroy)
        first, other = tk.Entry(top), tk.Entry(top)
        first.pack(); other.pack()
        top.first_focus = first
        placement._keep_in_front(top, self.app)
        self.wait(0.5)
        self.assertIs(top.focus_get(), first)
        other.focus_set()                      # you clicked elsewhere meanwhile
        self.wait(0.6)
        self.assertIs(top.focus_get(), other)

    def test_popup_opened_from_a_popup(self):
        """A message over the parameter popup, as "Already logged" and friends do."""
        from nodice.ui import dialogs, param_dialog
        a = self.app
        seen = []

        def outer(top):
            yield SETTLE

            def close_inner():
                inner = [w for w in top.winfo_children() if w.winfo_class() == "Toplevel"]
                seen.append(bool(inner and inner[-1].winfo_viewable()))
                inner[-1].event_generate("<Escape>")
            top.after(1000, close_inner)
            dialogs.showwarning("Title", "Something is off", parent=top)
            yield 0.2
            self.assertTrue(top.winfo_viewable())
            top.destroy()
        self.drive(lambda: param_dialog.ParamDialog(a, title="Add Parameter").show(), outer)
        self.assertEqual(seen, [True])

    def test_resizing_the_window_on_every_page(self):
        a, count = self.app, [0]
        a.bind_all("<Configure>", lambda _e: count.__setitem__(0, count[0] + 1), add="+")
        self.addCleanup(lambda: (a.geometry("1260x840+0+0"), self.pump()))
        for page in a.frames:
            with self.subTest(page):
                a._show(page)
                for i in list(range(0, 11)) + list(range(10, -1, -2)):
                    a.geometry(f"{1260 - 25 * i}x{840 - 17 * i}")
                    self.wait(0.01)
                self.wait(0.6)
                count[0] = 0
                start = time.monotonic()
                self.wait(0.5)
                self.assertLessEqual(count[0], 5, "still rearranging itself")
                self.assertLess(time.monotonic() - start, 1.5)
                self.assertTrue(a.frames[page].winfo_viewable())

    def test_menus_open_and_close(self):
        """The dropdown parts of the split buttons and the menu buttons."""
        import tkinter as tk
        from nodice.ui import widgets
        a = self.app
        found = []

        def walk(w):
            entries = getattr(w, "menu_entries", None)
            if entries is not None:
                found.append(w)
            for child in w.winfo_children():
                walk(child)
        a.platform_var.set("P1"); a._show("logger"); self.pump()
        walk(a)
        self.assertGreaterEqual(len(found), 5)

        opened = []
        real = tk.Menu.tk_popup

        def tk_popup(menu, x, y, entry=""):
            opened.append(menu)
            if sys.platform == "win32":        # there it waits until the menu closes
                import ctypes
                menu.after(300, ctypes.windll.user32.EndMenu)
                real(menu, x, y, entry)
            else:
                real(menu, x, y, entry)
                self.wait(0.1)
                self.assertTrue(menu.winfo_viewable())
                menu.unpost()
        with mock.patch.object(tk.Menu, "tk_popup", tk_popup):
            for w in found:
                self.assertTrue(w.menu_entries)
                self.assertTrue(all(e is None or callable(e[1]) for e in w.menu_entries))
                page = next(p for p, f in a.frames.items() if str(w).startswith(str(f) + "."))
                a._show(page); self.pump(2)
                w.open_menu() if isinstance(w, widgets.SplitButton) else w.invoke()
                self.wait(0.1)
        self.assertEqual(len(opened), len(found))
        self.assertIsNone(a.grab_current())


if __name__ == "__main__":
    unittest.main()
