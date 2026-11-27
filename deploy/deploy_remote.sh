#!/usr/bin/env bash
# Deploys the committed project to the organism's machine and runs the setup
# steps there. The organism lives on that machine only: this script never
# starts it on the machine it is run from.
#
# Nothing here is a fixed path. The install folder, the Python interpreter and
# the dashboard port are all resolved on the target machine at run time:
#   folder   ORGANISM_HOME on the target if set, else <system drive>\TridentOrganism
#   python   the py launcher, else python on PATH, else the newest registered install
#   port     the owner's option if set, else the project config
# The machine itself is not named here either: its ssh name is ORGANISM_HOST,
# else the first line of deploy/host.local (a file of this checkout only,
# never committed). Without one the script reaches nothing and says so.
# Another override from this side: ORGANISM_TARGET (the install folder).
#
# Usage (from Git Bash on the build machine):
#   deploy/deploy_remote.sh where    show what was resolved on the target
#   deploy/deploy_remote.sh push     copy the committed code (never body, state, sandbox, logs, cortex)
#   deploy/deploy_remote.sh setup    runner setup with autostart on the target
#   deploy/deploy_remote.sh doctor   runner doctor
#   deploy/deploy_remote.sh status   runner status
#   deploy/deploy_remote.sh report   the dashboard's full status as JSON (journal, drives, Driver, loops, speed)
#   deploy/deploy_remote.sh test [pattern]   run the unit tests on the target (all, or one file pattern)
#   deploy/deploy_remote.sh start    start it in the signed-in desktop session
#   deploy/deploy_remote.sh stop     ask it to shut down cleanly
#   deploy/deploy_remote.sh hold     keep the next wake from starting (the owner's pause, marked as the deploy's)
#   deploy/deploy_remote.sh release  take the deploy's own hold off again (never the owner's pause)
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
HOST_FILE="$ROOT/deploy/host.local"
TARGET_OVERRIDE="${ORGANISM_TARGET:-}"
START_TASK='TridentOrganismStartOnce'

die() { echo "deploy: $*" >&2; exit 1; }

# The ssh name of the organism's machine: ORGANISM_HOST, else the first line
# of deploy/host.local that is not empty and not a comment.
HOST=''
find_host() {
  [ -z "$HOST" ] || return 0
  HOST="${ORGANISM_HOST:-}"
  if [ -z "$HOST" ] && [ -f "$HOST_FILE" ]; then
    HOST="$(tr -d '\r' < "$HOST_FILE" | grep -v -e '^[[:space:]]*#' -e '^[[:space:]]*$' | head -n 1 | tr -d '[:space:]')"
  fi
  [ -n "$HOST" ] || die "no machine is named. Set ORGANISM_HOST to the ssh name of the machine the organism runs on, or write that name as the first line of deploy/host.local (the file is never committed)."
  case "$HOST" in
    -*) die "the machine name '$HOST' starts with -, so ssh would read it as an option. Set ORGANISM_HOST, or the first line of deploy/host.local, to the machine's ssh name or address." ;;
  esac
}

