"""Installed (Program Files) copies update by running the new installer."""

import os
import tempfile
import unittest
from unittest import mock

from nodice import updater
from tests.test_updater import _fake_resp


def _release(tag):
    return {"tag_name": tag, "assets": [
        {"name": "NoDiCE.exe", "url": "https://api/asset/exe", "browser_download_url": "https://dl/NoDiCE.exe"},
        {"name": "NoDiCE-Setup.exe", "url": "https://api/asset/setup",
         "browser_download_url": "https://dl/NoDiCE-Setup.exe"},
    ]}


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


class AssetChoice(unittest.TestCase):
    def _check(self, installed):
        with mock.patch.object(updater, "__version__", "0.3.1"), \
             mock.patch.object(updater, "is_installed", return_value=installed), \
             mock.patch.object(updater, "_api_request", return_value=_fake_resp(_release("v0.3.2"))):
            return updater._release_check()

    def test_installed_copy_wants_setup(self):
        res = self._check(True)
        self.assertEqual(res["kind"], "installer")
        self.assertEqual(res["api_url"], "https://api/asset/setup")

    def test_portable_copy_also_uses_the_installer(self):
        # Releases carry only NoDiCE-Setup.exe since v0.4.0.
        res = self._check(False)
        self.assertEqual(res["kind"], "installer")
        self.assertNotEqual(res["api_url"], "https://api/asset/exe")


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
