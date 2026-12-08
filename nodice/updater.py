"""In-app "Check for Updates" -- works both from source and as a packaged .exe.

Two very different situations, picked automatically:

* **Running from source** (the GitHub Desktop clone): the app folder is a git
  checkout, so we update with a fast-forward `git pull`. This reuses the GitHub
  sign-in GitHub Desktop already stored, which matters because the repo is
  private.

* **Running as the packaged NoDiCE.exe** (PyInstaller, `sys.frozen`): there is
  no git repo or Python source to pull. Instead we ask GitHub *Releases* for the
  latest version, download the new `NoDiCE.exe`, swap it in next to the running
  one, and restart. (On Windows a running .exe can't be overwritten but it *can*
  be renamed, so we rename the old one aside, drop the new one in its place, and
  clean up the leftover on next launch.)

Either way we only ever touch the app itself -- never Gordon's saved logs, CSVs
or `.ecu` parameter files -- and we degrade to a plain, clear message on any
error (no internet, no git, a private release we can't authenticate to, etc.).

Private-repo note: downloading a Release asset from a *private* repo needs a
GitHub key (a read-only fine-grained token). The first time the check is
refused, the app asks Gordon to paste one and saves it with save_token() to
%APPDATA%\\NoDiCE\\github-key.txt (per Windows user, outside the app folder, so
updates never touch it). It's also read from the ``NODICE_GITHUB_TOKEN``
environment variable or a ``NoDiCE.token`` file next to the exe. A public repo
needs no key.
"""

import json
import os
import subprocess
import tempfile
import sys
import urllib.error
import urllib.request

from . import __version__

REPO = "gordonberthoud-cloud/NoDiCE"
ASSET_NAME = "NoDiCE.exe"            # portable copy: swapped in place
SETUP_ASSET_NAME = "NoDiCE-Setup.exe"  # installed copy: run the new installer
# Switches for the Inno Setup installer when it runs as an update: no windows
# at all (the installer's own plain progress window didn't match NoDiCE's
# look), close the running NoDiCE, then start it again. NoDiCE's own themed
# popup says what is happening before it closes.
SETUP_ARGS = "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CLOSEAPPLICATIONS /RELAUNCH=1"
_API = "https://api.github.com"

# Don't flash a console window when we shell out to git on Windows.
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


# ---------------------------------------------------------------------------
# which mode are we in?
# ---------------------------------------------------------------------------
def is_frozen():
    """True when running as the packaged PyInstaller .exe."""
    return bool(getattr(sys, "frozen", False))


def is_installed(exe=None):
    """True when this exe was put in place by NoDiCE-Setup.exe.

    Inno Setup always leaves its uninstaller (unins000.exe) next to the app.
    """
    if exe is None:
        if not is_frozen():
            return False
        exe = sys.executable
    return os.path.exists(os.path.join(os.path.dirname(os.path.abspath(exe)), "unins000.exe"))


def check_for_updates(root=None):
    """Dispatch to the right updater. See module docstring.

    Returns a dict with at least {status, message}; status is one of
    up_to_date | available | no_git | no_auth | error. When "available",
    the same dict is what you pass back to apply_update().
    """
    if is_frozen():
        return _release_check()
    return _git_check(root)


def apply_update(info=None, root=None):
    """Apply an update previously found by check_for_updates()."""
    if is_frozen():
        return _release_apply(info or {})
    return _git_apply(root)


# ---------------------------------------------------------------------------
# version helpers
# ---------------------------------------------------------------------------
def _parse(ver):
    ver = (ver or "").strip().lstrip("vV")
    parts = []
    for chunk in ver.split("."):
        num = "".join(c for c in chunk if c.isdigit())
        parts.append(int(num) if num else 0)
    return tuple(parts) or (0,)


def _is_newer(remote, local):
    return _parse(remote) > _parse(local)


# ---------------------------------------------------------------------------
# packaged .exe: GitHub Releases
# ---------------------------------------------------------------------------
def token_file():
    """Where the pasted GitHub key is kept: %APPDATA%\\NoDiCE\\github-key.txt."""
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    return os.path.join(base, "NoDiCE", "github-key.txt")


