# Opens the Trident Organism dashboard, which lives on another machine, from
# the owner's PC. The dashboard listens on that machine's loopback only. This
# script carries it here through an ssh tunnel: nothing is opened on the network.
# It never starts the organism.
#
# Nothing here is a fixed path, port or machine. The ssh name comes from
# -SshHost, else ORGANISM_HOST, else the first line of deploy\host.local (a
# file of this checkout only, never committed). The install folder and the
# dashboard port are asked of the target machine itself.
#
# The dashboard answers only the owner's browser (core/owner_key.py), so this
# asks the runner there for a single-use owner address (runner.py open --print)
# over the same ssh connection and opens that, never the bare address.

param(
    [string]$SshHost = '',
    [int]$Port = 0
)

$ErrorActionPreference = 'Stop'

function Find-SshHost {
    # -SshHost, else ORGANISM_HOST, else the first line of deploy\host.local that is not empty and not a comment.
    param([string]$Given)
    if ($Given) { return $Given }
    if ($env:ORGANISM_HOST) { return $env:ORGANISM_HOST }
    $file = Join-Path $PSScriptRoot 'host.local'
    if (Test-Path -LiteralPath $file) {
        $named = Get-Content -LiteralPath $file | ForEach-Object { $_.Trim() } | Where-Object { $_ -and -not $_.StartsWith('#') } | Select-Object -First 1
        if ($named) { return $named }
    }
    throw 'No machine is named. Pass -SshHost, set ORGANISM_HOST, or write the ssh name of the machine the organism runs on as the first line of deploy\host.local (the file is never committed).'
}

$SshHost = Find-SshHost -Given $SshHost

# The install folder on the target, found there: ORGANISM_HOME, else TridentOrganism on its system drive.
$FindTarget = @'
$target = if ($env:ORGANISM_HOME) { $env:ORGANISM_HOME } else { Join-Path $env:SystemDrive 'TridentOrganism' }
'@

function Invoke-Remote {
    # Runs PowerShell text on HostName after $FindTarget; encoded so quoting survives ssh. Returns its output lines.
    param([string]$HostName, [string]$Script)
    $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($FindTarget + "`n" + $Script))
    return & ssh -o BatchMode=yes -o ConnectTimeout=15 $HostName "powershell -NoProfile -NonInteractive -EncodedCommand $encoded" 2>$null
}

function Get-RemotePort {
    param([string]$HostName)
    $ask = @'
$options = Join-Path $target 'state\options.json'
$port = 0
if (Test-Path -LiteralPath $options) { $port = [int]((Get-Content -Raw -LiteralPath $options | ConvertFrom-Json).dashboard_port) }
if (-not $port) { $port = [int]((Get-Content -Raw -LiteralPath (Join-Path $target 'core\config.json') | ConvertFrom-Json).dashboard.port) }
$port
'@
    $answer = Invoke-Remote -HostName $HostName -Script $ask | Where-Object { $_ -match '^\d+$' } | Select-Object -Last 1
    if (-not $answer) { throw "Could not read the dashboard port from $HostName. Check that it is on and that the organism is installed there." }
    return [int]$answer
}

function Get-OwnerUrl {
    # A single-use owner address from the runner on HostName, with the Python start.ps1 uses there.
    param([string]$HostName)
    $ask = @'
$python = (Get-Content -Raw -LiteralPath (Join-Path $target 'core\config.json') | ConvertFrom-Json).external.python_exe
if (-not $python -or -not (Test-Path -LiteralPath $python)) { $python = (Get-Command python -ErrorAction Stop).Source }
Set-Location -LiteralPath $target
& $python (Join-Path 'core' 'runner.py') open --print
'@
    $answer = Invoke-Remote -HostName $HostName -Script $ask |
        Where-Object { $_ -match '^http://127\.0\.0\.1:\d+/owner\?ticket=[A-Za-z0-9_%-]+$' } | Select-Object -Last 1
    if (-not $answer) { throw "Could not get an owner address from the runner on $HostName. Check that the organism is installed there, then run this again." }
    return $answer
}

function Test-LocalPort {
    param([int]$LocalPort)
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $client.Connect('127.0.0.1', $LocalPort)
        return $true
    } catch {
        return $false
    } finally {
        $client.Dispose()
    }
}

if ($Port -le 0) { $Port = Get-RemotePort -HostName $SshHost }

if (-not (Test-LocalPort -LocalPort $Port)) {
    # The local end uses the same port number, because the dashboard only
    # answers requests addressed to its own host and port.
    $forward = '{0}:127.0.0.1:{0}' -f $Port
    $sshArguments = @('-N', '-o', 'BatchMode=yes', '-o', 'ExitOnForwardFailure=yes', '-o', 'ServerAliveInterval=30', '-L', $forward, $SshHost)
    Start-Process -FilePath 'ssh' -ArgumentList $sshArguments -WindowStyle Hidden
    $deadline = (Get-Date).AddSeconds(15)
    while (-not (Test-LocalPort -LocalPort $Port)) {
        if ((Get-Date) -gt $deadline) {
            throw "The tunnel to $SshHost did not open in 15 seconds. Check that it is on and that the organism is running there."
        }
        Start-Sleep -Milliseconds 300
    }
}
# Asked only now: the address works once and for 60 seconds.
Start-Process (Get-OwnerUrl -HostName $SshHost)
