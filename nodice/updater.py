"""In-app "Check for Updates" -- pull the latest No-DiCE from GitHub.

Gordon installs No-DiCE by cloning the repo with GitHub Desktop, so the app
folder is a normal git checkout and GitHub Desktop has already stored his
GitHub sign-in with git's credential helper. That lets us update with a plain
`git pull` straight from the app, which:

  * works with his PRIVATE repo (git reuses the stored credentials -- a plain
    zip download of a private repo would need a token we don't want to handle),
  * only touches files tracked in the repo (his saved logs/CSVs and any
    parameter files he keeps elsewhere are left completely alone),
  * is fast-forward-only, so it never tries to merge/rewrite and never clobbers
    local changes -- if it can't fast-forward it stops and reports, untouched.

If the folder isn't a git checkout (or git isn't installed) we say so plainly
instead of guessing. Nothing here runs the GUI thread; the UI calls these from
a worker thread and shows the returned status.
"""

import os
import subprocess
import sys

# Don't flash a console window when we shell out to git on Windows.
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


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
    """Run a git command in `root`; return (returncode, combined_output)."""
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
    """The tracking branch to compare against (e.g. origin/main)."""
    rc, out = _git(root, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    if rc == 0 and out:
        return out
    return "origin/main"


def check_for_updates(root=None):
    """Fetch and see whether the remote is ahead of the local checkout.

    Returns a dict with:
        status : "up_to_date" | "available" | "no_git" | "error"
        message: human-readable line for the status bar / dialog
        behind : number of new commits (when status == "available")
    """
    root = root or find_repo_root()
    if not root:
        return {"status": "no_git", "message":
                "No-DiCE isn't set up for auto-update. Reinstall it by cloning "
                "the repo with GitHub Desktop and updates will work from here."}
    if not _git_available():
        return {"status": "no_git", "message":
                "Git isn't installed, so No-DiCE can't auto-update. Install "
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


def apply_update(root=None):
    """Fast-forward the checkout to the latest remote commit.

    Returns {status: "ok" | "error", message: ...}. On any trouble it leaves
    the checkout exactly as it was (fast-forward-only never rewrites files).
    """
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


def relaunch(root=None):
    """Start a fresh copy of No-DiCE, then the caller should close this one.

    Goes through the launcher (No-DiCE.bat) so any newly added dependencies get
    installed on the way back up; falls back to re-running the module directly.
    """
    root = root or find_repo_root() or os.getcwd()
    bat = os.path.join(root, "No-DiCE.bat")
    try:
        if sys.platform == "win32" and os.path.exists(bat):
            os.startfile(bat)  # noqa: S606 -- launching our own script
            return True
        subprocess.Popen([sys.executable, "-m", "nodice.ui.app"], cwd=root)
        return True
    except Exception:
        return False
