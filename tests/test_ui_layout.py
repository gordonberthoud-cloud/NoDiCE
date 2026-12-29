"""The real window, driven without a car: pages, dragged heights, presets,
discarding a log and what a flash is given. Skipped where there is no screen."""

import os
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

from nodice import checksums, presets
from nodice.logging_params import LogParameter, save_parameters
from tests.test_checksums import make_image


def start_tk(make, tries=3, wait=2.0):
    """make(), again if Tcl/Tk couldn't read its own files. GitHub's Windows
    machine now and then fails to read one that is there. Any other error, and one
    that stays, comes straight out."""
    for left in range(tries - 1, -1, -1):
        try:
            return make()
        except tk.TclError as exc:
            if not left or "Can't find a usable" not in str(exc):
                raise
            print(f"Tcl/Tk didn't start, trying again: {exc}", file=sys.stderr)
            time.sleep(wait)


try:
    import tkinter as tk
    import customtkinter  # noqa: F401
    import matplotlib  # noqa: F401
    from PIL import ImageTk  # noqa: F401
    start_tk(tk.Tk).destroy()
    SCREEN = True
except Exception as exc:  # noqa: BLE001 - no display, or a part isn't installed
    if sys.platform == "win32" and type(exc).__name__ == "TclError":
        raise                       # Windows always has a screen: don't skip these tests unseen
    SCREEN = False


@unittest.skipUnless(SCREEN, "needs a screen")
class StartTk(unittest.TestCase):
    UNREADABLE = "Can't find a usable init.tcl in the following directories: ..."

    def start(self, *results):
        make = mock.Mock(side_effect=results)
        with mock.patch("sys.stderr"):
            try:
                return start_tk(make, wait=0), make.call_count
            except tk.TclError as exc:
                return str(exc), make.call_count

    def test_only_an_unreadable_tcl_is_tried_again(self):
        bad = tk.TclError(self.UNREADABLE)
        self.assertEqual(self.start(bad, bad, "window"), ("window", 3))
        self.assertEqual(self.start(bad, bad, bad, "window"), (self.UNREADABLE, 3))
        self.assertEqual(self.start(tk.TclError("bad option"), "window"), ("bad option", 1))


@unittest.skipUnless(SCREEN, "needs a screen")
class RealWindow(unittest.TestCase):
    """NoDiCE's own window with nothing plugged in; fails on any error in it."""

    @classmethod
    def setUpClass(cls):
        from nodice.ui import app as app_mod
        cls.mod = app_mod
        cls.home = tempfile.mkdtemp()
        path = os.path.join(cls.home, "settings.json")
        cls.patches = [
            mock.patch("nodice.settings.settings_path", lambda: path),
            mock.patch.object(app_mod, "temp_log_dir", lambda: cls.home),
            mock.patch.object(app_mod.operations, "detect_adapters", lambda: []),
        ]
        for p in cls.patches:
            p.start()
        cls.errors = []
        cls.app = start_tk(app_mod.NoDiceApp)
        cls.app.report_callback_exception = lambda *e: cls.errors.append(e)
        cls.app.geometry("1260x840+0+0")
        cls.pump()

    @classmethod
    def tearDownClass(cls):
        cls.app.vbatt.stop()
        cls.app.destroy()
        for p in cls.patches:
            p.stop()
        shutil.rmtree(cls.home, ignore_errors=True)

    @classmethod
    def pump(cls, n=6):
        import time
        for _ in range(n):
            cls.app.update()
            time.sleep(0.03)

    def setUp(self):
        self.errors.clear()
        # A job that fails without the test expecting it. (The Windows build finds it in the real log.)
        p = mock.patch.object(self.mod, "_write_error_log", lambda exc: self.errors.append(repr(exc)))
        p.start(); self.addCleanup(p.stop)
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def tearDown(self):
        self.assertEqual(self.errors, [])