# PowerShell that every remote command starts with: it resolves the folder,
# the interpreter and the port on the target itself.
read -r -d '' PREAMBLE <<'POWERSHELL' || true
$ProgressPreference = 'SilentlyContinue'
$ErrorActionPreference = 'Stop'
function Find-Python {
    $launcher = Get-Command py -ErrorAction SilentlyContinue
    if ($launcher) {
        $found = & $launcher.Source -3 -c 'import sys; print(sys.executable)' 2>$null
        if ($LASTEXITCODE -eq 0 -and $found -and (Test-Path -LiteralPath $found)) { return $found }
    }
    $onPath = Get-Command python -All -ErrorAction SilentlyContinue | Where-Object { $_.Source -notlike '*WindowsApps*' } | Select-Object -First 1
    if ($onPath) { return $onPath.Source }
    $registered = foreach ($hive in 'HKCU:', 'HKLM:') {
        Get-ChildItem -Path "$hive\Software\Python\PythonCore" -ErrorAction SilentlyContinue | ForEach-Object {
            $install = Get-ItemProperty -Path (Join-Path $_.PSPath 'InstallPath') -ErrorAction SilentlyContinue
            if ($install -and $install.ExecutablePath -and (Test-Path -LiteralPath $install.ExecutablePath)) {
                [pscustomobject]@{ Version = $_.PSChildName; Path = $install.ExecutablePath }
            }
        }
    }
    $best = $registered | Sort-Object { [version]($_.Version -replace '[^0-9.]', '') } -Descending | Select-Object -First 1
    if ($best) { return $best.Path }
    throw 'No Python was found on this machine. Install Python 3.14 or newer, then run this again.'
}
function Find-Target {
    param([string]$Override)
    if ($Override) { return $Override }
    if ($env:ORGANISM_HOME) { return $env:ORGANISM_HOME }
    return (Join-Path $env:SystemDrive 'TridentOrganism')
}
function Find-Port {
    param([string]$Target)
    $options = Join-Path $Target 'state\options.json'
    if (Test-Path -LiteralPath $options) {
        $chosen = (Get-Content -Raw -LiteralPath $options | ConvertFrom-Json).dashboard_port
        if ($chosen) { return [int]$chosen }
    }
    $config = Join-Path $Target 'core\config.json'
    if (Test-Path -LiteralPath $config) { return [int](Get-Content -Raw -LiteralPath $config | ConvertFrom-Json).dashboard.port }
    return 0
}
function Test-Listening {
    param([int]$Port)
    if ($Port -le 0) { return $false }
    return @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue).Count -gt 0
}
POWERSHELL

# Runs PowerShell text on the target after the preamble. Encoded so quoting survives ssh.
remote_ps() {
  local script encoded
  find_host
  script="$PREAMBLE"$'\n'"\$target = Find-Target -Override '${TARGET_OVERRIDE}'"$'\n'"$1"
  encoded="$(printf '%s' "$script" | iconv -f UTF-8 -t UTF-16LE | base64 -w0)"
  ssh -o BatchMode=yes -o ConnectTimeout=15 "$HOST" "powershell -NoProfile -NonInteractive -EncodedCommand $encoded" 2>&1 \
    | grep -v -e '^#< CLIXML' -e '^<Objs ' -e 'post-quantum' -e 'store now, decrypt later' -e 'openssh.com/pq'
}

remote_runner() {
  remote_ps "Set-Location -LiteralPath \$target; & (Find-Python) (Join-Path 'core' 'runner.py') $1; exit \$LASTEXITCODE"
}

