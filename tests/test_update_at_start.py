"""The update check when NoDiCE starts, on the real window, with GitHub pretended."""

import time
import unittest
import urllib.error
from unittest import mock

from nodice import updater
from tests import test_ui_layout as layout

FOUND = {"status": "available", "version": "v99.0.0", "kind": "installer", "browser_url": "x",
         "message": "Update found (v99.0.0), installing…"}


@unittest.skipUnless(layout.SCREEN, "needs a screen")
class UpdateAtStart(layout.RealWindow):
    def setUp(self):
        super().setUp()
        self.asked = []
        self.answer = False
        for p in (mock.patch.object(self.mod.messagebox, "askaction", self.ask),
                  mock.patch.object(self.mod.messagebox, "showwarning", self.other),
                  mock.patch.object(self.mod.messagebox, "showinfo", self.other),
                  mock.patch.object(updater, "is_frozen", lambda: True),
                  mock.patch.object(self.app, "UPDATE_RETRY_MS", 50),
                  mock.patch.object(self.app, "destroy", lambda: self.asked.append("closed"))):
            p.start(); self.addCleanup(p.stop)
        self.addCleanup(self.app._update_btn.configure, state="normal", text="Check for Updates")
        self.addCleanup(setattr, self.app, "_installing", False)
        self.addCleanup(setattr, self.app, "busy", False)

    def ask(self, title, **kw):
        self.asked.append((title, kw["message"], kw["cancel"], kw["action"]))
        return self.answer

    def other(self, *a, **kw):
        self.asked.append(("unexpected", a, kw))

    def wait(self, seconds=0.6):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.app.update(); time.sleep(0.01)

    def start(self, **result):
        with mock.patch.object(updater, "check_for_updates", **result) as check:
            self.app.check_updates_at_start()
            self.wait()
        return check

    def test_offline_or_refused_says_nothing(self):
        before = self.app.status_var.get()
        self.start(return_value={"status": "error", "message": "offline"})
        self.start(side_effect=RuntimeError("anything"))
        with mock.patch.object(updater.urllib.request, "urlopen", side_effect=urllib.error.URLError("down")):
            self.app.check_updates_at_start(); self.wait()
        self.start(return_value={"status": "up_to_date", "message": "You're up to date."})
        self.assertEqual(self.asked, [])
        self.assertEqual(self.app.status_var.get(), before)
        self.assertEqual(self.app._update_btn.cget("text"), "Check for Updates")

    def test_later_changes_nothing(self):
        with mock.patch.object(updater, "apply_update") as apply:
            self.start(return_value=FOUND)
        self.assertEqual(len(self.asked), 1)
        self.assertIn("v99.0.0", self.asked[0][1])
        self.assertEqual(self.asked[0][2:], ("Later", "Update now"))
        apply.assert_not_called()

    def test_update_now_installs_and_closes(self):
        self.answer = True
        with mock.patch.object(updater, "_download", return_value=None), \
             mock.patch.object(updater, "_launch_installer") as launch:
            self.start(return_value=FOUND)
            self.wait()
        launch.assert_called_once()
        self.assertEqual(self.asked[1:], ["closed"])
        self.assertFalse(self.app._run(lambda: None))      # nothing starts while it closes

    def test_waits_for_a_job_and_for_another_popup(self):
        import tkinter as tk
        self.app.busy = True
        self.start(return_value=FOUND)
        self.assertEqual(self.asked, [])
        top = tk.Toplevel(self.app); top.update(); top.grab_set()
        self.app.busy = False
        self.wait(0.3)
        self.assertEqual(self.asked, [])
        top.destroy()
        self.wait(0.3)
        self.assertEqual(len(self.asked), 1)

    def test_a_job_started_during_the_download_goes_on(self):
        self.answer = True

        def download(_info, _dest):
            self.app.busy = True
        with mock.patch.object(updater, "_download", side_effect=download), \
             mock.patch.object(updater, "_launch_installer") as launch:
            self.start(return_value=FOUND)
            self.wait()
        launch.assert_not_called()
        self.assertEqual(len(self.asked), 1)
        self.assertFalse(self.app._installing)
        self.assertEqual(self.app._update_btn.cget("state"), "normal")

    def test_a_copy_run_from_source_is_left_alone(self):
        with mock.patch.object(updater, "is_frozen", lambda: False):
            self.start(return_value=FOUND).assert_not_called()
        self.assertEqual(self.asked, [])


if __name__ == "__main__":
    unittest.main()
