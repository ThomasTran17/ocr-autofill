# Build bản portable Windows bằng PyInstaller (chạy trên Windows).
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)

$Python = if (Test-Path ".venv\Scripts\python.exe") {
    ".venv\Scripts\python.exe"
} elseif ($env:PYTHON) {
    $env:PYTHON
} else {
    "python"
}

& $Python -c "import PyInstaller" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Error "Thiếu PyInstaller. Cài bằng: $Python -m pip install -e '.[dev]'"
    exit 1
}

& $Python -m PyInstaller --noconfirm --clean packaging/ocr_autofill.spec
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host ""
Write-Host "Build xong: dist\OCR-Autofill\"
Write-Host "Trước khi dùng autofill, cài Chromium cho Playwright:"
Write-Host "  .venv\Scripts\playwright.exe install chromium"
