# What stop.cmd and update.cmd ask about the server process of Club-Manager.
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File server.ps1 ACTION [-Since TICKS]
#
#   stop     end the task and the server; exit 0 only when no process of the club is left and
#            the port is free. Never ends a process that is not proved to be the club's.
#            1 = refused, nothing was touched; 2 = the task was ended, the server was not.
#   status   say in one line what is on the port. 0 = the club's server, 3 = nothing runs,
#            4 = a process that is not (or cannot be proved to be) the club's,
#            5 = the port is free, but a process of the club is still there.
#   healthy  0 = the club's server listens and /healthz says 200, 3 = not so.
#   hold     switch the task off, so that it cannot start the server by itself.
#            0 = it was on, 3 = it was off already, 1 = could not.
#   release  switch the task on again.
#   confirm  wait until /healthz says 200 AND the process that listens started after -Since.
#
# Settings come from the environment: SCM_APP, SCM_PORT, SCM_TASK, and the seconds to wait
# SCM_STOP_WAIT and SCM_START_WAIT.
param([Parameter(Mandatory = $true)][string]$Action, [long]$Since = 0)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

function Get-Setting([string]$Name, [string]$Default) {
    $value = [Environment]::GetEnvironmentVariable($Name)
    if ($value) { $value } else { $Default }
}
$Port = [int](Get-Setting 'SCM_PORT' '8100')
$Task = Get-Setting 'SCM_TASK' 'ClubManager'
$App = [IO.Path]::GetFullPath((Get-Setting 'SCM_APP' "$env:USERPROFILE\club-manager")).TrimEnd('\') + '\'
$StopWait = [int](Get-Setting 'SCM_STOP_WAIT' '30')
$StartWait = [int](Get-Setting 'SCM_START_WAIT' '120')

# ---- what runs ------------------------------------------------------------------------

# The processes that listen where 127.0.0.1:PORT is answered. The word LISTENING is
# translated on some systems; the remote address of a listener is always port 0.
function Get-ListenerId {
    $lines = @(netstat.exe -ano -p TCP) + @(netstat.exe -ano -p TCPv6)
    if (-not ($lines -match '^\s*TCP\s')) { throw 'netstat did not list the connections' }
    $ids = foreach ($line in $lines) {
        if ($line -match "^\s*TCP\s+(127\.0\.0\.1|0\.0\.0\.0|\[::\]):$Port\s+(0\.0\.0\.0|\[::\]):0\s.*?(\d+)\s*$") {
            [int]$Matches[3]
        }
    }
    @($ids | Sort-Object -Unique)
}

function Get-Snapshot {
    $all = @{}
    foreach ($p in Get-CimInstance Win32_Process -Property ProcessId, ParentProcessId, Name, ExecutablePath, CommandLine, CreationDate) {
        $all[[int]$p.ProcessId] = $p
    }
    $all
}

# The process and those that started it. A number is given again after a process ends:
# a "parent" that is younger than its child is another process.
function Get-Line($All, [int]$Id) {
    $line = @()
    $p = $All[$Id]
    while ($p -and $line.Count -lt 20) {
        $line += $p
        $next = $All[[int]$p.ParentProcessId]
        if (-not $next -or $next.ProcessId -eq $p.ProcessId) { break }
        if ($next.CreationDate -and $p.CreationDate -and $next.CreationDate -gt $p.CreationDate) { break }
        $p = $next
    }
    $line
}

function Test-InApp($P) {
    $P.ExecutablePath -and $P.ExecutablePath.StartsWith($App, [StringComparison]::OrdinalIgnoreCase)
}
function Test-Tool($P) { $P.Name -match '^(python[\d.w]*|uv|uvicorn)\.exe$' }
function Test-Server($P) { (Test-Tool $P) -and $P.CommandLine -match '\bapp\.main:create_app\b' }

function Test-NamesApp($P) {
    $P.CommandLine -and $P.CommandLine.IndexOf($App, [StringComparison]::OrdinalIgnoreCase) -ge 0
}

# The oldest process of the club above a listener ("uv run", which started python), or
# nothing when there is no proof that the listener is the club's. The name of the program is
# no proof: another copy of it may be served from another folder. One process of the line has
# to belong to SCM_APP ("uv run" starts SCM_APP\.venv\Scripts\uvicorn.exe).
function Get-ClubRoot($All, [int]$Id) {
    $club = @(Get-Line $All $Id | Where-Object { (Test-Server $_) -or (Test-InApp $_) })
    if (@($club | Where-Object { (Test-InApp $_) -or (Test-NamesApp $_) })) { $club[-1] }
}

# Servers of this port that do not listen (yet, or any more).
function Get-OtherServer($All) {
    @($All.Values | Where-Object {
            (Test-Server $_) -and $_.CommandLine -match "--port[ =]$Port(\s|$)" -and
            (Get-ClubRoot $All ([int]$_.ProcessId))
        })
}

# Migrations of this installation that the task had begun.
function Get-Migration($All) {
    @($All.Values | Where-Object {
            (Test-Tool $_) -and $_.CommandLine -match '\bapp\.cli\s+db\s+upgrade\b' -and
            ((Test-InApp $_) -or (Test-NamesApp $_))
        })
}

function Show-Process($All, [int]$Id) {
    $p = $All[$Id]
    if (-not $p) { return "process $Id" }
    "process $Id ($($p.Name))"
}

# Why the listener must not be ended, or nothing when it may be.
function Get-Refusal($All, [int]$Id) {
    if (Get-ClubRoot $All $Id) { return }
    $p = $All[$Id]
    if ($p -and ($p.CommandLine -or $p.ExecutablePath)) {
        return "Port $Port is used by another program: $(Show-Process $All $Id). It was not touched."
    }
    "Cannot confirm that $(Show-Process $All $Id) on port $Port is Club-Manager: Windows does not show it to this user. Run this script as administrator."
}

function Test-Elevated {
    $me = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
    $me.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

# Asked before anything is ended: may this user end the process? This asks for more rights
# than ending needs, so an administrator is not judged by it: taskkill answers then.
function Test-Denied([int]$Id) {
    if (Test-Elevated) { return $false }
    try {
        $p = [Diagnostics.Process]::GetProcessById($Id)
        # Not the property: PowerShell gives $null for it instead of the error.
        [void]$p.get_Handle()
        $false
    }
    catch [ArgumentException], [InvalidOperationException] { $false }
    catch { $true }
}

# ---- actions --------------------------------------------------------------------------

# A program may write to stderr; that is not an error of this script.
function Invoke-Tool([string]$Line) {
    $ErrorActionPreference = 'Continue'
    $said = cmd.exe /d /c "$Line 2>&1"
    [pscustomobject]@{ Code = $LASTEXITCODE; Said = (@($said) -join ' ').Trim() }
}

function Stop-Server {
    # Before the task is ended, which could cut its migrations short: let them finish.
    $until = [DateTime]::UtcNow.AddSeconds($StopWait)
    $all = Get-Snapshot
    while ($migrations = @(Get-Migration $all)) {
        if ([DateTime]::UtcNow -gt $until) {
            Write-Host "NOT STOPPED: migrations of the database still run, $(Show-Process $all $migrations[0].ProcessId). They are never cut short: wait and try again."
            return 1
        }
        Start-Sleep 1
        $all = Get-Snapshot
    }
    foreach ($id in Get-ListenerId) {
        $why = Get-Refusal $all $id
        if (-not $why) {
            $root = Get-ClubRoot $all $id
            foreach ($one in $id, [int]$root.ProcessId) {
                if (Test-Denied $one) {
                    $why = "Access denied: this user may not end the server, $(Show-Process $all $one). Run this script as administrator."
                }
            }
        }
        if ($why) { Write-Host "NOT STOPPED: $why"; return 1 }
    }

    [void](Invoke-Tool "schtasks /End /TN `"$Task`"")
    $until = [DateTime]::UtcNow.AddSeconds($StopWait)
    $asked = @{}
    $seen = @{}
    $quiet = 0
    while ($true) {
        $all = Get-Snapshot
        $listeners = @(Get-ListenerId)
        $roots = @{}
        foreach ($id in $listeners) {
            $why = Get-Refusal $all $id
            # A process that ended between the two looks is not a stranger.
            if ($why -and $all[$id]) { Write-Host "NOT STOPPED: $why"; return 2 }
            $root = Get-ClubRoot $all $id
            if ($root) { $roots[[int]$root.ProcessId] = $root; $seen[$id] = $all[$id] }
        }
        foreach ($p in Get-OtherServer $all) {
            $root = Get-ClubRoot $all ([int]$p.ProcessId)
            $roots[[int]$root.ProcessId] = $root
        }
        foreach ($id in $roots.Keys) { $seen[$id] = $roots[$id] }
        # The same number with another beginning is another process.
        $left = @($seen.Keys | Where-Object { $all[$_] -and $all[$_].CreationDate -eq $seen[$_].CreationDate })
        $migrations = @(Get-Migration $all)

        if (-not $listeners -and -not $left -and -not $migrations) {
            # Twice in a row: the task may have been starting the server just now.
            $quiet++
            if ($quiet -ge 2) { Write-Host 'The server is stopped.'; return 0 }
        }
        else { $quiet = 0 }

        # Looked at after the last request to end, so a slow computer is not a failure.
        $new = @($left | Where-Object { $asked[$_] -ne $seen[$_].CreationDate })
        if (-not $new -and $quiet -eq 0 -and [DateTime]::UtcNow -gt $until) {
            if ($migrations) {
                Write-Host "NOT STOPPED: migrations of the database still run, $(Show-Process $all $migrations[0].ProcessId). They are never cut short: wait and try again."
            }
            else {
                $names = @(@($left) + @($listeners) | Sort-Object -Unique | ForEach-Object { Show-Process $all $_ }) -join ', '
                Write-Host "NOT STOPPED: after $StopWait s this is still there: $names (port $Port)."
            }
            return 2
        }
        foreach ($id in $left) {
            if ($asked[$id] -eq $seen[$id].CreationDate) { continue }
            $asked[$id] = $seen[$id].CreationDate
            $end = Invoke-Tool "taskkill /PID $id /T /F"
            if ($end.Code -ne 0) {
                Start-Sleep 1
                $now = (Get-Snapshot)[$id]
                if ($now -and $now.CreationDate -eq $seen[$id].CreationDate) {
                    Write-Host "NOT STOPPED: $(Show-Process $all $id) could not be ended: $($end.Said)"
                    Write-Host 'If access was denied, run this script as administrator.'
                    return 2
                }
            }
        }
        Start-Sleep -Milliseconds 700
    }
}

function Get-Health {
    try { [int](Invoke-WebRequest "http://127.0.0.1:$Port/healthz" -UseBasicParsing -TimeoutSec 3).StatusCode }
    catch { 0 }
}

function Show-Status {
    $all = Get-Snapshot
    $listeners = @(Get-ListenerId)
    $strange = @($listeners | Where-Object { -not (Get-ClubRoot $all $_) })
    if ($strange) {
        Write-Host "On port $Port there is $(Show-Process $all $strange[0]), not confirmed to be Club-Manager."
        return 4
    }
    if ($listeners) {
        $answer = if ((Get-Health) -eq 200) { 'answers' } else { 'listens, but /healthz is not 200' }
        Write-Host "The server still runs and $answer on port $Port."
        return 0
    }
    $rest = @(Get-OtherServer $all) + @(Get-Migration $all)
    if ($rest) {
        Write-Host "The server does not answer, but $(Show-Process $all $rest[0].ProcessId) of it is still there."
        return 5
    }
    Write-Host 'The server does not run.'
    3
}

function Test-Healthy {
    $all = Get-Snapshot
    $listeners = @(Get-ListenerId)
    if (-not $listeners -or @($listeners | Where-Object { -not (Get-ClubRoot $all $_) })) { return 3 }
    if ((Get-Health) -eq 200) { 0 } else { 3 }
}

function Set-Hold {
    try {
        if ("$((Get-ScheduledTask -TaskName $Task).State)" -eq 'Disabled') { return 3 }
        [void](Disable-ScheduledTask -TaskName $Task)
        0
    }
    catch {
        Write-Host "The task $Task could not be switched off: $($_.Exception.Message)"
        Write-Host 'If access was denied, run this script as administrator.'
        1
    }
}

function Clear-Hold {
    try { [void](Enable-ScheduledTask -TaskName $Task); 0 }
    catch {
        Write-Host "The task $Task could not be switched on: $($_.Exception.Message)"
        Write-Host "As administrator: schtasks /Change /TN $Task /ENABLE"
        1
    }
}

function Confirm-Start {
    $until = [DateTime]::UtcNow.AddSeconds($StartWait)
    $why = 'nothing listens'
    while ($true) {
        $before = @(Get-ListenerId)
        if ($before) {
            $all = Get-Snapshot
            # The start is visible to every user, the command line is not.
            $old = @($before | Where-Object {
                    -not $all[$_] -or -not $all[$_].CreationDate -or
                    $all[$_].CreationDate.ToUniversalTime().Ticks -lt $Since
                })
            $foreign = @($before | Where-Object { $all[$_].CommandLine -and -not (Get-ClubRoot $all $_) })
            if ($old) { $why = "$(Show-Process $all $old[0]) is from before this start" }
            elseif ($foreign) { $why = "$(Show-Process $all $foreign[0]) is another program" }
            elseif ((Get-Health) -ne 200) { $why = '/healthz is not 200' }
            elseif ("$(Get-ListenerId)" -eq "$before") { return 0 }
        }
        if ([DateTime]::UtcNow -gt $until) { Write-Host "Not confirmed on port ${Port}: $why."; return 1 }
        Start-Sleep 1
    }
}

try {
    $code = switch ($Action) {
        'stop' { Stop-Server }
        'status' { Show-Status }
        'healthy' { Test-Healthy }
        'hold' { Set-Hold }
        'release' { Clear-Hold }
        'confirm' { Confirm-Start }
        default { throw "unknown action $Action" }
    }
}
catch {
    Write-Host "server.ps1 $Action failed: $($_.Exception.Message)"
    $code = 9
}
exit $code
