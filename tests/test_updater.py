"""Updater logic tests -- run on any OS, no network (GitHub is mocked)."""

import io
import os
import sys
import tempfile
import unittest
import urllib.error
from unittest import mock

from nodice import updater


class VersionCompare(unittest.TestCase):
    def test_newer(self):
        self.assertTrue(updater._is_newer("v0.3.1", "0.3.0"))
        self.assertTrue(updater._is_newer("v1.0.0", "0.9.9"))
        self.assertTrue(updater._is_newer("0.10.0", "0.9.0"))   # numeric, not string

    def test_not_newer(self):
        self.assertFalse(updater._is_newer("v0.3.0", "0.3.0"))
        self.assertFalse(updater._is_newer("v0.2.9", "0.3.0"))


class _FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


LATEST = "https://github.com/gordonberthoud-cloud/NoDiCE/releases/latest"
SETUP = "https://github.com/gordonberthoud-cloud/NoDiCE/releases/download/v0.4.0/NoDiCE-Setup.exe"


class GitHub:
    """A pretend github.com: {address: where it leads, or the error it gives}. Keeps every request."""

    def __init__(self, pages):
        self.pages, self.asked = pages, []

    def __call__(self, req, timeout=None):
        self.asked.append(req)
        answer = self.pages.get(req.full_url, 404)
        if isinstance(answer, int):
            raise urllib.error.HTTPError(req.full_url, answer, "x", {}, None)
        if isinstance(answer, Exception):
            raise answer
        resp = _FakeResp(answer if isinstance(answer, bytes) else b"")
        resp.geturl = lambda: answer
        return resp


def on_github(pages):
    return mock.patch.object(updater.urllib.request, "urlopen", GitHub(pages))


class ReleaseCheck(unittest.TestCase):
    TAG = "https://github.com/gordonberthoud-cloud/NoDiCE/releases/tag/v0.4.0"

    def check(self, pages, version="0.3.0"):
        with mock.patch.object(updater, "__version__", version), on_github(pages) as gh:
            return updater._release_check(), gh

    def test_update_available(self):
        res, _ = self.check({LATEST: self.TAG, SETUP: "https://files/x"})
        self.assertEqual((res["status"], res["version"]), ("available", "v0.4.0"))
        self.assertEqual(res["browser_url"], SETUP)

    def test_up_to_date(self):
        res, _ = self.check({LATEST: self.TAG}, version="0.4.0")
        self.assertEqual(res["status"], "up_to_date")

    def test_installer_not_attached_yet(self):
        res, _ = self.check({LATEST: self.TAG})
        self.assertEqual(res["status"], "error")
        self.assertIn("attached yet", res["message"])

    def test_no_release_yet(self):
        res, _ = self.check({LATEST: "https://github.com/gordonberthoud-cloud/NoDiCE/releases"})
        self.assertIn("No NoDiCE release", res["message"])

    def test_github_refusing_never_asks_for_a_key(self):
        for code in (401, 403, 404, 429, 500):
            res, _ = self.check({LATEST: code})
            self.assertEqual(res["status"], "error", code)
            self.assertNotIn("key", res["message"].lower())

    def test_no_internet(self):
        for exc in (urllib.error.URLError("down"), TimeoutError("slow")):
            self.assertEqual(self.check({LATEST: exc})[0]["status"], "error")

    def test_a_key_saved_by_an_older_nodice_is_not_sent(self):
        home = tempfile.mkdtemp()
        os.makedirs(os.path.join(home, "NoDiCE"))
        with open(os.path.join(home, "NoDiCE", "github-key.txt"), "w") as fh:
            fh.write("github_pat_expired")
        with mock.patch.dict(os.environ, {"APPDATA": home, "NODICE_GITHUB_TOKEN": "github_pat_env"}):
            _, gh = self.check({LATEST: self.TAG, SETUP: "https://files/x"})
            with on_github({SETUP: b"x" * 5000}) as dl:
                self.assertIsNone(updater._download({"browser_url": SETUP}, os.path.join(home, "s.exe")))
            with on_github({}) as api:
                updater.list_releases()
        asked = gh.asked + dl.asked + api.asked
        self.assertGreaterEqual(len(asked), 4)
        for req in asked:
            self.assertNotIn("github_pat", repr(req.header_items()) + req.full_url)

    def test_repair_still_offers_the_newest_when_the_list_is_refused(self):
        with on_github({LATEST: self.TAG}):
            rels, err = updater.list_releases()
        self.assertIsNone(err)
        self.assertEqual([r["version"] for r in rels], ["v0.4.0"])
        from nodice import rescue
        self.assertIn("v0.4.0", rescue.describe(rels[0], installed="0.3.0"))


class ModeDispatch(unittest.TestCase):
    def test_frozen_uses_releases(self):
        with mock.patch.object(sys, "frozen", True, create=True), \
             mock.patch.object(updater, "_release_check", return_value={"status": "x"}) as rc, \
             mock.patch.object(updater, "_git_check") as gc:
            updater.check_for_updates()
        rc.assert_called_once(); gc.assert_not_called()

    def test_source_uses_git(self):
        with mock.patch.object(updater, "is_frozen", return_value=False), \
             mock.patch.object(updater, "_git_check", return_value={"status": "x"}) as gc, \
             mock.patch.object(updater, "_release_check") as rc:
            updater.check_for_updates()
        gc.assert_called_once(); rc.assert_not_called()


if __name__ == "__main__":
    unittest.main()
