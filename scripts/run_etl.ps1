<#
.SYNOPSIS
    Unattended ETL run: starts the SQL Server container if needed, waits until it is healthy, runs src.etl.run.
.DESCRIPTION
    Called by the scheduled task (scripts/register_etl_task.ps1), but can also be started by hand:
        powershell -File scripts\run_etl.ps1
    Its own messages go to logs\scheduler.log, those of the ETL to logs\etl_YYYY-MM.log.
    Exit code: the one of src.etl.run (0 success, 1 failed, 3 another run is active), or 4 = database not available.
    Compatible with Windows PowerShell 5.1.
#>
[CmdletBinding()]
param(
    [string]$Source = 'data\tmp_full_clean',            # directory with the source files, relative to the repository
    [ValidateSet('incremental', 'full')]
    [string]$Mode = 'incremental',
    [string]$Cutoff = '',                               # YYYY-MM-DD; empty = period.cutoff_date of config/parameters.yml
    [string]$Database = '',                             # empty = MSSQL_DATABASE of .env
    [string]$Container = 'hr-payroll-sqlserver',
    [int]$WaitSeconds = 600,                            # after logon Docker Desktop itself needs a few minutes
    [int]$PollSeconds = 5,
    [string]$Python = ''                                # empty = the virtual environment of the repository
)

# Not 'Stop': Windows PowerShell 5.1 would turn every line docker writes to stderr into a terminating error.
$ErrorActionPreference = 'Continue'
$ExitDatabaseUnavailable = 4

$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root                         # python -m src... needs the repository as current directory
$logDir = Join-Path $root 'logs'
if (-not (Test-Path -LiteralPath $logDir)) { New-Item -ItemType Directory -Path $logDir | Out-Null }
$logFile = Join-Path $logDir 'scheduler.log'

function Write-Log([string]$Message) {
    $line = '{0:yyyy-MM-dd HH:mm:ss} {1} {2}' -f (Get-Date), $PID, $Message
    Write-Output $line
    Add-Content -LiteralPath $logFile -Value $line -Encoding UTF8
}

function Get-ContainerHealth {
    # Empty when Docker is not running yet or the container does not exist.
    $status = & docker inspect --format '{{.State.Status}}/{{.State.Health.Status}}' $Container 2>$null
    if ($LASTEXITCODE -ne 0) { return '' }
    return "$status".Trim()
}

function Wait-Database {
    $deadline = (Get-Date).AddSeconds($WaitSeconds)
    $started = $false
    do {
        $health = Get-ContainerHealth
        if ($health -eq 'running/healthy') { return $true }
        # Only an existing, stopped container is started. Creating one is part of the installation.
        if ($health -and -not $health.StartsWith('running') -and -not $started) {
            Write-Log "container $Container is $health, starting it"
            & docker start $Container 2>$null | Out-Null
            $started = ($LASTEXITCODE -eq 0)
        }
        Start-Sleep -Seconds $PollSeconds
    } while ((Get-Date) -lt $deadline)
    Write-Log "FAILED: $Container not healthy after $WaitSeconds s (last state: '$health'; empty = Docker is not running or the container does not exist)"
    return $false
}

if (-not $Python) { $Python = Join-Path $root '.venv\Scripts\python.exe' }
if (-not (Get-Command $Python -ErrorAction SilentlyContinue)) {
    Write-Log "FAILED: Python not found: $Python"
    exit 1
}
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    Write-Log 'FAILED: docker not found in PATH'
    exit $ExitDatabaseUnavailable
}

Write-Log "started: mode $Mode, source $Source"
# The last output is the result; earlier ones are log lines, which are passed on to the console.
$output = @(Wait-Database)
$output | Select-Object -SkipLast 1
if (-not $output[-1]) { exit $ExitDatabaseUnavailable }

$arguments = @('-m', 'src.etl.run', '--mode', $Mode, '--source', $Source)
if ($Cutoff) { $arguments += @('--cutoff', $Cutoff) }
if ($Database) { $arguments += @('--database', $Database) }
& $Python $arguments
$code = $LASTEXITCODE
Write-Log "finished: exit code $code"
exit $code
