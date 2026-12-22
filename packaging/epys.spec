# -*- mode: python ; coding: utf-8 -*-
# Epys: onedir build (never onefile: Defender quarantines it), like Folio, Arca and Kelya.
# Build: pyinstaller packaging/epys.spec --noconfirm --distpath <d> --workpath <w>
import os

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))  # SPECPATH = packaging/
ICON = os.path.join(ROOT, "packaging", "epys.ico")

datas = [
    (os.path.join(ROOT, "epys", "web"), os.path.join("epys", "web")),
    (ICON, "packaging"),
]
binaries = []
hiddenimports = ["webview.platforms.winforms", "clr_loader"]
hiddenimports += collect_submodules("epys")
for pkg in ("webview",):
    datas += collect_data_files(pkg)
    binaries += collect_dynamic_libs(pkg)
for pkg in ("pythonnet", "clr_loader"):     # runtime DLLs for pywebview's WinForms backend
    try:
        datas += collect_data_files(pkg)
        binaries += collect_dynamic_libs(pkg)
    except Exception:
        pass

a = Analysis(
    [os.path.join(ROOT, "epys", "app.py")],
    pathex=[ROOT],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "pytest", "matplotlib", "numpy", "IPython", "PyQt5", "PyQt6", "PySide2", "PySide6"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Epys",
          debug=False, strip=False, upx=False, console=False, icon=ICON)
coll = COLLECT(exe, a.binaries, a.zipfiles, a.datas, strip=False, upx=False, name="Epys")
