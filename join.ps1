# Joins this PC to the hub. Not started by hand: invite.ps1 on the hub prints one line that downloads, checks and runs it.
# Needs no administrator rights. Nothing installed is touched before the hub has accepted this PC. ASCII only (PowerShell 5.1).
param([string]$Hub, [string]$Code, [int]$Port = 8132, [string]$Dir = "$env:USERPROFILE\ai-hub")
$ZipHash = '__ZIP_SHA256__'  # filled in by the hub
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$env:PYTHONUTF8 = '1'  # a user name with accents must not crash pip when its output is captured

function Step([string]$Text) { Write-Host "==> $Text" -ForegroundColor Cyan }
function Stop-Join([string]$Text) { Write-Host "STOPPED: $Text" -ForegroundColor Red; exit 1 }
trap { Stop-Join "$_ (paste the line again; if the code is used up, make a new line with invite.ps1)" }

function Find-Python {
    $probe = 'import sys; sys.exit(sys.version_info < (3, 11))'  # answers by exit code only: a printed path breaks on accents
    $list = @(Get-Command python -All -ErrorAction SilentlyContinue | ForEach-Object Source) +
            @(Get-ItemProperty HKCU:\Software\Python\PythonCore\*\InstallPath, HKLM:\Software\Python\PythonCore\*\InstallPath -ErrorAction SilentlyContinue | ForEach-Object ExecutablePath)
    foreach ($p in $list) {
        if ($p) { try { & $p -I -c $probe 2>$null; if ($LASTEXITCODE -eq 0) { return $p } } catch { } }  # the Store stub ends up here
    }
}
function Get-Worker {  # the workers running from this folder
    Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.ExecutablePath -eq $py -and $_.CommandLine -match 'hub\.worker' }
}
function Test-Venv {  # an interrupted creation leaves a python.exe without pip
    if (Test-Path -LiteralPath $py) { try { & $py -c 'import pip' 2>$null; return $LASTEXITCODE -eq 0 } catch { } }
    return $false
}

# ---- is this the right PC, window and folder?
if ($Hub -notmatch '^[\w.-]+$' -or $Code -notmatch '^\d{8}$') { Stop-Join 'paste the whole line that invite.ps1 printed' }
if (Test-Path -LiteralPath "$env:USERPROFILE\.nats-lan\hub-key.pem") { Stop-Join 'this PC is the hub itself' }
if (Test-Path -LiteralPath "$Dir\.git") { Stop-Join "$Dir is a git folder: update it with git" }
if (Test-Path -LiteralPath $Dir) {
    $other = Get-ChildItem -LiteralPath $Dir -Force | Where-Object Name -notmatch '^(_new|\.venv|_backup-.*)$'
    # a swap that was cut short leaves no hub\core.py, only the backup: pasting the line again must go on from there
    if ($other -and -not (Test-Path -LiteralPath "$Dir\hub\core.py") -and -not (Test-Path -Path "$([WildcardPattern]::Escape($Dir))\_backup-*")) { Stop-Join "$Dir has other files in it and is not an ai-hub folder" }
}
foreach ($scope in 'User', 'Machine', 'Process') {
    if ([Environment]::GetEnvironmentVariable('AI_HUB_URL', $scope)) {
        Stop-Join "AI_HUB_URL is set ($scope) and would win over the pairing. Remove it, open a new window and paste the line again:`n  [Environment]::SetEnvironmentVariable('AI_HUB_URL', `$null, '$scope')"
    }
}
$me = [Security.Principal.WindowsIdentity]::GetCurrent()
$signedIn = (Get-CimInstance Win32_ComputerSystem).UserName
if ($signedIn -and $signedIn -ne $me.Name -and ([Security.Principal.WindowsPrincipal]$me).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Stop-Join "this administrator window belongs to $($me.Name), but $signedIn uses this PC: open a normal window and paste the line again"
}

# ---- code, Python, libraries: all beside what is installed
Step 'getting the code from the hub'
$bytes = [byte[]](New-Object Net.WebClient).DownloadData("http://${Hub}:$Port/ai-hub.zip")
if ((Get-FileHash -InputStream (New-Object IO.MemoryStream(, $bytes))).Hash -ne $ZipHash) { Stop-Join 'wrong file from the hub: nothing was changed' }
$new = "$Dir\_new"
if (Test-Path -LiteralPath $new) { Remove-Item -LiteralPath $new -Recurse -Force }
[void][IO.Directory]::CreateDirectory($new)
Add-Type -AssemblyName System.IO.Compression, System.IO.Compression.FileSystem
[IO.Compression.ZipFileExtensions]::ExtractToDirectory((New-Object IO.Compression.ZipArchive((New-Object IO.MemoryStream(, $bytes)))), $new)
Set-Location -LiteralPath $new  # Python also imports from the current folder

$py = "$Dir\.venv\Scripts\python.exe"
if (-not (Test-Venv)) {
    $base = Find-Python
    if (-not $base) {
        $byHand = 'install Python 3.13 from https://www.python.org/downloads/ and paste the line again'
        if (-not (Get-Command winget -ErrorAction SilentlyContinue)) { Stop-Join $byHand }
        Step 'installing Python 3.13 for this user'
        winget install -e --id Python.Python.3.13 --scope user --source winget --silent --accept-package-agreements --accept-source-agreements --disable-interactivity
        $base = Find-Python  # through the registry: PATH in this window is still the old one
        if (-not $base) { Stop-Join $byHand }
    }
    Step 'making the Python environment'
    & $base -m venv "$Dir\.venv"
    if (-not (Test-Venv)) { Stop-Join "could not make $Dir\.venv with $base" }
}
Step 'installing the libraries'
& $py -m pip install -q --disable-pip-version-check -r requirements.txt
if ($LASTEXITCODE) { Stop-Join 'the libraries could not be installed (internet is needed the first time). Paste the line again' }