class Window(RealWindow):
    # -- pages ----------------------------------------------------------------
    def test_every_page_opens_on_every_platform(self):
        from nodice.platforms import registry
        for plat in registry.PLATFORMS:
            self.app.platform_var.set(plat)
            for page in self.app.frames:
                self.app._show(page)
                self.app.update_idletasks()
            self.assertEqual(bool(self.app._nav["pin"].winfo_manager()),
                             plat in ("P1_UDS", "P2_UDS", "P3", "SPA"), plat)
        self.app.platform_var.set("P1")
        self.assertNotIn("checksum", self.app._nav)

    def test_every_fault_code_read_can_be_seen(self):
        """Gordon, 2026-12-29: "3 codes found", but his small table only showed the first."""
        a, dtc = self.app, self.app.dtc
        a._show("dtc"); self.pump()
        pane = dtc._left_pane
        self.addCleanup(pane.reset)
        pane._dragged(5000, True); self.pump()
        kept = pane._height
        codes = ["ECM-740C", "ECM-2200", "ECM-710B"]
        dtc.show({"volvo": {"raw": bytes.fromhex("740C2200710B"), "codes": codes}}); self.pump()
        rows = dtc.tree.get_children()
        self.assertEqual([dtc.tree.set(r, "code") for r in rows], codes)
        self.assertTrue(all(dtc.tree.bbox(r) for r in rows))
        self.assertIn("P0141  O2 Sensor Heater", dtc.tree.set(rows[1], "title"))
        self.assertEqual(pane._height, kept)                      # his own height is still remembered
        dtc.tree.selection_set(rows[2]); self.pump()
        self.assertIn("ECM-710B = U0167", dtc._detail.get("1.0", "end"))
        self.assertIn("isn't confirmed for your car", dtc._detail.get("1.0", "end"))
        # More than fit: the scrollbar comes.
        dtc.show_module({"label": "Airbag", "codes": [f"SRS-{i:04X}" for i in range(60)]}); self.pump()
        self.assertGreater(len(dtc.tree.get_children()), 50)
        self.assertLess(dtc.tree.yview()[1], 1.0)

    # -- Wireless does whatever Wired does ----------------------------------------
    def wireless(self, server):
        """Pick this pretend WiCAN, the way the Connection page does."""
        from nodice import wican_link
        a = self.app
        a.wireless = [wican_link.WirelessAdapter("wifi", "14c19f44e349", server.host)]
        a.link_var.set(self.mod.WIRELESS); a._apply_link()

        def back():
            a.link_var.set(self.mod.WIRED); a.wireless = []; a._apply_link()
            wican_link.PASSWORDS.clear()
        self.addCleanup(back)

    def until(self, done, seconds=20):
        import time
        end = time.monotonic() + seconds
        while not done():
            self.assertLess(time.monotonic(), end, self.app.status_var.get())
            self.app.update(); time.sleep(0.01)
        self.pump(2)

    def press(self, button, *args):
        """Press it and wait for the end of the job, and of the job after a question."""
        a = self.app
        button(*args)
        for _ in range(4):
            # (Only there for a job that hangs. The adapter's test takes 20 s on a slow Windows machine.)
            self.until(lambda: not a.busy, seconds=90); self.pump(15)

    def test_every_wired_job_works_over_wireless(self):
        from nodice import operations
        from tests.test_wican_adapter import VIN, d2_car
        from tests.wican_adapter_host import AdapterServer
        a, car = self.app, d2_car()
        car.modules["hs"][0x1A] = {b"\xAE\x11": bytes.fromhex("0001")}
        server = AdapterServer(car); self.addCleanup(server.close)
        self.wireless(server)
        self.assertEqual(a.selected_device(), a.wireless[0])
        asked = []

        def yes(title, *_a, **_k):
            asked.append(title); return True
        got = {}
        with mock.patch("nodice.ui.dialogs.askyesno", yes), mock.patch("nodice.ui.dialogs.askokcancel", yes), \
                mock.patch("nodice.ui.dialogs.showinfo", yes), mock.patch("nodice.ui.dialogs.showwarning", yes), \
                mock.patch.object(operations, "_new_recorder", lambda *x, **k: None), \
                mock.patch.object(a.dtc, "show", lambda r: got.update(all=r)), \
                mock.patch.object(a.dtc, "show_module", lambda r: got.update(module=r)), \
                mock.patch.object(a.dtc, "show_software", lambda r: got.update(software=r)):
            a._show("connection")
            self.press(a._on_identify)                  # asks once to set the WiCAN up, then goes on
            self.assertEqual(asked, ["Set up this WiCAN?"])
            self.assertEqual(server.device.boots, 2)
            text = a.conn_log.get("1.0", "end")
            self.assertIn("VIN:        " + VIN.decode(), text)
            self.press(a._on_test)
            self.assertIn("Test OK", a.conn_log.get("1.0", "end"))
            self.press(a._on_detect)
            self.assertIn("Ready.", a.conn_log.get("1.0", "end"))
            self.press(a.dtc._read)
            self.assertIn("volvo", got["all"], got)
            label = next(k for k, m in a.dtc._module_map.items() if m[0] == 0x51)
            self.addCleanup(a.dtc._module_var.set, a.dtc._module_var.get())
            a.dtc._module_var.set(label)
            self.press(a.dtc._read); self.press(a.dtc._read_software)
            self.assertTrue(got["module"]["codes"])
            self.assertNotIn("error", got["software"])
            a._show("dash")
            self.press(a._on_set_clock)
            text = a.dash.log.get("1.0", "end")
            self.assertIn("MS bus is alive", text)
            self.assertIn("DIM answered", text)
            self.press(a._on_dim, "sweep")
            self.assertTrue(any(b == "ms" and d[1:4] == b"\x51\xB2\x02" for b, _i, d, _w in car.got))
        self.assertEqual(asked, ["Set up this WiCAN?"])

    def test_can_page_and_haldex_logging_over_wireless(self):
        from nodice.platforms import haldex_p1
        from tests.test_wican_adapter import d2_car
        from tests.wican_adapter_host import AdapterServer
        a, car = self.app, d2_car()
        pressure = haldex_p1.BY_NAME["Haldex clutch pressure"].can_id
        car.chatter["hs"].append((pressure, bytes([0, 0, 0, 0, 0, 0, 2, 0x1C])))
        server = AdapterServer(car); self.addCleanup(server.close)
        server.device.set_up()
        self.wireless(server)
        a._show("canbus")
        a.canbus._toggle(); self.until(lambda: a.canbus.connected)
        self.until(lambda: len(a.canbus.tree.get_children()) > 5)
        a.canbus._toggle(); self.until(lambda: not a.canbus.connected)
        old = a.params
        try:
            a.params = []; a._haldex_add(); a._show("logger")
            with mock.patch.object(a, "_wireless_logger_session") as own:
                a._toggle_connection(); self.until(lambda: a._connected)
                name = "Haldex clutch pressure"
                self.until(lambda: a._plot_history.get(name) or a._logger_session.polls > 3)
                a._toggle_connection(); self.until(lambda: not a._logger_thread.is_alive())
                self.assertFalse(own.called)
                self.assertFalse(any(b == "hs" for b, *_ in car.got), "it only listens")
                a.params = self.rows()                      # memory channels: the WiCAN's own script
                own.side_effect = RuntimeError("asked for")
                with self.assertRaisesRegex(RuntimeError, "asked for"):
                    a._connect_logger(a.selected_device(), by_itself=a.wican_does_it())
        finally:
            a._connected = False; a._logger_disconnected(); a.params = old

    def test_which_jobs_the_wican_does_by_itself(self):
        a = self.app
        self.assertFalse(a.wican_does_it())
        a.link_var.set(self.mod.WIRELESS)
        try:
            self.assertTrue(a.wican_does_it())
            a.baud_var.set("250000"); self.assertFalse(a.wican_does_it())
            self.assertEqual(a._wican_speed(), "250")
            a.baud_var.set(""); self.assertTrue(a.wican_does_it())
            a.platform_var.set("P2"); self.assertFalse(a.wican_does_it())
        finally:
            a.platform_var.set("P1"); a.baud_var.set("")
            a.link_var.set(self.mod.WIRED); a._apply_link()

    def test_eeprom_is_read_through_the_wican_too(self):
        a = self.app
        a.link_var.set(self.mod.WIRELESS)
        a.loader_var.set(a.LOADERS[1])
        try:
            self.assertTrue(a.wican_does_it())
            with mock.patch.object(a, "_through_wican", return_value=True) as through, \
                    mock.patch.object(self.mod.fast_ops, "fast_read_eeprom", return_value=1024) as read:
                with mock.patch.object(a, "selected_wireless", lambda: "the WiCAN"), \
                        mock.patch.object(a, "_battery_ok_to_start", lambda _job: True):
                    a._read_eeprom("the WiCAN", None, 0x7A, "out.bin")
                through.call_args[0][0]()
            self.assertEqual((read.call_args[0][0], through.call_args[0][2]), ("the WiCAN", "read"))
        finally:
            a.loader_var.set(a.LOADERS[0])
            a.link_var.set(self.mod.WIRED); a._apply_link()

    def test_boot_area_over_wireless_needs_an_adapter_that_goes_on_by_itself(self):
        a, mod = self.app, self.mod
        a.link_var.set(mod.WIRELESS); a._apply_link()
        try:
            with mock.patch("nodice.ui.dialogs.showinfo") as said:
                for by_itself in (True, False):           # the WiCAN, on its own or only as a way through
                    a.allow_boot_var.set(True)
                    with mock.patch.object(a, "wican_does_it", lambda: by_itself):
                        self.assertEqual(a._boot_area_ok(), by_itself)
                    self.assertEqual((a.allow_boot_var.get(), said.called), (by_itself, not by_itself))
        finally:
            a.allow_boot_var.set(False)
            a.link_var.set(mod.WIRED); a._apply_link()

    # -- greyed buttons (ui/limits.py) -------------------------------------------------
    def gates(self):
        """{need: the reason on its buttons} after checking that they all look the part."""
        from nodice.ui import theme
        self.pump(); out = {}
        for widget, need, tip in self.app._gates:
            need = need() if callable(need) else need
            self.assertEqual(widget.cget("state"), "disabled" if tip.text else "normal", need)
            self.assertEqual(widget.cget("fg_color") == theme.OFF_BUTTON, bool(tip.text), need)
            self.assertEqual(out.setdefault(need, tip.text), tip.text)
        return out

    def test_what_the_adapter_cannot_do_is_grey_and_says_why(self):
        from nodice import elm_test
        a, mod = self.app, self.mod
        self.assertEqual(set(self.gates().values()), {""}, "a wired adapter has no limits here")
        picked, asked = self.elm()
        self.addCleanup(a.settings.set, "elm_tests", {})
        self.assertEqual({k for k, why in self.gates().items() if why}, {"boot"}, "not tested: the buttons offer the test")
        good = {"version": elm_test.VERSION, "level": "flash", "protocol": "d2", "why": [], "feeds": 200, "body": True}
        for change, off, why in (({}, {"boot"}, "finishes the flash by itself"),
                                 (dict(feeds=20, sends=20), {"boot"}, "finishes the flash by itself"),
                                 (dict(body=False), {"boot", "body"}, "dash didn't answer"),
                                 (dict(level="read", why=["Flashing: 1 of 900 answers were lost"]), {"boot", "flash"},
                                  "1 of 900"),
                                 (dict(level="log", why=["Reading: too little memory"]), {"boot", "flash", "read"},
                                  "too little memory"),
                                 (dict(level="none", why=["7 of 100 answers were lost"]),
                                  {"boot", "flash", "read", "log", "body"}, "7 of 100")):
            with self.subTest(change):
                a._keep_elm_result(picked, dict(good, **change))
                got = self.gates()
                self.assertEqual({k for k, text in got.items() if text}, off)
                self.assertIn(why, " ".join(got.values()))
                self.assertEqual(asked, [])
        self.assertIn("log", got)
        # NoDiCE's loader sends a lost piece again, so it takes less.
        a._keep_elm_result(picked, dict(good, level="read", why=["Flashing: 1 of 900 answers were lost"]))
        self.assertIn("NoDiCE fast", self.gates()["flash"])
        self.assertIn("Flashing with NoDiCE fast only", a._wl_note.cget("text"))
        a.loader_var.set(a.LOADERS[1]); a._on_loader()
        self.assertEqual(self.gates()["flash"], "")
        a.loader_var.set(a.LOADERS[0]); a._on_loader()
        # Another kind of car: nothing is known, so nothing is grey but the boot area.
        a._keep_elm_result(picked, dict(good, level="log"))
        with mock.patch.object(a, "selected_platform", lambda: "P3"):
            a._gates_soon()
            self.assertEqual({k for k, text in self.gates().items() if text}, {"boot"})
        # A connected Logger keeps its Disconnect button.
        a._connected = True
        try:
            a._keep_elm_result(picked, dict(good, level="none", why=["x"])); self.pump()
            self.assertEqual(a._connect_btn.cget("state"), "normal")
        finally:
            a._connected = False
            a._gates_soon(); self.pump()
        self.assertEqual(a._connect_btn.cget("state"), "disabled")
        a.link_var.set(mod.WIRED); a._apply_link()
        self.assertEqual(set(self.gates().values()), {""})
        self.assertEqual(a._flash_btn.cget("fg_color"), mod.theme.RED)

    def test_a_file_with_a_boot_area_needs_more_than_a_link_that_can_drop(self):
        a, mod = self.app, self.mod
        path = os.path.join(self.dir, "whole.bin")
        with open(path, "wb") as fh:
            fh.write(bytes(0x10000))
        a.flash_fw.delete(0, "end"); a.flash_fw.insert(0, path)
        try:
            for link, platform, base, off in ((mod.WIRED, "P2", "0x0", False), (mod.WIRELESS, "P2", "0x0", True),
                                              (mod.WIRELESS, "P2", "0x10000", False), (mod.WIRELESS, "P3", "0x0", True),
                                              (mod.WIRELESS, "VAG", "0x80000000", True)):
                with self.subTest(link, platform=platform, base=base), \
                        mock.patch.object(a, "selected_platform", lambda: platform), \
                        mock.patch.object(a, "selected_ecu", lambda: 0x10):
                    a.link_var.set(link); a._refresh_start_choices()
                    a.flash_base.delete(0, "end"); a.flash_base.insert(0, base)
                    self.assertEqual("boot area is or may be" in a._why_not("flash"), off)
        finally:
            a.flash_base.delete(0, "end"); a.flash_base.insert(0, "0x0"); a.flash_fw.delete(0, "end")
            a._refresh_start_choices()
            a.link_var.set(mod.WIRED); a._apply_link()

    def test_tooltip_stays_on_the_screen(self):
        from nodice.ui.tooltip import Tooltip
        a = self.app
        tip = Tooltip(a._flash_btn, "")
        tip._show()
        self.assertIsNone(tip._tip, "no text, no tooltip")
        tip.text = "Flashing is off for this adapter. " * 12
        tip._show(); a.update()
        try:
            top = tip._tip
            self.assertLess(top.winfo_width(), a.winfo_screenwidth() / 2)
            self.assertGreaterEqual(min(top.winfo_x(), top.winfo_y()), 0)
        finally:
            tip._hide()

    # -- other Bluetooth adapters: what the test allows ------------------------------
    def elm(self, boot=None, **how):
        """Pick a pretend Bluetooth adapter. Returns it and the list of popups."""
        from nodice import operations, fast_ops
        from tests.elm_host import PretendElm, adapter
        from tests.test_elm import car
        a = self.app
        self.pretend = PretendElm(car(boot), **how)
        picked = adapter(self.pretend)
        a.wireless = [picked]
        a.link_var.set(self.mod.WIRELESS); a._apply_link()
        a.conn_log.delete("1.0", "end")

        def back():
            a.link_var.set(self.mod.WIRED); a.wireless = []; a._apply_link()
            a.loader_var.set(a.LOADERS[0]); a._on_loader()
        self.addCleanup(back)
        asked = []

        def yes(title, *_a, **k):
            asked.append((title, k.get("message", ""))); return True
        for name in ("askyesno", "askokcancel", "showinfo", "showwarning"):
            p = mock.patch("nodice.ui.dialogs." + name, yes); p.start(); self.addCleanup(p.stop)
        for mod in (operations, fast_ops):
            p = mock.patch.object(mod, "_new_recorder", lambda *x, **k: None); p.start(); self.addCleanup(p.stop)
        return picked, asked

    def test_bluetooth_adapter_is_tested_first_and_a_good_one_does_it_all(self):
        from nodice.platforms import p1
        from tests.fastloader_sim import SimEcu, build_sim
        from tests.test_fastloader import make_image as random_image
        a = self.app
        image = random_image()
        ecu = None
        if build_sim():
            ecu = SimEcu(image); self.addCleanup(ecu.close)
        picked, asked = self.elm(ecu)
        self.assertEqual(a.selected_device(), picked)
        self.assertFalse(a.wican_does_it())
        self.assertIn("Not tested yet", a._elm_line.cget("text"))
        self.assertTrue(a._elm_line.winfo_manager())
        self.press(a._on_identify)                       # only asks: works without the test
        self.assertEqual(asked, [])
        self.press(a.dtc._read)                          # needs it: asks, and does it at once
        self.assertEqual([t for t, _m in asked], ["Test this adapter first"])
        text = a.conn_log.get("1.0", "end")
        self.assertIn("YES  Flashing", text)
        self.assertIn("reading and flashing", a._elm_line.cget("text"))
        self.assertTrue(a.selected_device().count_answers)
        asked.clear()
        got = {}
        with mock.patch.object(a.dtc, "show", lambda r: got.update(all=r)):
            self.press(a.dtc._read)
        self.assertIn("volvo", got["all"])
        self.press(a._on_wakeup)
        self.assertTrue(any(d[:2] == b"\xFF\xC8" for _b, _i, d, _w in self.pretend.car.got))
        # Flashing: the test decides about Volvo's loader too.
        self.assertEqual(asked, [])
        a.flash_fw.delete(0, "end"); a.flash_fw.insert(0, __file__)
        result = a._elm_result(picked)
        self.assertEqual(a._why_not("flash"), "")
        a._keep_elm_result(picked, dict(result, feeds=20, sends=200))
        self.assertIn("Slow with Volvo's loader: about 4.4 hours", a._elm_line.cget("text"))
        plan = {"bytes": 0x1D0000, "regions": [], "checksum": {"ok": False}, "me9": True}
        for go_on in (False, True):                      # a strong warning, then it's the user's choice
            with mock.patch("nodice.ui.dialogs.askaction", return_value=go_on) as warned, \
                    mock.patch.object(self.mod.operations, "flash_plan", return_value=plan), \
                    mock.patch.object(a, "_fix_checksums", side_effect=lambda *_a: asked.append(("", "got this far"))):
                a.settings.set("flash_warning", False)
                a._on_flash()
                a.settings.set("flash_warning", True)
            text = warned.call_args.kwargs["message"]
            for part in ("sent 20 messages a second", "4.4 hours", "strongly recommend a faster adapter"):
                self.assertIn(part, text)
            self.assertEqual([m for _t, m in asked if "got this far" in m], ["got this far"] * go_on)
            asked.clear()
        a.loader_var.set(a.LOADERS[1]); a._on_loader()
        # The boot area: not over Bluetooth, where this PC has to send every byte.
        a.allow_boot_var.set(True)
        a._on_flash()
        self.assertIn("keeps the file", asked.pop()[1])
        self.assertFalse(a.allow_boot_var.get())
        a.allow_boot_var.set(True); a._on_allow_boot()
        self.assertIn("keeps the file", asked.pop()[1])
        self.assertFalse(a.allow_boot_var.get())
        # Another kind of car: tested there first, for reading and flashing.
        with mock.patch.object(a, "selected_platform", lambda: "P3"), mock.patch.object(a, "_elm_test") as test:
            self.assertTrue(a._adapter_allows("log"))
            self.assertFalse(test.called)
            self.assertFalse(a._adapter_allows("flash"))
            self.assertTrue(test.called)
        self.assertEqual(asked.pop()[0], "Test this adapter first")
        with mock.patch.object(a, "_fast_flash") as flash:
            a.settings.set("flash_warning", False)
            try:
                a._on_flash()
            finally:
                a.settings.set("flash_warning", True)
        self.assertTrue(flash.called)
        if ecu is None:
            return
        out = os.path.join(self.dir, "read.bin")
        with mock.patch.object(a, "_read_area", lambda: (0x20000, 0x22000)):
            a.read_out.delete(0, "end"); a.read_out.insert(0, out)
            self.pretend.volts = "10.9V"
            with mock.patch.object(a, "_ask_low_battery", return_value=True) as low:
                self.press(a._on_read)
        self.assertEqual(low.call_args[0], ("read", 10.9))
        self.assertIn("With this adapter the read should take", asked[0][1])
        with open(out, "rb") as fh:
            self.assertEqual(fh.read()[0x20000:0x22000], image[0x20000:0x22000], a.flasher_log.get("1.0", "end"))
        self.assertEqual(p1.PINS_DEFAULT, a.selected_pins())

    def test_usb_adapter_is_in_the_wired_list_and_tested_too(self):
        """The same adapter on a cable: nothing about it differs but where it's picked."""
        from nodice.ui import app as mod
        a = self.app
        picked, asked = self.elm(stn="STN2232 v5.10.3")
        a.link_var.set(self.mod.WIRED); a._apply_link()
        with mock.patch.object(mod.operations, "detect_adapters", lambda: []), \
                mock.patch.object(mod.elm_link, "usb_adapters", lambda: [picked]):
            a._refresh_devices()
        self.addCleanup(a._refresh_devices)
        self.assertEqual(a.selected_device(), picked)
        self.assertFalse(a.wireless_on or a.wican_does_it())
        self.assertIn("Not tested yet", a._elm_line.cget("text"))
        self.press(a._on_detect)
        self.assertIn("OBDLink MX+", a.conn_log.get("1.0", "end"))
        self.press(a._on_test)
        self.assertEqual(asked, [])
        self.assertIn("reading and flashing", a._elm_line.cget("text"))
        self.assertIn("reading and flashing", a._wl_note.cget("text"))
        self.press(a.dtc._read)
        self.assertEqual(asked, [])
        self.assertEqual(a._why_not("flash"), "")
        # The boot area: over a cable it's the user's choice, as with a J2534 adapter.
        a.allow_boot_var.set(True)
        self.assertTrue(a._boot_area_ok() and a.allow_boot_var.get())
        a.allow_boot_var.set(False)
        with mock.patch.object(a, "_through_wican", side_effect=AssertionError):
            self.press(a._on_wakeup)

    def test_weak_bluetooth_adapter_only_logs(self):
        from nodice import elm_test, fastloader
        a = self.app
        picked, asked = self.elm(loses=lambda n: n == 90)
        a._show("connection")
        self.press(a._on_test)
        self.assertEqual(asked, [])
        self.assertIn("NO   Reading the ECU", a.conn_log.get("1.0", "end"))
        self.assertIn("No reading", a._elm_line.cget("text"))
        for button in (a._on_read, a._on_compare, a._on_flash):
            button()
            self.assertFalse(a.busy)
            title, why = asked.pop()
            self.assertEqual("Not with this adapter", title)
            # At least the one lost on purpose: a slow machine that stalls for a second loses one more.
            self.assertRegex(why, r"\b[1-9]\d? of 100 answers")
        self.assertFalse(a._run(lambda: self.fail("must not run"), kind="flash")); asked.clear()
        old = a.params
        try:
            a.params = self.rows()
            a._toggle_connection(); self.assertTrue(a._connected)
            self.until(lambda: a._logger_session.polls > 2)
            a._toggle_connection(); self.until(lambda: not a._logger_thread.is_alive())
        finally:
            a._connected = False; a._logger_disconnected(); a.params = old
        self.assertEqual(asked, [])

        # The result is still there after a restart; a job that shows it's worse lowers it.
        self.assertEqual(elm_test.level(a.settings.get("elm_tests")[picked.address]), "log")
        a._keep_elm_result(picked, dict(a._elm_result(picked), level="flash", why=[]))

        def fails():
            raise fastloader.TooFast("This adapter can't keep up")
        # (Not in the real error log: the Windows build takes anything in there for a fault.)
        with mock.patch("nodice.ui.app._write_error_log", lambda exc: None):
            self.press(lambda: a._run(fails, kind="read"))
        self.assertEqual(elm_test.level(a._elm_result(picked)), "log")
        # Another platform: nothing measured for reading there.
        a._keep_elm_result(picked, dict(a._elm_result(picked), level="flash", why=[]))
        a.platform_var.set("P3")
        try:
            with mock.patch.object(a, "_elm_test") as test:      # (this car doesn't speak P3)
                self.assertTrue(a._adapter_allows("log"))
                self.assertFalse(a._adapter_allows("read"))
            self.assertTrue(test.called)
        finally:
            a.platform_var.set("P1")

    # -- dragged heights ----------------------------------------------------------
    def test_message_heights_drag_clamp_remember_and_reset(self):
        a = self.app
        for page in ("connection", "flasher", "dash", "dtc"):
            a._show(page); self.pump()
            for pane in self.panes(a.frames[page]):
                start = pane.bottom.winfo_height()
                pane._dragged(200, True); self.pump(3)
                self.assertAlmostEqual(pane.bottom.winfo_height(), 200, delta=2)
                self.assertIn(pane._key, a.settings.get("pane_heights"))
                pane._dragged(5000, False); self.pump(3)
                self.assertLess(pane.bottom.winfo_height(), pane.winfo_height() - 60)
                pane._dragged(1, False); self.pump(3)
                self.assertGreater(pane.bottom.winfo_height(), 50)
                pane.reset(); self.pump(3)
                self.assertNotIn(pane._key, a.settings.get("pane_heights"))
                self.assertAlmostEqual(pane.bottom.winfo_height(), start, delta=4)

    def panes(self, widget):
        from nodice.ui.widgets import SplitPane
        found = [widget] if isinstance(widget, SplitPane) else []
        for w in widget.winfo_children():
            found += self.panes(w)
        return found

    # -- presets --------------------------------------------------------------------
    def rows(self):
        return [LogParameter("rpm_w", 0x7FB1C4, 2, unit="rpm", match="manual"),
                LogParameter("tmot", 0x804451, 1, unit="°C", match="manual")]

    def load(self, path):
        with mock.patch.object(self.app, "_ask_open", return_value=path), \
                mock.patch.object(self.app, "_check_against_a2l", return_value=[]), \
                mock.patch.object(self.app, "_match_to_a2l"):
            self.app._load_params()

    def save_as(self, path):
        with mock.patch.object(self.app, "_ask_save", return_value=path) as ask:
            self.app._save_params()
        return ask

    def test_plot_count_is_saved_restored_and_counts_as_a_change(self):
        a = self.app
        a.params = self.rows(); a.ecu_path = ""; a._refill_tree()
        a._set_plot_count(3)
        a._plot_slots[1]._cycle_axis("rpm_w")
        path = os.path.join(self.dir, "x" + presets.PRESET_EXT)
        self.save_as(path)
        self.assertFalse(a._logger_dirty())
        a._set_plot_count(1)
        self.assertTrue(a._logger_dirty())
        self.load(path)
        self.assertEqual(a._plot_count, 3)
        self.assertEqual(a._plot_slots[1].axis_map["rpm_w"], "Y1")
        self.assertFalse(a._logger_dirty())

    def test_older_file_loads_and_is_never_written_over(self):
        a = self.app
        old = os.path.join(self.dir, "boost.ecu")
        save_parameters(old, self.rows(), {"window": "60s", "plots": [{"axes": {}}, {"axes": {"tmot": "Y2"}}]})
        with open(old, "rb") as fh:
            before = fh.read()
        self.load(old)
        self.assertEqual([p.name for p in a.params], ["rpm_w", "tmot"])
        self.assertEqual(a._plot_count, 2)
        new = os.path.join(self.dir, "boost" + presets.PRESET_EXT)
        ask = self.save_as(new)                     # Save asks for a new name
        self.assertEqual(ask.call_args.kwargs["initialfile"], "boost" + presets.PRESET_EXT)
        self.assertEqual(a.ecu_path, new)
        self.assertEqual(presets.load(new)[1]["count"], 2)
        a.ecu_path = old
        self.save_as(old)                           # the old name typed in: goes beside it
        with open(old, "rb") as fh:
            self.assertEqual(fh.read(), before)

    # -- Haldex -----------------------------------------------------------------------
    def labels(self, button):
        return " / ".join(e[0] for e in button.menu_entries if e)

    def test_haldex_is_offered_only_where_there_is_one(self):
        a = self.app
        try:
            for plat, there in (("P1", True), ("P3", False)):
                a.platform_var.set(plat)
                a._apply_feature_gating(); a.dtc.refresh_modules()
                self.assertEqual("Haldex" in self.labels(a._add_btn), there)
                self.assertEqual("Haldex" in self.labels(a.dtc._more_btn), there)
        finally:
            a.platform_var.set("P1"); a._apply_feature_gating(); a.dtc.refresh_modules()

    def test_haldex_channels_survive_a_preset_and_an_edit(self):
        from nodice.ui.param_dialog import ParamDialog
        a = self.app
        a.params = []; a._haldex_add()
        want = [(p.name, p.addr, p.kind, p.enabled) for p in a.params]
        self.assertEqual({k for _n, _a, k, _e in want}, {"can"})
        path = os.path.join(self.dir, "awd" + presets.PRESET_EXT)
        self.save_as(path)
        a.params = []; self.load(path)
        self.assertEqual([(p.name, p.addr, p.kind, p.enabled) for p in a.params], want)
        dlg = ParamDialog(a, a.params[0])
        dlg._ok()
        self.assertEqual(dlg.result.kind, "can")

    # -- columns ------------------------------------------------------------------------
    def test_columns_fit_headings_and_keep_your_width(self):
        import tkinter.font as tkfont
        from nodice.ui import theme, treeutil
        a = self.app
        a.params = self.rows(); a._refill_tree()
        font = tkfont.Font(font=theme.table_font(10, "bold"))
        for col in a.tree["columns"]:
            self.assertGreaterEqual(a.tree.column(col, "width"), font.measure(a.tree.heading(col, "text")))
        treeutil._choose(a.settings, "logger", {"comment": 333})
        a._refill_tree()
        self.assertEqual(a.tree.column("comment", "width"), 333)
        a.tree.nodice_forget_width("comment")
        a._refill_tree()
        self.assertNotEqual(a.tree.column("comment", "width"), 333)

    # -- discard ---------------------------------------------------------------------------
    def test_discard_asks_first_and_deletes_only_the_unsaved_sessions(self):
        a = self.app
        files = []
        for i in (1, 2):
            files.append(os.path.join(self.dir, f"tempLog_{i:03d}.csv"))
            open(files[-1], "w").close()
        saved = os.path.join(self.dir, "Datalog_001.csv")
        open(saved, "w").close()
        a._log_temp_files, a._log_session_n = list(files), 2
        box = self.mod.messagebox
        with mock.patch.object(box, "askyesno", return_value=False):
            a._discard_log()
        self.assertTrue(all(os.path.exists(f) for f in files))
        a._recording = True
        with mock.patch.object(box, "showwarning") as warn, mock.patch.object(box, "askyesno") as ask:
            a._discard_log()
        a._recording = False
        self.assertTrue(warn.called and not ask.called)
        with mock.patch.object(box, "askyesno", return_value=True):
            a._discard_log()
        self.assertEqual(os.listdir(self.dir), ["Datalog_001.csv"])
        self.assertEqual((a._log_temp_files, a._log_session_n), ([], 0))

    # -- flashing --------------------------------------------------------------------------
    def flash(self, data, fast=False, compare=False, confirm=True):
        """Press Flash with the car side replaced. Returns (bytes the flasher
        was given or None, warnings shown, the confirm question)."""
        a, mod = self.app, self.mod
        path = os.path.join(self.dir, "tune.bin")
        with open(path, "wb") as fh:
            fh.write(data)
        a.loader_var.set(a.LOADERS[1 if fast else 0]); a._on_loader()
        a.flash_fw.delete(0, "end"); a.flash_fw.insert(0, path)
        given = []

        def take(_device, _ecu, source, *_a, **_kw):
            with open(source, "rb") as fh:
                given.append((source, fh.read()))
            return {"bytes": 1, "steps": []}

        def run_now(work, **_kw):
            work()
            return True
        with mock.patch.object(mod.operations, "flash_firmware", take), \
                mock.patch.object(mod.fast_ops, "fast_flash", take), \
                mock.patch.object(a, "_run", run_now), \
                mock.patch.object(a, "_battery_ok_to_start", return_value=True), \
                mock.patch.object(a.settings, "get", side_effect=lambda k, g=a.settings.get:
                                  False if k == "flash_warning" else g(k)), \
                mock.patch.object(mod.messagebox, "showwarning") as warn, \
                mock.patch.object(mod.messagebox, "askyesno", return_value=confirm) as ask:
            a._on_compare() if compare else a._on_flash()
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(), data)                # your file never changes
        if given and given[0][0] != path:
            self.assertFalse(os.path.exists(given[0][0]))    # the corrected copy is cleaned up
        question = ask.call_args.kwargs["message"] if ask.called else ""
        return (given[0] if given else None), warn.called, question, path

    def test_good_file_is_flashed_from_the_file_itself(self):
        good = make_image()
        for fast in (False, True):
            given, warned, _q, path = self.flash(good, fast)
            self.assertEqual((given, warned), ((path, good), False))

    def test_wrong_checksums_are_corrected_in_a_copy(self):
        d = bytearray(make_image()); d[0x1D5766] ^= 0x40
        want = checksums.correct(bytes(d))
        for fast in (False, True):
            given, warned, question, path = self.flash(bytes(d), fast)
            self.assertNotEqual(given[0], path)
            self.assertEqual(given[1], want)
            self.assertFalse(warned)
            self.assertIn("will be corrected", question)
        given, _w, _q, _p = self.flash(bytes(d), fast=True, compare=True)
        self.assertEqual(given[1], want)                     # compared as a flash would write it

    def test_files_that_cant_be_corrected_never_reach_the_flasher(self):
        outside = bytearray(make_image()); outside[0x095000] ^= 1
        for data in (b"\xFF" * checksums.IMAGE_SIZE, bytes(outside)):
            for fast in (False, True):
                given, warned, question, _p = self.flash(data, fast)
                self.assertIsNone(given)
                self.assertTrue(warned)
                self.assertEqual(question, "")

    def test_saying_no_flashes_nothing(self):
        d = bytearray(make_image()); d[0x1D5766] ^= 0x40
        self.assertIsNone(self.flash(bytes(d), confirm=False)[0])

    def wireless_flash(self, data, mode):
        """Flash or compare over Wireless with the WiCAN replaced. Returns
        (the image sent to it or None, the confirm question)."""
        from nodice.ui import wireless
        a = self.app
        path = os.path.join(self.dir, "tune.bin")
        with open(path, "wb") as fh:
            fh.write(data)
        a.flash_fw.delete(0, "end"); a.flash_fw.insert(0, path)
        sent = []

        class Client:
            def status(self):
                return {}

            def busy(self, _st):
                return False

            def send_job(self, image, *_a):
                sent.append(bytes(image))
                return True

            def start(self, _mode):
                return 1

            def follow(self, *_a):
                pass

        with mock.patch.object(a, "_wireless_run", lambda work, *_a, **_k: work(Client())), \
                mock.patch.object(wireless.messagebox, "showwarning"), \
                mock.patch.object(wireless.messagebox, "askyesno", return_value=True) as ask:
            a._wireless_flash(mode)
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(), data)
        return (sent[0] if sent else None), (ask.call_args.kwargs["message"] if ask.called else "")

    def test_wireless_flash_corrects_checksums_too(self):
        d = bytearray(make_image()); d[0x1D5766] ^= 0x40
        for mode in (self.mod.FLASH, self.mod.COMPARE):
            image, question = self.wireless_flash(bytes(d), mode)
            self.assertEqual(image, checksums.correct(bytes(d)))
        self.assertEqual(question, "")                      # comparing writes nothing, so nothing to ask
        self.assertIn("will be corrected", self.wireless_flash(bytes(d), self.mod.FLASH)[1])
        self.assertIsNone(self.wireless_flash(b"\xFF" * checksums.IMAGE_SIZE, self.mod.FLASH)[0])

    def test_wireless_boot_area_is_for_one_flash_and_corrected_too(self):
        from nodice import wican
        d = bytearray(make_image()); d[0x1D5766] ^= 0x40
        fixed = checksums.correct(bytes(d))
        a, jobs = self.app, []
        a.loader_var.set(a.LOADERS[1]); a.link_var.set(self.mod.WIRELESS); a._apply_link()
        try:
            self.assertTrue(a._boot_box.winfo_manager() and a._compare_btn.winfo_manager())
            with mock.patch.object(a, "_wireless_job", lambda _mode, image, job=None, _f=(): jobs.append((image, job))):
                a.allow_boot_var.set(True)
                _sent, question = self.wireless_flash(bytes(d), self.mod.FLASH)
                self.assertIn("ALLOWED", question)
                self.assertFalse(a.allow_boot_var.get())
                _sent, question = self.wireless_flash(bytes(d), self.mod.FLASH)
                self.assertIn("never touched", question)
            self.assertEqual(jobs, [(fixed, wican.build_job(fixed, allow_boot=True)), (fixed, None)])
            a.loader_var.set(a.LOADERS[0]); a._on_loader()
            self.assertFalse(a._boot_box.winfo_manager() or a._compare_btn.winfo_manager())
        finally:
            a.loader_var.set(a.LOADERS[0]); a.link_var.set(self.mod.WIRED); a._apply_link()

    def test_wireless_stock_flash_sends_the_corrected_copy(self):
        from nodice import operations, wican
        a, mod = self.app, self.mod
        d = bytearray(make_image()); d[0x1D5766] ^= 0x40
        good = os.path.join(self.dir, "good.bin")
        with open(good, "wb") as fh:
            fh.write(checksums.correct(bytes(d)))
        path = os.path.join(self.dir, "tune.bin")
        plan = operations.flash_plan(0x7A, good, start=a._flash_start())
        want = wican.build_stock_job(plan["chunks"], plan["sbl"].chunks, plan["start"] or 0x20000)

        def press(data):
            with open(path, "wb") as fh:
                fh.write(data)
            sent = []
            client = mock.Mock()
            client.busy.return_value = False
            client.send_job.side_effect = lambda *args: sent.append(args[4]) or True
            a.flash_fw.delete(0, "end"); a.flash_fw.insert(0, path)
            with mock.patch.object(a, "_wireless_run", lambda work, *_a, **_k: work(client)), \
                    mock.patch.object(a.settings, "get", side_effect=lambda k, g=a.settings.get:
                                      False if k == "flash_warning" else g(k)), \
                    mock.patch.object(mod.messagebox, "showwarning"), \
                    mock.patch.object(mod.messagebox, "askyesno", return_value=True) as ask:
                a._on_flash()
            with open(path, "rb") as fh:
                self.assertEqual(fh.read(), data)
            return sent, (ask.call_args.kwargs["message"] if ask.called else "")
        a.loader_var.set(a.LOADERS[0]); a.link_var.set(mod.WIRELESS); a._apply_link()
        try:
            sent, question = press(bytes(d))
            self.assertEqual(sent, [want])
            self.assertIn("will be corrected", question)
            self.assertIn("WiCAN", question)
            self.assertEqual(press(b"\xFF" * checksums.IMAGE_SIZE), ([], ""))
            with mock.patch.object(a, "_flash_start", return_value=0x1E0000):
                self.assertEqual(list(a._flash_regions()), [(0x1E0000, 0x1F0000)])   # the note under the file
        finally:
            a.link_var.set(mod.WIRED); a._apply_link()


if __name__ == "__main__":
    unittest.main()
