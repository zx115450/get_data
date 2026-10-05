# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 规格：onedir，再交给 Inno Setup 打成安装包。"""
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

root = Path(SPECPATH).resolve().parent

datas = [
    (str(root / "sandbox"), "sandbox"),
    (str(root / "data"), "data"),
    (str(root / ".env.example"), "."),
    (str(root / "packaging" / "使用说明.txt"), "."),
]
datas += collect_data_files("ttkbootstrap")

hidden = []
hidden += collect_submodules("uvicorn")
hidden += collect_submodules("ttkbootstrap")
hidden += collect_submodules("fastapi")
hidden += [
    "gui.app",
    "server.app",
    "server.frozen_runner",
    "config.settings",
    "multipart",
    "websockets",
    "httptools",
    "watchfiles",
]

a = Analysis(
    [str(root / "gui.py")],
    pathex=[str(root)],
    binaries=[],
    datas=datas,
    hiddenimports=hidden,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "tests"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="ACM出数据",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="ACM出数据",
)
