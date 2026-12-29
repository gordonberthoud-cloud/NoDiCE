# PyInstaller spec for the INSTALLED NoDiCE -- one-folder mode.
#
# The installer (NoDiCE.iss) ships this folder. One-folder starts much faster
# than the single-file NoDiCE.exe, because nothing has to be unpacked to a
# temp folder each time it opens. Built by .github/workflows/build-exe.yml:
#   pyinstaller --distpath dist/folder --workpath build/folder NoDiCE-folder.spec
#   -> dist/folder/NoDiCE/NoDiCE.exe (+ _internal/)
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
datas += [("nodice/data/obd_dtc.json.gz", "nodice/data")]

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
    [],
    exclude_binaries=True,
    name="NoDiCE",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,              # windowed app, no console
    icon="assets/nodice.ico",
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    name="NoDiCE",
)
