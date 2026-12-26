# On the new machine: join this hub with the code shown by invite.ps1.  -HubHost <ip> when the name is not found.
param([string]$HubHost)
$ErrorActionPreference = 'Stop'  # a missing python must not end in "Now run"
Set-Location $PSScriptRoot
if (-not (Test-Path .venv\Scripts\python.exe)) {
    try { python -m venv .venv } catch { }  # no python at all: say it in words, below
    if ($LASTEXITCODE -or -not (Test-Path .venv\Scripts\python.exe)) { Write-Host "could not create .venv: is Python installed?"; exit 1 }
}
$ErrorActionPreference = 'Continue'  # exit codes decide now: a pip notice on a redirected stderr must not stop it
& .\.venv\Scripts\python -m pip install -q --disable-pip-version-check -r requirements.txt
if ($LASTEXITCODE) { Write-Host "could not install the libraries (internet needed the first time)"; exit 1 }
$hubArgs = @()
if ($HubHost) { $hubArgs = "--host", $HubHost }
& .\.venv\Scripts\python -m hub pair @hubArgs
if (-not $LASTEXITCODE) { Write-Host "Now run: .\run-worker.ps1 -Adapters <name>" }
exit $LASTEXITCODE
