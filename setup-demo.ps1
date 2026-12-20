$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

if (-not (Test-Path '.\.venv\Scripts\python.exe')) {
    & py -3.12 -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw 'Python 3.12 is required. Install it and reopen PowerShell.' }
}
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (Test-Path '.\wheels' -PathType Container) {
    & $python -m pip install --no-index --find-links .\wheels -r requirements-lock.txt
} else {
    & $python -m pip install -r requirements-lock.txt
}
if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed. Check internet access.' }
& $python scripts/setup_demo.py @args
if ($LASTEXITCODE -ne 0) { throw 'Demo setup failed. See the message above.' }
