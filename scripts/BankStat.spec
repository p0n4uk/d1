# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files

root = Path(SPECPATH).parent
a = Analysis(
    [str(root / "bankstat_desktop.pyw")],
    pathex=[str(root)],
    binaries=[],
    datas=collect_data_files("bankstat", includes=["web/*", "builtin_templates/*.json", "demo_assets/synthetic_scan.pdf"]),
    hiddenimports=["uvicorn.logging", "uvicorn.loops.asyncio", "uvicorn.protocols.http.h11_impl",
                   "uvicorn.lifespan.on", "webview.platforms.winforms", "webview.platforms.edgechromium",
                   "pythonnet", "clr_loader", "clr_loader.netfx"],
    hookspath=[], hooksconfig={}, runtime_hooks=[],
    excludes=["PyQt5", "PyQt6", "PySide2", "PySide6", "gi", "gtk", "playwright", "pytest",
              "webview.platforms.cocoa", "webview.platforms.gtk", "webview.platforms.qt"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="BankStat", debug=False,
          bootloader_ignore_signals=False, strip=False, upx=False, console=False,
          disable_windowed_traceback=False, icon=str(root / "bankstat" / "web" / "bankstat-icon.ico"))
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="BankStat")
