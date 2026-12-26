# Run a command, and run it again after it exits (cleanly or not).
param([Parameter(Mandatory)][scriptblock]$Run, [int]$Delay = 10)
# Stopping a scheduled task ends only this PowerShell. The job makes Windows end everything started here with it:
# a Python left behind would keep the port and go on answering in place of the new one.
$job = Add-Type -PassThru -Namespace Hub -Name Job -MemberDefinition @'
[DllImport("kernel32.dll")] public static extern IntPtr CreateJobObject(IntPtr security, string name);
[DllImport("kernel32.dll")] public static extern bool SetInformationJobObject(IntPtr job, int kind, byte[] info, int size);
[DllImport("kernel32.dll")] public static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);
'@
$limits = New-Object byte[] 144  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
$limits[17] = 0x20               # LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE (0x2000)
$handle = $job::CreateJobObject([IntPtr]::Zero, $null)
if (-not ($job::SetInformationJobObject($handle, 9, $limits, 144) -and
          $job::AssignProcessToJobObject($handle, [Diagnostics.Process]::GetCurrentProcess().Handle))) {
    Write-Host "warning: stopping this task will leave its Python running"
}
while ($true) {
    & $Run
    Write-Host "exited with code $LASTEXITCODE, restarting in $Delay s"
    Start-Sleep -Seconds $Delay
}
