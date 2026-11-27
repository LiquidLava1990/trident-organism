# Asks the runner to shut down cleanly: it exits after the current step.
# It never kills a process. When no runner is running it leaves no SHUTDOWN
# marker behind (a stale marker would end the next start at once).
# Every path is quoted.

$state = Join-Path $PSScriptRoot 'state'
$marker = Join-Path $state 'SHUTDOWN'
$pidFile = Join-Path $state 'runner.pid'

function Test-RunnerAlive {
    # The pid file holds pid and creation time (FILETIME ticks), so a reused pid is never mistaken for the runner.
    param([string]$PidFile)
    if (-not (Test-Path -LiteralPath $PidFile)) { return $false }
    try {
        $recorded = Get-Content -Raw -LiteralPath $PidFile | ConvertFrom-Json
        $process = Get-Process -Id ([int]$recorded.pid) -ErrorAction Stop
        return $process.StartTime.ToFileTimeUtc() -eq [long]$recorded.created
    } catch {
        return $false
    }
}

if (-not (Test-RunnerAlive -PidFile $pidFile)) {
    Remove-Item -LiteralPath $marker -Force -ErrorAction SilentlyContinue
    Write-Output 'No runner is running here, so there is nothing to stop.'
    exit 0
}
New-Item -ItemType Directory -Force -Path $state | Out-Null
Set-Content -LiteralPath $marker -Value 'shutdown requested by stop.ps1'
Write-Output 'Shutdown requested. The runner exits after its current step.'