def save_token(token):
    """Remember the GitHub key the user pasted (or forget it if empty)."""
    path = token_file()
    token = (token or "").strip()
    if not token:
        try:
            os.remove(path)
        except OSError:
            pass
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(token + "\n")


def have_token():
    return bool(_token())


def _read_first_line(path):
    try:
        if os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                return fh.readline().strip()
    except Exception:
        pass
    return ""


def _token():
    tok = os.environ.get("NODICE_GITHUB_TOKEN", "").strip()
    if tok:
        return tok
    tok = _read_first_line(token_file())
    if tok:
        return tok
    return _read_first_line(os.path.join(os.path.dirname(sys.executable), "NoDiCE.token"))


def _api_request(url, accept="application/vnd.github+json"):
    req = urllib.request.Request(url)
    req.add_header("Accept", accept)
    req.add_header("User-Agent", "NoDiCE-Updater")
    tok = _token()
    if tok:
        # "Unredirected" so the key is NOT forwarded when GitHub redirects an
        # asset download to its file-storage host (which rejects a second auth
        # and must never see the key anyway).
        req.add_unredirected_header("Authorization", f"Bearer {tok}")
    return urllib.request.urlopen(req, timeout=60)


def _release_check():
    url = f"{_API}/repos/{REPO}/releases/latest"
    try:
        with _api_request(url) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403, 404):
            return _explain_refusal(exc.code)
        return {"status": "error", "message": f"GitHub returned an error ({exc.code})."}
    except urllib.error.URLError:
        return {"status": "error", "message":
                "Couldn't reach GitHub. Check your internet connection and try again."}
    except Exception as exc:
        return {"status": "error", "message": f"Update check failed: {exc}"}

    tag = data.get("tag_name") or data.get("name") or ""
    # Releases carry only the installer (v0.4.0+). A portable copy updates by
    # running it too, which installs NoDiCE properly.
    want = SETUP_ASSET_NAME
    asset = next((a for a in data.get("assets", []) if a.get("name") == want), None)
    if not asset:
        return {"status": "error", "message":
                f"The latest release has no {want} attached yet. Try again shortly."}

    if not _is_newer(tag, __version__):
        return {"status": "up_to_date", "message": "You're up to date."}

    return {"status": "available", "version": tag,
            "api_url": asset.get("url"),
            "browser_url": asset.get("browser_download_url"),
            "kind": "installer",
            "message": f"Update found ({tag}), installing…"}


def list_releases(limit=30):
    """Every published NoDiCE version that has an installer, newest first.

    Returns (list, error): list items are the dicts apply_update() takes
    ({"status": "available", "version", "api_url", "browser_url", "kind"}),
    error is None or an error/no_auth dict like _release_check gives.
    """
    url = f"{_API}/repos/{REPO}/releases?per_page={int(limit)}"
    try:
        with _api_request(url) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403, 404):
            return [], _explain_refusal(exc.code)
        return [], {"status": "error", "message": f"GitHub returned an error ({exc.code})."}
    except Exception as exc:
        return [], {"status": "error", "message": f"Couldn't reach GitHub: {exc}"}
    out = []
    for rel in data if isinstance(data, list) else []:
        if rel.get("draft"):
            continue
        asset = next((a for a in rel.get("assets", []) if a.get("name") == SETUP_ASSET_NAME), None)
        if not asset:
            continue
        out.append({"status": "available", "version": rel.get("tag_name") or rel.get("name") or "?",
                    "published": (rel.get("published_at") or "")[:10],
                    "api_url": asset.get("url"), "browser_url": asset.get("browser_download_url"),
                    "kind": "installer"})
    out.sort(key=lambda r: _parse(r["version"]), reverse=True)
    return out, None


