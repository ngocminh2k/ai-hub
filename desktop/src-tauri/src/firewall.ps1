# The only thing AI Hub does with administrator rights (design section 13). No double quotes in here: it goes through a
# command line. AIHUB_FIREWALL: add or remove; AIHUB_NATS, AIHUB_PYTHON: the two programs that listen.
# add: no rule may block them (Windows makes such rules when its own question is closed), and three rules let in this
# network and Tailscale. remove: takes away those three and nothing else.
# -ErrorAction each time: functions of a module do not see this script's $ErrorActionPreference
$programs = $env:AIHUB_NATS, $env:AIHUB_PYTHON
function Remove-Ours([bool]$Blocks) {
  Get-NetFirewallApplicationFilter -PolicyStore PersistentStore -ErrorAction Stop |
    Where-Object { $_.Program -and $programs -contains [Environment]::ExpandEnvironmentVariables($_.Program) } |
    Get-NetFirewallRule -ErrorAction Stop |
    Where-Object { $_.Group -eq 'AI Hub' -or ($Blocks -and $_.Direction -eq 'Inbound' -and $_.Action -eq 'Block') } |
    Remove-NetFirewallRule -ErrorAction Stop
}
try {
  if ($env:AIHUB_FIREWALL -eq 'remove') { Remove-Ours $false; exit 0 }
  Remove-Ours $true
  foreach ($r in @(@($env:AIHUB_NATS, 'TCP', @(4222)), @($env:AIHUB_PYTHON, 'TCP', @(8131, 8132)),
      @($env:AIHUB_PYTHON, 'UDP', @(5353)))) {
    # 100.64.0.0/10 is Tailscale: its card has no neighbours, so LocalSubnet leaves the other machines out
    $null = New-NetFirewallRule -DisplayName ('AI Hub (' + $r[1] + ' ' + ($r[2] -join ', ') + ')') -Group 'AI Hub' `
      -Direction Inbound -Action Allow -Profile Any -Program $r[0] -Protocol $r[1] -LocalPort $r[2] `
      -RemoteAddress LocalSubnet, 100.64.0.0/10 -ErrorAction Stop
  }
} catch {
  try { Remove-Ours $false } catch { }
  exit 1
}
