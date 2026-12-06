# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the OCR Autofill desktop app (one-dir build)."""

from pathlib import Path

from PyInstaller.utils.hooks import collect_all

project_root = Path(SPECPATH).resolve().parent

datas, binaries, hiddenimports = [], [], []
for package in ("rapidocr_onnxruntime", "onnxruntime", "playwright"):
    pkg_datas, pkg_binaries, pkg_hidden = collect_all(package)
    datas += pkg_datas
    binaries += pkg_binaries
    hiddenimports += pkg_hidden

datas.append((str(project_root / "configs" / "config.example.json"), "configs"))
datas.append((str(project_root / "parser" / "handwriting" / "prompts"), "parser/handwriting/prompts"))

a = Analysis(
    [str(project_root / "app" / "main.py")],
    pathex=[str(project_root)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="OCR-Autofill",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="OCR-Autofill")