Step 'pairing with the hub'
& $py -m hub pair --host $Hub --port $Port --code $Code
if ($LASTEXITCODE) { Stop-Join 'the hub did not accept this PC. Installed code and workers were not touched. Make a new line with invite.ps1' }

# ---- from here on the hub knows this PC: swap the code, restart the workers
$tasks = @(Get-ScheduledTask -ErrorAction SilentlyContinue | Where-Object {
    $run = "$($_.Actions.Execute) $($_.Actions.Arguments) $($_.Actions.WorkingDirectory)\"
    $run.IndexOf("$Dir\", [StringComparison]::OrdinalIgnoreCase) -ge 0 -and $run -match 'hub\.worker|run-worker\.ps1' })
$machine = if ("$($tasks.Actions.Arguments)" -match '-machine\s+"?([^\s"]+)') { $Matches[1] } else { $env:COMPUTERNAME }
$until = (Get-Date).AddMinutes(2)  # a job that is cut off comes back only after an hour
while ($tasks -and (Get-Date) -lt $until -and ((& $py -m hub list) -match "^$([regex]::Escape($machine))\s+\S+\s+busy\s")) {
    Step 'a model on this PC is working on a job: waiting for it (2 minutes at most)'
    Start-Sleep 5
}

Step 'installing the code'
Set-Location -LiteralPath $Dir
$bak = "$Dir\_backup-$(Get-Date -Format yyyyMMdd-HHmmss)"
# adapters written on this PC, and their files, are not in the package: in before the swap, so a cut-short one has them
if (Test-Path -LiteralPath "$Dir\adapters") {
    Get-ChildItem -LiteralPath "$Dir\adapters" -Force | Where-Object { $_.Name -ne '__pycache__' -and -not (Test-Path -LiteralPath "$new\adapters\$($_.Name)") } |
        ForEach-Object { Copy-Item -LiteralPath $_.FullName "$new\adapters" -Recurse }
}
foreach ($x in Get-ChildItem -LiteralPath $new) {
    if (Test-Path -LiteralPath "$Dir\$($x.Name)") {
        if (-not (Test-Path -LiteralPath $bak)) {
            [void][IO.Directory]::CreateDirectory($bak)
            Write-Host "the code from before goes to $bak"  # said now: a later step may stop
        }
        Move-Item -LiteralPath "$Dir\$($x.Name)" $bak  # moved, not overwritten: no module of the old version stays behind
    }
    Move-Item -LiteralPath $x.FullName $Dir
}
Remove-Item -LiteralPath $new -Recurse -Force

if ($tasks) {
    Step 'restarting the workers'
    # Windows can refuse this in a normal window. Ending the worker needs no such right.
    # -ErrorAction Stop: these commands are module functions and do not see this script's $ErrorActionPreference.
    foreach ($t in $tasks) { try { Stop-ScheduledTask -InputObject $t -ErrorAction Stop } catch { } }
    Get-Worker | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Start-Sleep 2
    foreach ($t in $tasks) {
        # Running: run-loop.ps1 starts it again. Disabled: someone turned it off on purpose.
        if ((Get-ScheduledTask -TaskName $t.TaskName -TaskPath $t.TaskPath).State -in 'Running', 'Disabled') { continue }
        try { Start-ScheduledTask -InputObject $t -ErrorAction Stop }
        catch {  # until the next sign-in, when the task runs by itself
            $a = $t.Actions[0]
            $p = @{ FilePath = [Environment]::ExpandEnvironmentVariables($a.Execute.Trim('"')); WindowStyle = 'Hidden' }
            if ($a.Arguments) { $p.ArgumentList = $a.Arguments }
            if ($a.WorkingDirectory) { $p.WorkingDirectory = $a.WorkingDirectory }
            Start-Process @p
        }
    }
}
elseif (Get-Worker) {  # run by hand: a task beside it would put two workers on one GPU
    Write-Host 'a worker started by hand is still running the old code: close its window and paste the line again'
}
elseif ($models = & $py -c 'from hub import worker; print(*worker.installed())') {
    Step "starting a worker for: $models"
    $action = New-ScheduledTaskAction -Execute powershell.exe -WorkingDirectory $Dir -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$Dir\run-worker.ps1`" -Adapters auto"
    $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit 0 -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 5 -RestartInterval (New-TimeSpan -Minutes 1)
    [void](Register-ScheduledTask AIHub-Worker -Force -Action $action -Settings $settings -Trigger (New-ScheduledTaskTrigger -AtLogOn -User $me.Name) -ErrorAction Stop)
    Start-ScheduledTask AIHub-Worker -ErrorAction Stop
}

Step 'checking'
if ($tasks -or $models) { & $py -m hub check --machine $machine } else { & $py -m hub check }
if ($LASTEXITCODE) { Stop-Join "this PC is paired, but see the problem above. To check again:`n  cd `"$Dir`"`n  .\.venv\Scripts\python -m hub check" }
$key = "$env:USERPROFILE\.nats-lan\router-key.txt"
if (Test-Path -LiteralPath $key) { Write-Host "API key: in $key" } else { Write-Host 'API key: not handed over. Ask the owner of the hub (invite.ps1 -GiveApiKey hands it over)' }
Write-Host 'This PC has joined the hub.' -ForegroundColor Green
exit 0
