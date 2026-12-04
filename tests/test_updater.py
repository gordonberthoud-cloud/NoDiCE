"""Updater logic tests -- run on any OS, no network (GitHub is mocked)."""

import io
import json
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


def _fake_resp(payload):
    return _FakeResp(json.dumps(payload).encode())


class ReleaseCheck(unittest.TestCase):
    def _release(self, tag, with_asset=True):
        assets = [{"name": "NoDiCE-Setup.exe", "url": "https://api/asset/1",
                   "browser_download_url": "https://dl/NoDiCE-Setup.exe"}] if with_asset else []
        return {"tag_name": tag, "assets": assets}

    def test_update_available(self):
        with mock.patch.object(updater, "__version__", "0.3.0"), \
             mock.patch.object(updater, "_api_request", return_value=_fake_resp(self._release("v0.4.0"))):
            res = updater._release_check()
        self.assertEqual(res["status"], "available")
        self.assertEqual(res["version"], "v0.4.0")
        self.assertEqual(res["api_url"], "https://api/asset/1")

    def test_up_to_date(self):
        with mock.patch.object(updater, "__version__", "0.3.0"), \
             mock.patch.object(updater, "_api_request", return_value=_fake_resp(self._release("v0.3.0"))):
            self.assertEqual(updater._release_check()["status"], "up_to_date")

    def test_missing_asset(self):
        with mock.patch.object(updater, "_api_request",
                               return_value=_fake_resp(self._release("v9.9.9", with_asset=False))):
            self.assertEqual(updater._release_check()["status"], "error")

    def _http(self, code):
        return urllib.error.HTTPError("u", code, "x", {}, None)

    def test_private_repo_without_key_asks_for_one(self):
        with mock.patch.object(updater, "_token", return_value=""), \
             mock.patch.object(updater, "_api_request", side_effect=self._http(404)):
            res = updater._release_check()
        self.assertEqual(res["status"], "no_auth")
        self.assertIn("GitHub key", res["message"])

    def test_rejected_key(self):
        with mock.patch.object(updater, "_token", return_value="github_pat_bad"), \
             mock.patch.object(updater, "_api_request", side_effect=self._http(401)):
            self.assertEqual(updater._release_check()["status"], "bad_key")

    def test_key_ok_but_no_release_yet(self):
        # releases/latest -> 404, but the repo itself is readable with the key.
        def fake(url, accept=None):
            if url.endswith("/releases/latest"):
                raise self._http(404)
            return _fake_resp({"full_name": "x"})
        with mock.patch.object(updater, "_token", return_value="github_pat_ok"), \
             mock.patch.object(updater, "_api_request", side_effect=fake):
            res = updater._release_check()
        self.assertEqual(res["status"], "error")
        self.assertIn("No NoDiCE release", res["message"])

    def test_key_cannot_see_repo(self):
        with mock.patch.object(updater, "_token", return_value="github_pat_wrongrepo"), \
             mock.patch.object(updater, "_api_request", side_effect=self._http(404)):
            self.assertEqual(updater._release_check()["status"], "bad_key")

    def test_no_internet(self):
        with mock.patch.object(updater, "_api_request", side_effect=urllib.error.URLError("down")):
            self.assertEqual(updater._release_check()["status"], "error")


class KeyStorage(unittest.TestCase):
    def test_save_read_forget(self):
        tmp = tempfile.mkdtemp()
        with mock.patch.dict(os.environ, {"APPDATA": tmp, "NODICE_GITHUB_TOKEN": ""}):
            self.assertEqual(updater._token(), "")
            updater.save_token("  github_pat_abc123  ")
            self.assertTrue(updater.token_file().startswith(tmp))
            self.assertEqual(updater._token(), "github_pat_abc123")
            updater.save_token("")
            self.assertEqual(updater._token(), "")

    def test_key_not_forwarded_on_redirect(self):
        # The Authorization header must be "unredirected" so GitHub's file host
        # never receives it when an asset download redirects there.
        captured = {}
        def fake_urlopen(req, timeout=None):
            captured["req"] = req
            return _fake_resp({})
        with mock.patch.object(updater, "_token", return_value="github_pat_x"), \
             mock.patch.object(updater.urllib.request, "urlopen", side_effect=fake_urlopen):
            updater._api_request("https://api.github.com/x")
        req = captured["req"]
        self.assertIn("Authorization", req.unredirected_hdrs)
        self.assertNotIn("Authorization", req.headers)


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
