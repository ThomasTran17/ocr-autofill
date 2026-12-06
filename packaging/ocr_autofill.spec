# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the OCR Autofill desktop app (one-dir build)."""

from pathlib import Path

from PyInstaller.utils.hooks import collect_all

project_root = Path(SPECPATH).resolve().parent

datas = []
binaries = []
hiddenimports = []

# RapidOCR ships ONNX models + config files inside the package.
for package in ("rapidocr_onnxruntime", "onnxruntime"):
    package_datas, package_binaries, package_hidden = collect_all(package)
    datas += package_datas
    binaries += package_binaries
    hiddenimports += package_hidden

# Playwright's Node driver is package data; browsers are installed separately.
for package in ("playwright",):
    package_datas, package_binaries, package_hidden = collect_all(package)
    datas += package_datas
    binaries += package_binaries
    hiddenimports += package_hidden

datas.append((str(project_root / "configs" / "config.example.json"), "configs"))
# Handwriting prompts are user-editable; ship them next to the app.
datas.append(
    (
        str(project_root / "parser" / "handwriting" / "prompts"),
        "parser/handwriting/prompts",
    )
)

# Optional local handwriting backend.  The app also works through raw HTTP when
# this package is absent, so a missing package must not break the build.
try:
    ollama_datas, ollama_binaries, ollama_hidden = collect_all("ollama")
except Exception:  # noqa: BLE001 - optional dependency
    pass
else:
    datas += ollama_datas
    binaries += ollama_binaries
    hiddenimports += ollama_hidden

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
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="OCR-Autofill",
)
