"""Entry point for the packaged No-DiCE.exe (PyInstaller bundles this).

Running from source still uses `python -m nodice.ui.app`; this thin wrapper
exists so PyInstaller has a single script to freeze into one .exe.
"""

from nodice.ui.app import main

if __name__ == "__main__":
    main()
