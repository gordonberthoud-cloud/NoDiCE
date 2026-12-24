# PyInstaller spec for the customer app DEMO: one file to double-click.
# Built by .github/workflows/customer-app.yml -> dist/TuneAppDemo.exe
# It holds none of NoDiCE's car data (loader, engine files, labels).

from PyInstaller.utils.hooks import collect_all

datas, binaries, hiddenimports = collect_all("customtkinter")
datas += [("assets/nodice.ico", "assets")]

a = Analysis(["customer_app_main.py"], pathex=[], binaries=binaries, datas=datas, hiddenimports=hiddenimports,
             hookspath=[], runtime_hooks=[], excludes=["matplotlib", "numpy"], noarchive=False)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name="TuneAppDemo", debug=False, strip=False, upx=False,
          console=False, icon="assets/nodice.ico")
