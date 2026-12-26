# Without -Adapters: the list in worker.json, else every installed model; the worker then runs even with none.
param([string]$Machine = $env:COMPUTERNAME, [string[]]$Adapters)
$more = if ($Adapters) { "--adapters", ($Adapters -join ",") }
Set-Location $PSScriptRoot
& "$PSScriptRoot\run-loop.ps1" { & .\.venv\Scripts\python -m hub.worker --machine $Machine @more }
