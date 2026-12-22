"""The real window, driven without a car: pages, dragged heights, presets,
discarding a log and what a flash is given. Skipped where there is no screen."""

import os
import shutil
import tempfile
import unittest
from unittest import mock

from nodice import checksums, presets
from nodice.logging_params import LogParameter, save_parameters
from tests.test_checksums import make_image

try:
    import tkinter as tk
    import customtkinter  # noqa: F401
    import matplotlib  # noqa: F401
    from PIL import ImageTk  # noqa: F401
    tk.Tk().destroy()
    SCREEN = True
except Exception:  # noqa: BLE001 - no display, or a part isn't installed
    SCREEN = False


@unittest.skipUnless(SCREEN, "needs a screen")
class Window(unittest.TestCase):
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
        cls.app = app_mod.NoDiceApp()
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
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def tearDown(self):
        self.assertEqual(self.errors, [])

    # -- pages ----------------------------------------------------------------
    def test_every_page_opens_on_every_platform(self):
        from nodice.platforms import registry
        for plat in registry.PLATFORMS:
            self.app.platform_var.set(plat)
            for page in self.app.frames:
                self.app._show(page)
                self.app.update_idletasks()
        self.app.platform_var.set("P1")
        self.assertNotIn("checksum", self.app._nav)
        self.assertEqual(self.app._nav["pin"].winfo_manager(), "")

    def test_needs_wire_buttons_grey_out_over_wireless(self):
        a = self.app
        a.link_var.set(self.mod.WIRELESS); a._apply_link()
        self.assertTrue(all(b.cget("state") == "disabled" for b in a._wired_btns))
        texts = {b.cget("text") for b in a._wired_btns}
        self.assertTrue({"Identify car", "Test connection", "Set clock to PC time", "Find body bus"} <= texts)
        self.assertFalse(texts & {"Stop", "Wake buses", "Read ECU"})     # these work over Wireless too
        self.assertFalse(any("Change" in t for t in texts))
        a.link_var.set(self.mod.WIRED); a._apply_link()
        self.assertTrue(all(b.cget("state") == "normal" for b in a._wired_btns))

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

    def test_haldex_channels_are_refused_over_wireless(self):
        # The WiCAN's logger would read the frame ids as memory addresses.
        a = self.app
        a.params = []; a._haldex_add()
        a.link_var.set(self.mod.WIRELESS)
        try:
            with mock.patch.object(a, "_wireless_logger_check") as go, \
                    mock.patch.object(self.mod.messagebox, "showinfo") as told:
                a._toggle_connection()
                self.assertTrue(told.called and not go.called)
                a.params = self.rows(); a._toggle_connection()
                self.assertTrue(go.called)
        finally:
            a.link_var.set(self.mod.WIRED); a._apply_link()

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

            def start(self, _mode, _in_car):
                return 1

            def follow(self, *_a):
                pass

        with mock.patch.object(a, "_wireless_run", lambda work, *_a, **_k: work(Client(), False)), \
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
            with mock.patch.object(a, "_wireless_run", lambda work, *_a, **_k: work(client, False)), \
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


@unittest.skipUnless(SCREEN, "needs a screen")
class PopupFocus(unittest.TestCase):
    def test_the_wanted_box_gets_the_cursor_and_keeps_it(self):
        import time
        from nodice.ui import placement
        root = tk.Tk(); top = tk.Toplevel(root)
        first, other = tk.Entry(top), tk.Entry(top)
        first.pack(); other.pack()
        top.first_focus = first
        self.addCleanup(root.destroy)

        def pump(s):
            end = time.time() + s
            while time.time() < end:
                root.update(); time.sleep(0.02)
        placement._keep_in_front(top, root)
        pump(0.5)
        self.assertIs(top.focus_get(), first)
        other.focus_set()                      # you clicked elsewhere meanwhile
        pump(0.6)
        self.assertIs(top.focus_get(), other)


if __name__ == "__main__":
    unittest.main()
