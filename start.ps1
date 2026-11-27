# Starts Trident Organism and opens its dashboard as its owner (runner.py open:
# a single-use address that gives this browser the owner key), then keeps it alive.
# After a start the dashboard opens only when no page of it is open already
# (open --if-none); when the organism already runs, a new window always opens.
# The runner is restarted after every exit except 0 (clean shutdown) and 3
# (owner shut down, or another runner already owns this folder), with a backoff
# of 5 s doubling to at most 300 s, reset after 10 minutes of healthy running.
# A runner whose state\heartbeat is older than watchdog_stale_minutes is hung:
# this script ends that one process it started (never by name) and restarts it.
# Every restart is logged to logs\start.log. Every path is quoted: the project
# may live under a folder with spaces.
# Dot-source this file to get the functions without starting anything.

$ErrorActionPreference = 'Stop'

function Get-RestartDelay {
    param([int]$ExitCode, [double]$RanSeconds, [double]$PreviousDelay)
    if ($ExitCode -eq 0 -or $ExitCode -eq 3) { return -1 }
    if ($RanSeconds -ge 600 -or $PreviousDelay -le 0) { return 5 }
    return [Math]::Min(300, $PreviousDelay * 2)
}

function Write-StartLog {
    param([string]$LogFile, [string]$Text)
    $folder = Split-Path -Parent $LogFile
    if ($folder) { New-Item -ItemType Directory -Force -Path $folder | Out-Null }
    Add-Content -LiteralPath $LogFile -Value ('{0} {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Text)
}

function Test-HeartbeatStale {
    param([string]$HeartbeatFile, [datetime]$Since, [double]$StaleMinutes)
    $last = $Since
    if (Test-Path -LiteralPath $HeartbeatFile) {
        $touched = (Get-Item -LiteralPath $HeartbeatFile).LastWriteTime
        if ($touched -gt $last) { $last = $touched }
    }
    return ((Get-Date) - $last).TotalMinutes -gt $StaleMinutes
}

function Wait-Child {
    # Waits for the child to exit. Returns its exit code, or -1 after ending it for a stale heartbeat.
    param($Process, [string]$HeartbeatFile, [scriptblock]$StaleMinutes, [int]$PollMilliseconds, [string]$LogFile, [datetime]$Started)
    while (-not $Process.WaitForExit($PollMilliseconds)) {
        $minutes = [double](& $StaleMinutes)
        if (Test-HeartbeatStale -HeartbeatFile $HeartbeatFile -Since $Started -StaleMinutes $minutes) {
            Write-StartLog $LogFile ("runner pid {0} is hung: heartbeat older than {1} minutes; ending that process" -f $Process.Id, $minutes)
            $Process.Kill()
            $Process.WaitForExit()
            return -1
        }
    }
    return $Process.ExitCode
}

function Invoke-Supervisor {
    # Starts the child with StartChild (a script block returning a started Process), restarts it per
    # Get-RestartDelay, and returns the exit code that ended the loop.
    param([scriptblock]$StartChild, [scriptblock]$Sleep, [string]$LogFile, [string]$HeartbeatFile,
          [scriptblock]$StaleMinutes, [int]$PollMilliseconds = 30000, [scriptblock]$OnFirstStart = {})
    $delay = 0
    $first = $true
    while ($true) {
        $started = Get-Date
        $process = & $StartChild
        $null = $process.Handle  # holding the handle keeps ExitCode readable after the process ends
        if ($first) { & $OnFirstStart; $first = $false }
        $code = Wait-Child -Process $process -HeartbeatFile $HeartbeatFile -StaleMinutes $StaleMinutes `
            -PollMilliseconds $PollMilliseconds -LogFile $LogFile -Started $started
        $ran = ((Get-Date) - $started).TotalSeconds
        $delay = Get-RestartDelay -ExitCode $code -RanSeconds $ran -PreviousDelay $delay
        if ($delay -lt 0) {
            Write-StartLog $LogFile ("runner ended with exit code {0}; not restarting" -f $code)
            return $code
        }
        Write-StartLog $LogFile ("runner ended with exit code {0} after {1:N0} s; restarting in {2} s" -f $code, $ran, $delay)
        & $Sleep $delay
    }
}

function Get-OwnerOption {
    # The owner's whole-number value for Name in state\options.json when it lies within Minimum..Maximum,
    # else Default (no file, an unreadable file, a missing, non-numeric or out-of-range value).
    param([string]$Root, [string]$Name, $Default, [long]$Minimum, [long]$Maximum)
    $options = Join-Path $Root 'state\options.json'
    if (-not (Test-Path -LiteralPath $options)) { return $Default }
    try {
        $owner = (Get-Content -Raw -LiteralPath $options | ConvertFrom-Json).$Name
    } catch {
        return $Default
    }
    if (($owner -is [int] -or $owner -is [long]) -and $owner -ge $Minimum -and $owner -le $Maximum) { return $owner }
    return $Default
}

function Get-StaleMinutes {
    param([string]$Root, $Config)
    return Get-OwnerOption -Root $Root -Name 'watchdog_stale_minutes' -Default $Config.wake.watchdog_stale_minutes -Minimum 5 -Maximum 120
}

function Open-Dashboard {
    # runner.py open: the dashboard in the default browser as its owner. -IfNone (after a start) opens nothing
    # while a page of this run's dashboard is open already: that page waits through the restart by itself.
    param([string]$Python, [string]$Runner, [string]$Root, [switch]$IfNone)
    $arguments = @("`"$Runner`"", 'open')
    if ($IfNone) { $arguments += '--if-none' }
    Start-Process -FilePath $Python -ArgumentList $arguments -WorkingDirectory $Root -WindowStyle Hidden
}

function Test-RunnerRunning {
    # True when runner.py status says a runner already owns this folder (a second click on the Desktop icon).
    param([string]$Python, [string]$Runner)
    try {
        return [bool]((& $Python $Runner status | Out-String | ConvertFrom-Json).running)
    } catch {
        return $false
    }
}

if ($MyInvocation.InvocationName -eq '.') { return }

$root = $PSScriptRoot
$runner = Join-Path $root 'core\runner.py'
$config = Get-Content -Raw -LiteralPath (Join-Path $root 'core\config.json') | ConvertFrom-Json

$python = $config.external.python_exe
if (-not $python -or -not (Test-Path -LiteralPath $python)) {
    $found = Get-Command python -ErrorAction SilentlyContinue
    if (-not $found) { throw 'Python 3.14 was not found. Set external.python_exe in core\config.json.' }
    $python = $found.Source
}

# Already running: the owner clicked for a window, so open one and leave the running organism alone.
if (Test-RunnerRunning -Python $python -Runner $runner) { Open-Dashboard -Python $python -Runner $runner -Root $root; return }

$startChild = { Start-Process -FilePath $python -ArgumentList @("`"$runner`"", 'run') -WorkingDirectory $root -WindowStyle Hidden -PassThru }
$openDashboard = { Start-Sleep -Seconds 3; Open-Dashboard -Python $python -Runner $runner -Root $root -IfNone }
$null = Invoke-Supervisor -StartChild $startChild -Sleep { param($seconds) Start-Sleep -Seconds $seconds } `
    -LogFile (Join-Path $root 'logs\start.log') -HeartbeatFile (Join-Path $root 'state\heartbeat') `
    -StaleMinutes { Get-StaleMinutes -Root $root -Config $config } -OnFirstStart $openDashboard
