Set-Location $PSScriptRoot
& "$PSScriptRoot\run-loop.ps1" { & .\.venv\Scripts\python -m hub.registry }
