"""First-run dependency bootstrap.

The styled window (customtkinter) and the live plots (matplotlib) are not part
of Python's standard library. To keep No-DiCE one double-click with no manual
steps, the launcher runs this first: it checks whether those packages are
present and, if not, pip-installs them, printing a friendly message. After this
finishes the app starts normally.
"""

import importlib.util
import subprocess
import sys

# module name -> pip package name
REQUIRED = {
    "customtkinter": "customtkinter",
    "matplotlib": "matplotlib",
}


def missing_packages():
    return [pip for mod, pip in REQUIRED.items() if importlib.util.find_spec(mod) is None]


def ensure_dependencies():
    missing = missing_packages()
    if not missing:
        return True
    print("=" * 56)
    print(" No-DiCE first-time setup")
    print(" Installing: " + ", ".join(missing))
    print(" (one-time, needs internet; takes a minute)")
    print("=" * 56)
    try:
        subprocess.check_call(
            [sys.executable, "-m", "pip", "install", "--upgrade", *missing]
        )
    except Exception as exc:
        print()
        print("Automatic setup failed:", exc)
        print("You can install it yourself with:")
        print(f"    {sys.executable} -m pip install " + " ".join(missing))
        return False
    print("Setup complete.")
    return True


if __name__ == "__main__":
    sys.exit(0 if ensure_dependencies() else 1)