def latest_installer():
    """The newest release's installer, whatever version this copy is.

    Used by the rescue path (a frozen or broken NoDiCE): unlike
    check_for_updates() it doesn't need a newer version, so the same version
    can be reinstalled to repair it. Returns the same dicts as _release_check:
    status "available" (pass to apply_update) or an error/no_auth dict.
    """
    info = _release_check()
    if info.get("status") == "up_to_date":
        # _release_check stops before giving the download details; ask again
        # and take them regardless of version.
        try:
            with _api_request(f"{_API}/repos/{REPO}/releases/latest") as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            return {"status": "error", "message": f"Couldn't reach GitHub: {exc}"}
        asset = next((a for a in data.get("assets", []) if a.get("name") == SETUP_ASSET_NAME), None)
        if not asset:
            return {"status": "error", "message": "The latest release has no installer attached."}
        info = {"status": "available", "version": data.get("tag_name", ""),
                "api_url": asset.get("url"), "browser_url": asset.get("browser_download_url"),
                "kind": "installer"}
    if info.get("status") == "available":
        info["kind"] = "installer"     # a rescue always runs the installer
    return info


def _explain_refusal(code):
    """Turn a 401/403/404 from the releases call into the right next step."""
    if not _token():
        return {"status": "no_auth", "message":
                "NoDiCE is kept private on GitHub, so it needs your GitHub key "
                "(a read-only access token) once to download updates."}
    if code == 404:
        # A 404 with a key means either "no release yet" or "key can't see the
        # repo". Ask about the repo itself to tell them apart.
        try:
            with _api_request(f"{_API}/repos/{REPO}"):
                pass
            return {"status": "error", "message":
                    "No NoDiCE release has been published yet. Try again later."}
        except Exception:
            pass
    return {"status": "bad_key", "message":
            "GitHub didn't accept the saved key (it may be mistyped, expired, or "
            "not allowed to read NoDiCE). Paste a new one to continue."}


def _download(info, dest):
    """Fetch a release asset to `dest`. Returns an error dict or None."""
    api_url = info.get("api_url")
    browser_url = info.get("browser_url")
    # Prefer the authenticated asset API (works for private repos with a token);
    # fall back to the public browser URL.
    try:
        if _token() and api_url:
            with _api_request(api_url, accept="application/octet-stream") as resp, \
                    open(dest, "wb") as out:
                _copy(resp, out)
        else:
            req = urllib.request.Request(browser_url, headers={"User-Agent": "NoDiCE-Updater"})
            with urllib.request.urlopen(req, timeout=120) as resp, open(dest, "wb") as out:
                _copy(resp, out)
    except Exception as exc:
        _quiet_remove(dest)
        return {"status": "error", "message":
                "Couldn't download the update.\n\n(" + str(exc) + ")\n\nYour app is untouched."}
    if os.path.getsize(dest) < 1000:   # sanity: a real exe is much bigger
        _quiet_remove(dest)
        return {"status": "error", "message": "The downloaded update looked empty; nothing changed."}
    return None


def _release_apply(info):
    if info.get("kind") == "installer":
        return _installer_apply(info)
    exe = os.path.abspath(sys.executable)
    folder = os.path.dirname(exe)
    new_tmp = os.path.join(folder, "NoDiCE.new.exe")
    err = _download(info, new_tmp)
    if err:
        return err

    old = exe + ".old"
    try:
        _quiet_remove(old)
        os.rename(exe, old)          # a running .exe can be renamed on Windows
        os.rename(new_tmp, exe)      # drop the new one into place
    except Exception as exc:
        # Try to put things back the way they were.
        try:
            if not os.path.exists(exe) and os.path.exists(old):
                os.rename(old, exe)
        except Exception:
            pass
        _quiet_remove(new_tmp)
        return {"status": "error", "message":
                "Couldn't install the update.\n\n(" + str(exc) + ")\n\nYour app is untouched."}

    return {"status": "ok", "message": "Updated, restarting."}


def _installer_apply(info):
    """Installed copy: download NoDiCE-Setup.exe to %TEMP% and run it.

    Windows asks for permission (it installs into Program Files). The
    installer closes this NoDiCE, replaces it, and starts the new one.
    """
    folder = tempfile.mkdtemp(prefix="NoDiCE-update-")
    setup = os.path.join(folder, SETUP_ASSET_NAME)
    err = _download(info, setup)
    if err:
        return err
    try:
        _launch_installer(setup)
    except Exception as exc:
        return {"status": "error", "message":
                "The update downloaded but the installer didn't start.\n\n(" + str(exc)
                + ")\n\nYou can run it yourself from:\n" + setup}
    return {"status": "installer_started", "message": "Installing the update, NoDiCE will restart."}