# Runs Python in the signed-in desktop session, not elevated: the same
# identity the organism runs under, so every folder and permission it creates
# belongs to that identity. A one-shot task, deleted after it finishes; its
# output comes back through a log file under the install folder.
# Arguments: a short name, the Python arguments, seconds to wait.
desktop_python() {
  local name="$1" arguments="$2" wait_s="${3:-600}"
  remote_ps "
    \$python = Find-Python
    \$logs = Join-Path \$target 'logs'
    New-Item -ItemType Directory -Force -Path \$logs | Out-Null
    \$log = Join-Path \$logs 'deploy_$name.log'
    \$wrapper = Join-Path \$logs 'deploy_$name.ps1'
    Remove-Item -LiteralPath \$log -ErrorAction SilentlyContinue
    Set-Content -LiteralPath \$wrapper -Encoding UTF8 -Value @(
      ('Set-Location -LiteralPath ''' + \$target + ''''),
      ('& ''' + \$python + ''' $arguments *> ''' + \$log + ''''),
      ('Add-Content -LiteralPath ''' + \$log + ''' -Value (''exit code '' + \$LASTEXITCODE)')
    )
    \$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument ('-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File \"' + \$wrapper + '\"') -WorkingDirectory \$target
    \$principal = New-ScheduledTaskPrincipal -UserId (whoami) -LogonType Interactive -RunLevel Limited
    Register-ScheduledTask -TaskName 'TridentOrganismDeploy_$name' -Action \$action -Principal \$principal -Force | Out-Null
    Start-ScheduledTask -TaskName 'TridentOrganismDeploy_$name'
    \$deadline = (Get-Date).AddSeconds($wait_s)
    while ((Get-Date) -lt \$deadline) {
      if ((Test-Path -LiteralPath \$log) -and (Select-String -LiteralPath \$log -Pattern '^exit code ' -Quiet)) { break }
      Start-Sleep -Seconds 2
    }
    Unregister-ScheduledTask -TaskName 'TridentOrganismDeploy_$name' -Confirm:\$false
    Remove-Item -LiteralPath \$wrapper -ErrorAction SilentlyContinue
    if (Test-Path -LiteralPath \$log) { Get-Content -LiteralPath \$log | Select-Object -Last 60 } else { 'no output: the task did not start. Is someone signed in at the desktop?' }
  "
}

where_is() {
  remote_ps "'folder  ' + \$target; 'python  ' + (Find-Python); 'port    ' + (Find-Port -Target \$target); 'running ' + (Test-Listening -Port (Find-Port -Target \$target))"
}

refuse_if_running() {
  local running
  running="$(remote_ps "Test-Listening -Port (Find-Port -Target \$target)" | tr -d '\r\n ')"
  [ "$running" != "True" ] || die "the organism is running on $HOST. Run: deploy/deploy_remote.sh stop, then push again."
}

# The live body, state, sandbox, logs and cortex (P-41) trees on the target are
# the organism's own: an archive holding any path under one of them would
# overwrite it on Expand-Archive. Every committed path is checked by its first
# component, split on / or on \ (a tree built elsewhere may hold a backslash
# in a name, which Windows unpacks as folders), in any letter case and with any
# trailing dots or spaces (Windows strips those on unpack).
refuse_live_folders_in_commit() {
  local found
  found="$(git -c core.quotePath=false ls-tree -r -z --name-only HEAD | tr '\0' '\n' \
    | grep -i -E '^(cortex|body|state|sandbox|logs)[. ]*([/\\]|$)' | head -1 || true)"
  [ -z "$found" ] || die "the commit holds '$found', under a top-level body, state, sandbox, logs or cortex folder: a deploy must never overwrite the organism's live trees on $HOST. Remove it from git (cortex code belongs in core/cortex_seed/) and push again."
}

push() {
  cd "$ROOT"
  [ -z "$(git status --porcelain)" ] || die "uncommitted changes. Commit first: only committed code is deployed."
  refuse_live_folders_in_commit
  refuse_if_running
  local commit archive remote_folder
  commit="$(git rev-parse --short HEAD)"
  archive="$(mktemp -d)/organism_${commit}.zip"
  git archive --format=zip -o "$archive" HEAD
  remote_folder="$(remote_ps "New-Item -ItemType Directory -Force -Path \$target | Out-Null; \$target" | tr -d '\r\n')"
  [ -n "$remote_folder" ] || die "could not resolve the install folder on $HOST."
  scp -q -o BatchMode=yes -o ConnectTimeout=15 "$archive" "$HOST:${remote_folder//\\//}/_deploy.zip"
  rm -f "$archive"
  # Only the code folders are replaced. body, state, sandbox, logs and cortex
  # are the organism's life and are never touched by a deploy.
  remote_ps "
    Set-Location -LiteralPath \$target
    foreach (\$name in 'core','tests','deploy') {
      if (Test-Path -LiteralPath \$name) { Remove-Item -LiteralPath \$name -Recurse -Force }
    }
    Expand-Archive -LiteralPath '_deploy.zip' -DestinationPath '.' -Force
    Remove-Item -LiteralPath '_deploy.zip' -Force
    Set-Content -LiteralPath 'DEPLOYED.txt' -Value ('commit $commit deployed ' + (Get-Date -Format s))
    'deployed commit $commit to ' + \$target + ': ' + @(Get-ChildItem -Recurse -File core).Count + ' core files'
  "
}

start() {
  # A one-shot task in the signed-in desktop session, so the browser and the
  # dashboard window belong to the person at the screen. Deleted after it fires.
  remote_ps "
    \$script = Join-Path \$target 'start.ps1'
    \$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument ('-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File \"' + \$script + '\"') -WorkingDirectory \$target
    \$principal = New-ScheduledTaskPrincipal -UserId (whoami) -LogonType Interactive -RunLevel Limited
    Register-ScheduledTask -TaskName '$START_TASK' -Action \$action -Principal \$principal -Force | Out-Null
    Start-ScheduledTask -TaskName '$START_TASK'
    Start-Sleep -Seconds 8
    Unregister-ScheduledTask -TaskName '$START_TASK' -Confirm:\$false
    'dashboard listening: ' + (Test-Listening -Port (Find-Port -Target \$target))
  "
}

# The dashboard's status JSON. A dashboard that asks for the owner key gets a
# single-use ticket from the runner first, so call this once per check, never
# in a polling loop: each ticket replaces the one the owner may be about to use.
report() {
  remote_ps "
    \$base = 'http://127.0.0.1:' + (Find-Port -Target \$target)
    try { (Invoke-WebRequest -UseBasicParsing -Uri (\$base + '/api/status') -TimeoutSec 30).Content }
    catch {
      Set-Location -LiteralPath \$target
      \$ticket = (& (Find-Python) (Join-Path 'core' 'runner.py') open --print | Select-Object -Last 1).Trim()
      Invoke-WebRequest -UseBasicParsing -Uri \$ticket -SessionVariable owner -TimeoutSec 30 | Out-Null
      (Invoke-WebRequest -UseBasicParsing -Uri (\$base + '/api/status') -WebSession \$owner -TimeoutSec 30).Content
    }
  "
}

stop() {
  remote_ps "Set-Location -LiteralPath \$target; & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path \$target 'stop.ps1')"
}

# The owner's pause (the dashboard's Stop): while state\STOP is there the
# runner starts no wake. hold creates it only when nobody has (one step: an
# owner's pause set in the same moment is never overwritten), marked as the
# deploy's own; release takes off only that mark, never the owner's pause.
# Both hold answers end in the target's clock (seconds since 1970) taken
# after the look, so the caller can tell what the runner wrote later.
HOLD_NOTE='held by a deploy'

hold() {
  remote_ps "
    function Get-Clock { ([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() / 1000).ToString([Globalization.CultureInfo]::InvariantCulture) }
    \$state = Join-Path \$target 'state'
    \$flag = Join-Path \$state 'STOP'
    New-Item -ItemType Directory -Force -Path \$state | Out-Null
    try { \$stream = [IO.File]::Open(\$flag, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write) }
    catch [IO.IOException] {
      if (-not (Test-Path -LiteralPath \$flag)) { throw }
      'already paused ' + (Get-Clock); exit 0
    }
    try { \$note = [Text.Encoding]::UTF8.GetBytes('$HOLD_NOTE'); \$stream.Write(\$note, 0, \$note.Length) }
    catch {
      # A flag without the note would read as the owner's pause and never be taken off: remove it.
      \$stream.Dispose()
      Remove-Item -LiteralPath \$flag -Force -ErrorAction SilentlyContinue
      throw
    }
    finally { \$stream.Dispose() }
    'held ' + (Get-Clock)
  "
}

release() {
  remote_ps "
    \$flag = Join-Path (Join-Path \$target 'state') 'STOP'
    \$note = Get-Content -Raw -LiteralPath \$flag -ErrorAction SilentlyContinue
    if (\"\$note\".Trim() -eq '$HOLD_NOTE') {
      try { Remove-Item -LiteralPath \$flag -Force } catch [System.Management.Automation.ItemNotFoundException] { }
      'released'; exit 0
    }
    if (Test-Path -LiteralPath \$flag) { 'paused by its owner: left on' } else { 'released' }
  "
}

# Found here, once, in this shell: a name found inside a $(...) subshell is lost when it ends.
case "${1:-}" in
  hold|release|where|push|setup|doctor|status|report|test|start|stop) find_host ;;
esac

case "${1:-}" in
  hold) hold ;;
  release) release ;;
  where) where_is ;;
  push) push ;;
  setup) desktop_python setup 'core/runner.py setup --autostart' ;;
  doctor) desktop_python doctor 'core/runner.py doctor' ;;
  status) remote_runner status ;;
  report) report ;;
  test) desktop_python test "-m unittest discover -s tests -p ${2:-test*.py}" 1800 ;;
  start) start ;;
  stop) stop ;;
  *) die "unknown command '${1:-}'. Use: where, push, setup, doctor, status, report, test, start, stop, hold or release." ;;
esac
