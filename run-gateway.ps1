Set-Location $PSScriptRoot
# Router (D3, 9router, muse-studio). Rollback: run gateway\d3_gateway.py instead of router.py.
# LAN: other PCs call http://ai-hub.local:8131 (the firewall rule limits it to the local subnet)
$env:AI_GATEWAY_HOST = "0.0.0.0"
$keyFile = $env:AI_ROUTER_KEY_FILE
$hubDir = if ($env:AI_HUB_DIR) { $env:AI_HUB_DIR } else { "$env:USERPROFILE\.nats-lan" }
if (-not $keyFile) { $keyFile = "$hubDir\router-key.txt" }
& "$PSScriptRoot\run-loop.ps1" {
    # The router refuses to start without its key; that must not take the live /v1/systemone down with it.
    if ([string]::IsNullOrWhiteSpace((Get-Content -LiteralPath $keyFile -Raw -ErrorAction SilentlyContinue))) {
        Write-Host "no router key in ${keyFile}: serving D3 only. Create the key and restart this task."
        & .\.venv\Scripts\python gateway\d3_gateway.py
    } else {
        & .\.venv\Scripts\python gateway\router.py
    }
}
