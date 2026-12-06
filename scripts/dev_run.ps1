# Chạy app ở chế độ development (Windows PowerShell).
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)

$Python = if (Test-Path ".venv\Scripts\python.exe") {
    ".venv\Scripts\python.exe"
} elseif ($env:PYTHON) {
    $env:PYTHON
} else {
    "python"
}

& $Python -m app.main @args
