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
