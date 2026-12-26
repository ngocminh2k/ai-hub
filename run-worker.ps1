param([string]$Machine = $env:COMPUTERNAME, [string[]]$Adapters = "d3")
Set-Location $PSScriptRoot
& "$PSScriptRoot\run-loop.ps1" { & .\.venv\Scripts\python -m hub.worker --machine $Machine --adapters ($Adapters -join ",") }