def _launch_installer(setup):
    # ShellExecute so Windows shows the normal "allow changes?" prompt.
    os.startfile(setup, "open", SETUP_ARGS)  # noqa: S606 -- our own downloaded installer


def cleanup_old_exe():
    """Delete the leftover NoDiCE.exe.old from a previous self-update."""
    if not is_frozen():
        return
    _quiet_remove(os.path.abspath(sys.executable) + ".old")


def _copy(resp, out, chunk=65536):
    while True:
        buf = resp.read(chunk)
        if not buf:
            break
        out.write(buf)


def _quiet_remove(path):
    try:
        if path and os.path.exists(path):
            os.remove(path)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# source checkout: git pull
# ---------------------------------------------------------------------------
def find_repo_root(start=None):
    """Walk upward from this file until we find the .git folder, or None."""
    d = start or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    while True:
        if os.path.isdir(os.path.join(d, ".git")):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def _git(root, *args, timeout=90):
    cp = subprocess.run(
        ["git", "-C", root, *args],
        capture_output=True, text=True, timeout=timeout,
        creationflags=_NO_WINDOW,
    )
    return cp.returncode, (cp.stdout + cp.stderr).strip()


def _git_available():
    try:
        subprocess.run(["git", "--version"], capture_output=True, text=True,
                       timeout=15, creationflags=_NO_WINDOW)
        return True
    except Exception:
        return False


def _upstream(root):
    rc, out = _git(root, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    if rc == 0 and out:
        return out
    return "origin/main"


def _git_check(root=None):
    root = root or find_repo_root()
    if not root:
        return {"status": "no_git", "message":
                "NoDiCE isn't set up for auto-update. Reinstall it by cloning "
                "the repo with GitHub Desktop and updates will work from here."}
    if not _git_available():
        return {"status": "no_git", "message":
                "Git isn't installed, so NoDiCE can't auto-update. Install "
                "GitHub Desktop (it includes git), then try again."}

    rc, out = _git(root, "fetch", "--quiet", "origin")
    if rc != 0:
        return {"status": "error", "message":
                "Couldn't reach GitHub. Check your internet connection and try "
                "again.\n\n(" + (out or "git fetch failed") + ")"}

    upstream = _upstream(root)
    rc_local, local = _git(root, "rev-parse", "HEAD")
    rc_remote, remote = _git(root, "rev-parse", upstream)
    if rc_local != 0 or rc_remote != 0:
        return {"status": "error", "message":
                "Couldn't compare versions.\n\n(" + (local + " " + remote).strip() + ")"}

    if local == remote:
        return {"status": "up_to_date", "message": "You're up to date."}

    rc, count = _git(root, "rev-list", "--count", f"HEAD..{upstream}")
    behind = int(count) if rc == 0 and count.isdigit() else 0
    return {"status": "available", "behind": behind,
            "message": f"Update found ({behind} new change"
                       f"{'s' if behind != 1 else ''}), installing…"}


def _git_apply(root=None):
    root = root or find_repo_root()
    if not root:
        return {"status": "error", "message": "App folder isn't a git checkout."}
    upstream = _upstream(root)
    rc, out = _git(root, "merge", "--ff-only", upstream)
    if rc != 0:
        return {"status": "error", "message":
                "The update couldn't be applied automatically, usually because "
                "the app folder has local changes.\n\n(" + (out or "ff-only merge failed") +
                ")\n\nYour files are untouched."}
    return {"status": "ok", "message": "Updated, restarting."}


# ---------------------------------------------------------------------------
# relaunch (both modes)
# ---------------------------------------------------------------------------
def relaunch(root=None):
    """Start a fresh copy of NoDiCE, then the caller should close this one."""
    try:
        if is_frozen():
            subprocess.Popen([sys.executable], cwd=os.path.dirname(sys.executable))
            return True
        root = root or find_repo_root() or os.getcwd()
        bat = os.path.join(root, "NoDiCE.bat")
        if sys.platform == "win32" and os.path.exists(bat):
            os.startfile(bat)  # noqa: S606 -- launching our own script
            return True
        subprocess.Popen([sys.executable, "-m", "nodice.ui.app"], cwd=root)
        return True
    except Exception:
        return False
