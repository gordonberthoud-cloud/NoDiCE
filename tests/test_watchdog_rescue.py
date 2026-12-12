import io
import json
import unittest
from unittest import mock

from nodice import rescue, updater
from nodice.ui import watchdog


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class WatchdogCheck(unittest.TestCase):
    def setUp(self):
        self.c = Clock()
        self.d = watchdog.Watchdog(clock=self.c)

    def step(self, seconds, beat=True):
        """Advance like the real loop: poll every second, beat if alive."""
        for _ in range(int(seconds)):
            self.c.t += 1
            if beat:
                self.d.beat()
            r = self.d.check()
            if r:
                return r
        return None

    def test_healthy_window_is_quiet(self):
        self.assertIsNone(self.step(120))

    def test_no_heartbeat_is_a_freeze(self):
        r = self.step(watchdog.FREEZE_S + 2, beat=False)
        self.assertIn("hasn't responded", r)

    def test_short_stall_is_fine(self):
        self.assertIsNone(self.step(watchdog.FREEZE_S - 3, beat=False))

    def test_popup_show_hide_loop_is_caught_even_with_heartbeat(self):
        for _ in range(watchdog.STORM_MAPS + 5):
            self.d.window_shown()
        self.c.t += 1
        self.d.beat()
        self.assertIn("stuck opening and closing", self.d.check())

    def test_a_few_popups_are_normal(self):
        for _ in range(5):
            self.d.window_shown()
        self.assertIsNone(self.step(3))

    def test_pc_sleep_is_not_a_freeze(self):
        self.c.t += 3600                 # watchdog itself didn't run (PC asleep)
        self.assertIsNone(self.d.check())

    def test_keep_waiting_snoozes(self):
        self.step(watchdog.FREEZE_S + 2, beat=False)
        self.d.snooze()
        self.assertIsNone(self.step(watchdog.SNOOZE_S - 2, beat=False))
        self.assertIsNotNone(self.step(watchdog.FREEZE_S + 5, beat=False))


class RescuePrompt(unittest.TestCase):
    def run_with(self, answer):
        calls = {"reinstall": 0, "exit": None}
        with mock.patch.object(rescue, "hang_report") as hr:
            out = watchdog.rescue_prompt(
                "test", ask=lambda *a, **k: answer,
                reinstall=lambda: calls.__setitem__("reinstall", calls["reinstall"] + 1),
                exit_=lambda code: calls.__setitem__("exit", code))
            hr.assert_called_once()
        return out, calls

    def test_yes_reinstalls_and_closes(self):
        _, calls = self.run_with(rescue.IDYES)
        self.assertEqual((calls["reinstall"], calls["exit"]), (1, 0))

    def test_no_closes(self):
        _, calls = self.run_with(rescue.IDNO)
        self.assertEqual((calls["reinstall"], calls["exit"]), (0, 1))

    def test_cancel_keeps_waiting(self):
        out, calls = self.run_with(rescue.IDCANCEL)
        self.assertEqual(out, "waiting")
        self.assertIsNone(calls["exit"])


class HangReport(unittest.TestCase):
    def test_writes_every_thread_stack(self):
        text = rescue.stacks_text()
        self.assertIn("MainThread", text)
        self.assertIn("test_writes_every_thread_stack", text)


class LatestInstaller(unittest.TestCase):
    def test_same_version_can_be_reinstalled(self):
        release = {"tag_name": "v9.9.9", "assets": [
            {"name": "NoDiCE-Setup.exe", "url": "api", "browser_download_url": "web"}]}

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        with mock.patch.object(updater, "_release_check", return_value={"status": "up_to_date"}), \
                mock.patch.object(updater, "_api_request", return_value=Resp(json.dumps(release).encode())):
            info = updater.latest_installer()
        self.assertEqual(info["status"], "available")
        self.assertEqual(info["kind"], "installer")
        self.assertEqual(info["browser_url"], "web")

    def test_error_passed_through(self):
        with mock.patch.object(updater, "_release_check",
                               return_value={"status": "error", "message": "offline"}):
            self.assertEqual(updater.latest_installer()["status"], "error")

    def test_source_copy_doesnt_try(self):
        told = []
        with mock.patch.object(updater, "is_frozen", return_value=False):
            self.assertFalse(rescue.reinstall(tell=lambda *a, **k: told.append(a)))
        self.assertIn("installer", told[0][0])


if __name__ == "__main__":
    unittest.main()


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _rel(tag, date="2026-12-01", asset=True, draft=False):
    return {"tag_name": tag, "published_at": date + "T00:00:00Z", "draft": draft,
            "assets": [{"name": "NoDiCE-Setup.exe", "url": "api/" + tag,
                        "browser_download_url": "web/" + tag}] if asset else []}


