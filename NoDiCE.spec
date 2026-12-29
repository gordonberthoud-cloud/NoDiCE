# PyInstaller spec for NoDiCE -- a single-file, windowed Windows .exe.
# (This is the portable copy. The installer uses NoDiCE-folder.spec.)
#
# Built on a Windows runner by the GitHub Actions workflow
# (.github/workflows/build-exe.yml). Produces dist/NoDiCE.exe with Gordon's
# icon baked in and no console window.
#
# customtkinter ships theme JSON + assets as package data, so we collect the
# whole package; matplotlib's own PyInstaller hooks handle its data.

from PyInstaller.utils.hooks import collect_all

datas, binaries, hiddenimports = [], [], []
for _pkg in ("customtkinter",):
    _d, _b, _h = collect_all(_pkg)
    datas += _d
    binaries += _b
    hiddenimports += _h

# Ship the icon alongside the frozen app too, so the UI can set its window icon.
datas += [("assets/nodice.ico", "assets")]
# Built-in P1 ME9.0 secondary bootloader, used by Read/Flash.
datas += [("nodice/data/p1_me9_sbl.vbf", "nodice/data")]
datas += [("nodice/data/p2_me7_sbl.vbf", "nodice/data")]
# NoDiCE's own fast loader for the P1 ME9.0 (built from firmware/fastloader)
datas += [("nodice/data/fastloader/p1_me9_fastloader.bin", "nodice/data/fastloader")]
# The scripts a WiCAN Pro runs to flash, read and log a P1 ME9.0 (see nodice/wican.py)
datas += [("nodice/data/wican/*.be", "nodice/data/wican")]
# Built-in A2L + master binaries for finding Logger labels in a user's own .bin.
datas += [("nodice/data/xref", "nodice/data/xref")]
# The list of supported adapters (Connection page)
datas += [("nodice/data/supported_adapters.csv", "nodice/data")]
datas += [("nodice/data/volvo_dtc.tsv", "nodice/data")]
datas += [("nodice/data/me9_volvo_pcodes.tsv", "nodice/data")]

block_cipher = None

a = Analysis(
    ["nodice_main.py"],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=[],
    cipher=block_cipher,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name="NoDiCE",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    runtime_tmpdir=None,
    console=False,              # windowed app, no console
    icon="assets/nodice.ico",
)
