# Creates .venv, installs dependencies and starts the tray widget.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Test-Path ".venv")) {
    py -3 -m venv .venv
}
.\.venv\Scripts\python.exe -m pip install --disable-pip-version-check -q -r requirements.txt

Start-Process -FilePath ".\.venv\Scripts\pythonw.exe" -ArgumentList "`"$PSScriptRoot\main.pyw`""
Write-Host "Battery Tray started. Right-click the tray icon -> 'Run with Windows' to enable autostart."