class Downgrade(unittest.TestCase):
    def releases(self):
        data = [_rel("v0.5.9"), _rel("v0.5.10"), _rel("v0.4.0"),
                _rel("v0.1.0", asset=False), _rel("v9.0.0", draft=True)]
        with mock.patch.object(updater, "_api_request", return_value=Resp(json.dumps(data).encode())):
            return updater.list_releases()

    def test_list_newest_first_only_with_installer(self):
        rels, err = self.releases()
        self.assertIsNone(err)
        self.assertEqual([r["version"] for r in rels], ["v0.5.10", "v0.5.9", "v0.4.0"])
        self.assertEqual(rels[0]["browser_url"], "web/v0.5.10")

    def test_marks_installed_and_older(self):
        rels, _ = self.releases()
        self.assertIn("installed now", rescue.describe(rels[1], installed="0.5.9"))
        self.assertIn("older", rescue.describe(rels[2], installed="0.5.9"))
        self.assertNotIn("older", rescue.describe(rels[0], installed="0.5.9"))

    def test_known_bad_version_flagged(self):
        rels, _ = self.releases()
        self.assertIn("avoid", rescue.describe(rels[1], installed="0.5.11"))

    def test_picking_an_older_version_installs_that_one(self):
        rels, _ = self.releases()
        applied = []
        with mock.patch.object(updater, "list_releases", return_value=(rels, None)), \
                mock.patch.object(updater, "is_frozen", return_value=True), \
                mock.patch.object(updater, "apply_update",
                                  side_effect=lambda i: applied.append(i) or {"status": "installer_started"}):
            ok = rescue.run_repair(pick=lambda rs: rs[2], tell=lambda *a, **k: None)
        self.assertTrue(ok)
        self.assertEqual(applied[0]["version"], "v0.4.0")
        self.assertEqual(applied[0]["kind"], "installer")

    def test_cancel_installs_nothing(self):
        rels, _ = self.releases()
        with mock.patch.object(updater, "list_releases", return_value=(rels, None)), \
                mock.patch.object(updater, "apply_update") as ap:
            self.assertFalse(rescue.run_repair(pick=lambda rs: None, tell=lambda *a, **k: None))
        ap.assert_not_called()

    def test_no_window_falls_back_to_newest(self):
        rels, _ = self.releases()
        applied = []

        def broken(_rs):
            raise RuntimeError("no display")
        with mock.patch.object(updater, "list_releases", return_value=(rels, None)), \
                mock.patch.object(updater, "is_frozen", return_value=True), \
                mock.patch.object(updater, "apply_update",
                                  side_effect=lambda i: applied.append(i) or {"status": "installer_started"}):
            rescue.run_repair(pick=broken, tell=lambda *a, **k: rescue.IDYES)
        self.assertEqual(applied[0]["version"], "v0.5.10")

    def test_offline_says_where_to_download(self):
        told = []
        with mock.patch.object(updater, "list_releases",
                               return_value=([], {"status": "error", "message": "offline"})):
            self.assertFalse(rescue.run_repair(tell=lambda *a, **k: told.append(a[0])))
        self.assertIn("offline", told[0])
        self.assertIn("releases", told[0])


class GrabGuardTest(unittest.TestCase):
    def _top(self, visible):
        class Top:
            def __init__(s):
                s.vis, s.calls = visible, []
            def winfo_toplevel(s): return s
            def winfo_viewable(s): return s.vis
            def state(s): return "normal" if s.vis else "withdrawn"
            def deiconify(s): s.calls.append("deiconify")
            def lift(s): s.calls.append("lift")
            def focus_force(s): s.calls.append("focus")
            def grab_release(s): s.calls.append("release")
            def title(s): return "Add parameters from an A2L"
        return Top()

    def test_hidden_grab_is_shown_then_released(self):
        from nodice.ui import watchdog
        t = [0.0]
        g = watchdog.GrabGuard(clock=lambda: t[0])
        top = self._top(False)

        class Root:
            def grab_current(s): return top
        root = Root()
        self.assertIsNone(g.check(root))          # first sighting
        t[0] = 2.0
        self.assertIn("showed", g.check(root))
        self.assertIn("deiconify", top.calls)
        t[0] = 4.0; g.check(root)
        t[0] = 6.0
        self.assertIn("let go", g.check(root))
        self.assertIn("release", top.calls)

    def test_visible_grab_left_alone(self):
        from nodice.ui import watchdog
        t = [0.0]
        g = watchdog.GrabGuard(clock=lambda: t[0])
        top = self._top(True)

        class Root:
            def grab_current(s): return top
        for i in range(5):
            t[0] = i * 2.0
            self.assertIsNone(g.check(Root()))
        self.assertEqual(top.calls, [])


class StarveGuardTest(unittest.TestCase):
    def test_flood_detected_and_popup_closed(self):
        from nodice.ui import watchdog
        t = [0.0]
        g = watchdog.StarveGuard(clock=lambda: t[0])
        self.assertTrue(g.probe_sent())
        self.assertFalse(g.probe_sent())           # one probe at a time
        for _ in range(500):
            g.saw("<Configure>", "Toplevel .!a2lpicker")
        t[0] = 3.0
        self.assertIsNone(g.starving())
        t[0] = watchdog.STARVE_S + 1
        self.assertTrue(g.starving())
        self.assertIn("<Configure> on Toplevel .!a2lpicker", g.report())

        calls = []

        class Top:
            def winfo_toplevel(s): return s
            def grab_release(s): calls.append("release")
            def destroy(s): calls.append("destroy")
            def title(s): return "Add parameters from an A2L"
        top = Top()

        class Root:
            def grab_current(s): return top
        notes = []
        orig = watchdog.rescue.log_note
        watchdog.rescue.log_note = notes.append
        try:
            watchdog._rescue_from_starving(Root(), g, g.starving())
        finally:
            watchdog.rescue.log_note = orig
        self.assertEqual(calls, ["release", "destroy"])
        self.assertIn("Closed the popup 'Add parameters from an A2L'", notes[0])
        self.assertIn("<Configure>", notes[0])

    def test_idle_clears(self):
        from nodice.ui import watchdog
        t = [0.0]
        g = watchdog.StarveGuard(clock=lambda: t[0])
        g.probe_sent()
        g.idle_reached()
        t[0] = 100
        self.assertIsNone(g.starving())
