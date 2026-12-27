# Test double for the ScheduledTasks module, put into the packed join.ps1. A module, like the real one: its
# functions do not see the script's $ErrorActionPreference. SIM_TASKS: the tasks (JSON), SIM_LOG: the calls,
# SIM_MODE 'normal': every change is refused with a non-terminating error. SIM_DENY: the same for switching one task on
# or off. SIM_NOSTART: a task that will not start.
$null = New-Module -Name FakeTasks -ScriptBlock {
  $all = Get-Content -LiteralPath $env:SIM_TASKS -Raw | ConvertFrom-Json
  # the folder too: a second test run on this PC has tasks with the same marks
  function Proc($t) { Get-CimInstance Win32_Process -Filter "Name='cmd.exe' OR Name='powershell.exe'" | Where-Object { $_.CommandLine -and $_.CommandLine.Contains($t.Mark) -and $_.CommandLine.Contains($t.Dir) } }
  function Save { ConvertTo-Json -InputObject @($all) | Set-Content -LiteralPath $env:SIM_TASKS -Encoding UTF8 }  # the next script finds it
  function Switch-It($verb, $name, $off) {
    Add-Content -LiteralPath $env:SIM_LOG "$verb $name" -Encoding UTF8
    if ($env:SIM_MODE -eq 'normal' -or $env:SIM_DENY -eq $name) { Write-Error 'Access is denied.'; return }
    $all | Where-Object Name -eq $name | ForEach-Object { $_ | Add-Member -Force Disabled $off }
    Save }
  function Disable-ScheduledTask { [CmdletBinding()] param($TaskName, $TaskPath) Switch-It Disable $TaskName $true }
  function Enable-ScheduledTask { [CmdletBinding()] param($TaskName, $TaskPath) Switch-It Enable $TaskName $false }
  function Get-ScheduledTask { [CmdletBinding()] param($TaskName, $TaskPath)
    foreach ($t in $all) { if (-not $TaskName -or $t.Name -eq $TaskName) {
      [pscustomobject]@{ TaskName = $t.Name; TaskPath = '\'; State = $(if ($t.Disabled) { 'Disabled' } elseif (Proc $t) { 'Running' } else { 'Ready' })
        Actions = @([pscustomobject]@{ Execute = $t.Exe; Arguments = $t.Args; WorkingDirectory = $t.Dir }) } } } }
  function Stop-ScheduledTask { [CmdletBinding()] param($InputObject, $TaskName, $TaskPath)
    if ($TaskName) { $InputObject = [pscustomobject]@{ TaskName = $TaskName } }
    Add-Content -LiteralPath $env:SIM_LOG "Stop $($InputObject.TaskName)"
    if ($env:SIM_MODE -eq 'normal') { Write-Error 'Access is denied.'; return }
    $t = $all | Where-Object Name -eq $InputObject.TaskName
    Proc $t | ForEach-Object { Stop-Process -Id $_.ProcessId -Force } }
  function Start-ScheduledTask { [CmdletBinding()] param([Parameter(Position=0)]$TaskName, $InputObject, $TaskPath)
    $n = if ($InputObject) { $InputObject.TaskName } else { $TaskName }
    Add-Content -LiteralPath $env:SIM_LOG "Start $n"
    if ($env:SIM_MODE -eq 'normal') { Write-Error 'Access is denied.'; return }
    $t = $all | Where-Object Name -eq $n
    if ($t -and $env:SIM_NOSTART -ne $n) { Start-Process -FilePath $t.Exe -ArgumentList $t.Args -WorkingDirectory $t.Dir -WindowStyle Hidden } }
  function Register-ScheduledTask { [CmdletBinding()] param([Parameter(Position=0)]$TaskName, [switch]$Force, $Action, $Settings, $Trigger)
    Add-Content -LiteralPath $env:SIM_LOG "Register $TaskName"
    $script:all = @($all) + [pscustomobject]@{ Name = $TaskName; Exe = $Action.Exe; Args = $Action.Args; Dir = $Action.Dir; Mark = 'run-worker.ps1' }
    ConvertTo-Json -InputObject @($all) | Set-Content -LiteralPath $env:SIM_TASKS -Encoding UTF8 }  # the next paste finds it
  function New-ScheduledTaskAction { [CmdletBinding()] param($Execute, $WorkingDirectory, $Argument) Add-Content -LiteralPath $env:SIM_LOG "Action $Execute $Argument"
    [pscustomobject]@{ Exe = $Execute; Args = $Argument; Dir = $WorkingDirectory } }
  function New-ScheduledTaskSettingsSet { [CmdletBinding()] param($ExecutionTimeLimit, [switch]$AllowStartIfOnBatteries, [switch]$DontStopIfGoingOnBatteries, $RestartCount, $RestartInterval) }
  function New-ScheduledTaskTrigger { [CmdletBinding()] param([switch]$AtLogOn, $User) }
} | Import-Module -Global -Force -PassThru
foreach ($c in 'Get','Stop','Start','Register','Enable','Disable') { if ((Get-Command "$c-ScheduledTask").ModuleName -ne 'FakeTasks') { "STUB MISSING $c"; exit 99 } }
