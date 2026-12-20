$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path $python) -or -not (Test-Path '.env')) {
    throw 'Run setup-demo.ps1 first.'
}
& $python -m flask --app app run --host 127.0.0.1 --port 5000
