"""Installed (Program Files) copies update by running the new installer."""

import os
import tempfile
import unittest
from unittest import mock

from nodice import updater


class InstalledDetection(unittest.TestCase):
    def test_uninstaller_next_to_exe_means_installed(self):
        d = tempfile.mkdtemp()
        exe = os.path.join(d, "NoDiCE.exe")
        open(exe, "w").close()
        self.assertFalse(updater.is_installed(exe))
        open(os.path.join(d, "unins000.exe"), "w").close()
        self.assertTrue(updater.is_installed(exe))

    def test_source_checkout_is_not_installed(self):
        with mock.patch.object(updater, "is_frozen", return_value=False):
            self.assertFalse(updater.is_installed())


class InstallerApply(unittest.TestCase):
    def test_downloads_then_runs_setup_silently(self):
        def fake_download(info, dest):
            with open(dest, "wb") as fh:
                fh.write(b"x" * 5000)
        with mock.patch.object(updater, "_download", side_effect=fake_download), \
             mock.patch.object(updater, "_launch_installer") as launch:
            res = updater._release_apply({"kind": "installer"})
        self.assertEqual(res["status"], "installer_started")
        setup = launch.call_args[0][0]
        self.assertTrue(setup.endswith("NoDiCE-Setup.exe"))
        self.assertIn("/RELAUNCH=1", updater.SETUP_ARGS)
        self.assertIn("/VERYSILENT", updater.SETUP_ARGS)   # no plain installer window

    def test_a_job_started_during_the_download_is_not_cut_off(self):
        with mock.patch.object(updater, "_download", return_value=None), \
             mock.patch.object(updater, "_launch_installer") as launch:
            res = updater._release_apply({"kind": "installer"}, ready=lambda: False)
        self.assertEqual(res["status"], "not_now")
        launch.assert_not_called()

    def test_declined_permission_keeps_app_running(self):
        with mock.patch.object(updater, "_download", return_value=None), \
             mock.patch.object(updater, "_launch_installer", side_effect=OSError("cancelled by the user")):
            res = updater._release_apply({"kind": "installer"})
        self.assertEqual(res["status"], "error")


class InnoScript(unittest.TestCase):
    def test_script_matches_updater(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        iss = open(os.path.join(root, "NoDiCE.iss"), encoding="utf-8").read()
        self.assertIn("OutputBaseFilename=NoDiCE-Setup", iss)
        self.assertIn("{param:RELAUNCH|0}", iss)
        self.assertIn("{autopf}", iss)
        self.assertIn("desktopicon", iss)
        self.assertIn(r"dist\folder\NoDiCE\*", iss)  # one-folder build


class AutoRelease(unittest.TestCase):
    def test_merge_to_main_publishes_the_release(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        wf = open(os.path.join(root, ".github", "workflows", "build-exe.yml"), encoding="utf-8").read()
        self.assertIn("branches: [main]", wf)
        self.assertIn("gh release create $tag", wf)
        self.assertIn('gh release create $tag "dist/NoDiCE-Setup.exe" `', wf)
        self.assertNotIn('"dist/NoDiCE.exe"', wf)          # only the installer is published
        self.assertIn("gh release view $tag", wf)  # never re-publishes an existing version


if __name__ == "__main__":
    unittest.main()
