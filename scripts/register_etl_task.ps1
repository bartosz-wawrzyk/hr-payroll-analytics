<#
.SYNOPSIS
    Registers (or removes) the daily ETL run in Windows Task Scheduler for the current user.
.EXAMPLE
    powershell -File scripts\register_etl_task.ps1 -At 06:30
    powershell -File scripts\register_etl_task.ps1 -Unregister
.DESCRIPTION
    The task runs with normal rights and only while the user is logged on: Docker Desktop needs the logon as well, and
    no Windows password has to be stored. A missed start (computer off or asleep) is made up as soon as possible.
    Daily is safe: without new data a run writes nothing.
#>
[CmdletBinding()]
param(
    [string]$At = '06:30',
    [string]$Source = 'data\tmp_full_clean',
    [string]$Cutoff = '',
    [string]$Database = '',
    [string]$TaskName = 'HR Payroll ETL',
    [switch]$Unregister
)

$ErrorActionPreference = 'Stop'

if ($Unregister) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Output "Removed: $TaskName"
    exit 0
}

$root = Split-Path -Parent $PSScriptRoot
$script = Join-Path $PSScriptRoot 'run_etl.ps1'
$sourcePath = $Source
if (-not [System.IO.Path]::IsPathRooted($Source)) { $sourcePath = Join-Path $root $Source }
if (-not (Test-Path -LiteralPath $sourcePath -PathType Container)) { throw "Source directory not found: $sourcePath" }

# Paths are quoted: the repository path may contain spaces and '&'.
$arguments = "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy RemoteSigned -File `"$script`" -Source `"$sourcePath`""
if ($Cutoff) { $arguments += " -Cutoff $Cutoff" }
if ($Database) { $arguments += " -Database $Database" }

$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$task = @{
    TaskName    = $TaskName
    Description = 'Loads the HR and payroll extract into the data warehouse. Logs: logs\scheduler.log, logs\etl_YYYY-MM.log'
    Action      = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument $arguments -WorkingDirectory $root
    Trigger     = New-ScheduledTaskTrigger -Daily -At $At
    Principal   = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
    Settings    = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew `
        -ExecutionTimeLimit (New-TimeSpan -Hours 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
}
Register-ScheduledTask @task -Force | Out-Null

Write-Output "Registered: $TaskName, daily at $At, user $user"
Write-Output "Source: $sourcePath"
Write-Output "Test it now: Start-ScheduledTask -TaskName '$TaskName'"
