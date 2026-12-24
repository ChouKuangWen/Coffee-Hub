param(
    [Parameter(Mandatory=$true)][ValidatePattern('^[a-z0-9_-]{1,80}$')][string]$JobId,
    [string]$ScheduledAt,
    [Parameter(Mandatory=$true)][string]$Python,
    [switch]$Apply,
    [switch]$CheckMissed,
    [switch]$ManualAdminSession
)
$ErrorActionPreference = 'Stop'
try {
    $entry = Join-Path $PSScriptRoot 'host_jobs.py'
    $arguments = @('-B', $entry, $JobId)
    if ($ScheduledAt) { $arguments += @('--scheduled-at', $ScheduledAt) }
    if ($Apply) { $arguments += '--apply' }
    if ($CheckMissed) { $arguments += '--check-missed' }
    if ($ManualAdminSession) { $arguments += '--manual-admin-session' }
    & $Python @arguments
    exit $LASTEXITCODE
} catch {
    Write-Output '{"status":"BLOCKED","error_code":"HOST_LAUNCH_FAILED","alert":true}'
    exit 2
}
