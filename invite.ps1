# On the hub machine only: shows the line a new machine pastes to join, and waits for one machine to use it.
# -GiveApiKey: that machine also gets the router key.
param([switch]$GiveApiKey)
Set-Location $PSScriptRoot
$hubArgs = @()
if ($GiveApiKey) { $hubArgs = @("--give-api-key") }
& .\.venv\Scripts\python -m hub invite @hubArgs
exit $LASTEXITCODE
