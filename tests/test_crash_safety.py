"""Crash safety (Gordon 2026-12-14) and the grouped platform list."""

import os
import tempfile
import unittest
from unittest import mock

from nodice import rescue
from nodice.platforms import registry


class CrashSafetyTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.p = mock.patch.object(rescue, "error_log_path", lambda: os.path.join(self.d, "NoDiCE-errors.log"))
        self.p.start()

    def tearDown(self):
        self.p.stop()

    def _log(self):
        with open(os.path.join(self.d, "NoDiCE-errors.log"), encoding="utf-8") as fh:
            return fh.read()

    def test_clean_exit_then_unclean(self):
        self.assertIsNone(rescue.mark_running())      # first start
        rescue.mark_clean_exit()
        self.assertIsNone(rescue.mark_running())      # after a clean close
        # process "dies" (no clean exit); a different, dead pid wrote the flag
        with open(rescue.running_flag_path(), "w") as fh:
            fh.write("2026-12-10 10:00:00|0.5.13|999999999")
        with open(rescue.crash_file_path(), "w") as fh:
            fh.write("\n--- NoDiCE v0.5.13 started x ---\nWindows fatal exception: access violation\n")
        prev = rescue.mark_running()
        self.assertEqual(prev["version"], "0.5.13")
        self.assertIn("access violation", prev["crash"])
        self.assertIn("closed unexpectedly", self._log())

    def test_other_instance_running_is_not_a_crash(self):
        with open(rescue.running_flag_path(), "w") as fh:
            fh.write(f"x|0.5.13|{os.getppid()}")
        self.assertIsNone(rescue.mark_running())

    def test_recover_temp_logs(self):
        tmp, dest = os.path.join(self.d, "temp"), os.path.join(self.d, "logs")
        os.makedirs(tmp)
        with open(os.path.join(tmp, "tempLog_001.csv"), "w") as fh:
            fh.write("Time (s),rpm\n0.0,800\n")
        open(os.path.join(tmp, "tempLog_002.csv"), "w").close()        # empty: dropped
        out = rescue.recover_temp_logs(tmp, dest)
        self.assertEqual(len(out), 1)
        self.assertTrue(os.path.basename(out[0]).startswith("Recovered_"))
        self.assertEqual(os.listdir(tmp), [])

    def test_log_exception(self):
        try:
            raise ValueError("boom")
        except ValueError as exc:
            rescue.log_exception(exc, "a test")
        text = self._log()
        self.assertIn("Error in a test (NoDiCE kept running)", text)
        self.assertIn("ValueError: boom", text)

    def test_mainloop_survives_an_error(self):
        from nodice.rescue import run_mainloop
        calls = []

        class App:
            def mainloop(s):
                calls.append(1)
                if len(calls) == 1:
                    raise RuntimeError("stray")
            def winfo_exists(s):
                return True
        run_mainloop(App())
        self.assertEqual(len(calls), 2)
        self.assertIn("stray", self._log())

    def test_mainloop_gives_up_on_endless_errors(self):
        from nodice.rescue import run_mainloop

        class App:
            n = 0
            def mainloop(s):
                App.n += 1
                raise RuntimeError("again")
            def winfo_exists(s):
                return True
        run_mainloop(App(), max_restarts=3)
        self.assertEqual(App.n, 4)


class PlatformGroupsTest(unittest.TestCase):
    def test_every_platform_in_one_group(self):
        keys = [k for _h, ks in registry.GROUPS for k in ks]
        self.assertEqual(sorted(keys), sorted(registry.PLATFORMS))
        self.assertEqual(len(keys), len(set(keys)))

    def test_vag_names(self):
        self.assertEqual(registry.label("VAG"), "VAG TP2.0 (EDC17 diesel)")
        self.assertIn("TP2.0", registry.label("VAG_MED91"))
        self.assertEqual(registry.group_of("Ford_S197"), "Ford")
        self.assertEqual(registry.label("nope"), "nope")
        self.assertIn("VAG TP2.0", registry.unsupported_message("VAG"))

    def test_labels_unique(self):
        labels = [registry.label(k) for k in registry.PLATFORMS]
        self.assertEqual(len(labels), len(set(labels)))


class ExitIfStuckTest(unittest.TestCase):
    def test_fires_after_timeout(self):
        import threading
        done = threading.Event()
        codes = []
        with mock.patch.object(rescue, "_append_log", lambda t: None):
            rescue.exit_if_stuck(0.05, exit_=lambda c: (codes.append(c), done.set()))
            self.assertTrue(done.wait(2))
        self.assertEqual(codes, [0])
