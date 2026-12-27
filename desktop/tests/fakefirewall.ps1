# Runs the real firewall.ps1 over a double of the NetSecurity module, so that no rule of this machine is read or
# written. SIM_RULES: the rules, a line each as the registry has them. SIM_ANSWER: a file that may say "declined" (the
# user said no) or "broken" (New-NetFirewallRule fails after the first). SIM_LOG: what was asked for.
param($Script)
Add-Content -LiteralPath $env:SIM_LOG $env:AIHUB_FIREWALL
$answer = if (Test-Path -LiteralPath $env:SIM_ANSWER) { (Get-Content -LiteralPath $env:SIM_ANSWER -Raw).Trim() }
if ($answer -eq 'declined') { exit 1223 }
$env:SIM_BROKEN = $answer -eq 'broken'
$null = New-Module -Name FakeNet -ScriptBlock {
  function Lines { if (Test-Path -LiteralPath $env:SIM_RULES) { @([IO.File]::ReadAllLines($env:SIM_RULES)) } else { @() } }
  function Save($l) { [IO.File]::WriteAllLines($env:SIM_RULES, [string[]]@($l)) }
  function Field($l, $n) { foreach ($p in $l.Split('|')) { if ($p.StartsWith("$n=")) { return $p.Substring($n.Length + 1) } } }
  function Get-NetFirewallApplicationFilter { [CmdletBinding()] param($PolicyStore)
    if ($PolicyStore -ne 'PersistentStore') { throw 'only the rules of this machine can be changed' }
    foreach ($l in Lines) { [pscustomobject]@{ Program = Field $l 'App'; Line = $l } } }
  function Get-NetFirewallRule { [CmdletBinding()] param([Parameter(ValueFromPipeline)]$AssociatedNetFirewallApplicationFilter)
    process { $l = $AssociatedNetFirewallApplicationFilter.Line; if ($l) { [pscustomobject]@{ Line = $l; Group = Field $l 'EmbedCtxt'
      Direction = $(if ((Field $l 'Dir') -eq 'In') { 'Inbound' } else { 'Outbound' }); Action = Field $l 'Action' } } } }
  function Remove-NetFirewallRule { [CmdletBinding()] param([Parameter(ValueFromPipeline)]$InputObject)
    begin { $gone = @() } process { $gone += $InputObject.Line } end { if ($gone) { Save @(Lines | Where-Object { $gone -notcontains $_ }) } } }
  function New-NetFirewallRule { [CmdletBinding()] param($DisplayName, $Group, $Direction, $Action, $Profile, $Program, $Protocol, [string[]]$LocalPort, [string[]]$RemoteAddress)
    if ($env:SIM_BROKEN -eq 'True' -and @(Lines).Count) { Write-Error 'Access is denied.'; return }
    $number = @{ TCP = 6; UDP = 17 }[$Protocol]
    $l = "v2.33|Action=$Action|Active=TRUE|Dir=$(if ($Direction -eq 'Inbound') { 'In' } else { 'Out' })|Protocol=$number|"
    $l += -join ($LocalPort | ForEach-Object { "LPort=$_|" }) + -join ($RemoteAddress | ForEach-Object { "RA4=$_|" })
    Save (@(Lines) + "${l}App=$Program|Name=$DisplayName|EmbedCtxt=$Group|"); $DisplayName }
  Export-ModuleMember -Function *-Net*
} | Import-Module -Global -Force -PassThru
foreach ($c in 'Get-NetFirewallApplicationFilter', 'Get-NetFirewallRule', 'Remove-NetFirewallRule', 'New-NetFirewallRule') {
  if ((Get-Command $c).ModuleName -ne 'FakeNet') { "STUB MISSING $c"; exit 99 } }
& ([scriptblock]::Create([IO.File]::ReadAllText($Script)))
