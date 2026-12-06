# PyInstaller spec: one folder, two programs sharing it.
#   LayerProof.exe      windowed (app window, after-slice window). No console flashes.
#   layerproof-cli.exe  console (command line, scripts, farms).
# Build:  python -m PyInstaller --noconfirm --clean --distpath <dist> --workpath <work> packaging\LayerProof.spec
import os

HERE = SPECPATH
ROOT = os.path.dirname(HERE)
ICON = os.path.join(HERE, "layerproof.ico")
EXCLUDE = ["tkinter", "unittest", "pydoc", "matplotlib", "scipy", "pandas"]

a = Analysis([os.path.join(HERE, "launcher.py")], pathex=[ROOT], excludes=EXCLUDE)
pyz = PYZ(a.pure)

gui = EXE(pyz, a.scripts, [], exclude_binaries=True, name="LayerProof", console=False, icon=ICON,
          upx=False)
cli = EXE(pyz, a.scripts, [], exclude_binaries=True, name="layerproof-cli", console=True, icon=ICON,
          upx=False)

coll = COLLECT(gui, cli, a.binaries, a.datas, upx=False, name="LayerProof")
