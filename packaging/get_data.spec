# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 规格：onedir CLI，再交给 Inno Setup 打成安装包。"""
from pathlib import Path
import json
import sys

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

root = Path(SPECPATH).resolve().parent
sys.path.insert(0, str(root))
from knowledge.few_shots_rag import _init_template_corpus

# Existing data/ files may contain local task history from older releases.
seed = Path(workpath) / "template-seed" / "few_shots_rag_corpus.json"
seed.parent.mkdir(parents=True, exist_ok=True)
seed.write_text(json.dumps(_init_template_corpus(distribution=True), ensure_ascii=False), encoding="utf-8")

datas = [
    (str(root / "sandbox"), "sandbox"),
    (str(seed), "data"),
    (str(root / ".env.example"), "."),
    (str(root / "packaging" / "使用说明.txt"), "."),
]
datas += collect_data_files("knowledge", includes=["guides/*.md"])
datas += copy_metadata("opentelemetry-api")
datas += copy_metadata("opentelemetry-sdk")

hidden = []
hidden += collect_submodules("uvicorn")
hidden += collect_submodules("fastapi")
hidden += [
    "server.app",
    "server.frozen_runner",
    "config.settings",
    "multipart",
    "websockets",
    "httptools",
    "watchfiles",
    "opentelemetry.context.contextvars_context",
]

a = Analysis(
    [str(root / "main.py")],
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
    console=True,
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
