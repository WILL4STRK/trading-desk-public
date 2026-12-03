# G1 step 1 (docs/MEME.md section 27). Paper only: no wallet, no signing key, no order path, no Helius.
#
#   run_g1s1.ps1   the runner: keeps `step1.py run` going, restarts it 10 s after any exit. One runner at a time (named mutex,
#                  plus a stale-PID check of step1.pid; step1.py itself holds an OS lock on step1.lock).
#
# Runs ONLY from the pinned clone C:\Trading\g1s1\repo (detached at a commit), never from the live desk folder.
$ErrorActionPreference = 'Continue'
$repo   = 'C:\Trading\g1s1\repo'
$home1  = 'C:\Trading\research\g1s1'
$runLog = Join-Path $home1 'runner.log'
$outLog = Join-Path $home1 'step1.out.log'
$pidF   = Join-Path $home1 'step1.pid'
New-Item -ItemType Directory -Path $home1 -Force | Out-Null

function Stamp { (Get-Date).ToUniversalTime().ToString('yyyy-MM-dd HH:mm:ss') + 'Z' }

function Get-StepPid {
    if (-not (Test-Path $pidF)) { return $null }
    $n = 0
    try { $txt = [IO.File]::ReadAllText($pidF) } catch { return $null }
    if ($txt -and [int]::TryParse($txt.Trim(), [ref]$n)) { return $n }
    return $null
}

function Test-StepAlive($procId) {
    if (-not $procId) { return $false }
    $p = Get-CimInstance Win32_Process -Filter "ProcessId=$procId" -ErrorAction SilentlyContinue
    return [bool]($p -and $p.CommandLine -like '*step1.py*')
}

$here = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
if (-not $here.Equals($repo, [StringComparison]::OrdinalIgnoreCase)) {
    Add-Content $runLog ("{0} runner: refusing to run from {1}; run from {2}" -f (Stamp), $here, $repo); exit 1
}
& git -C $repo symbolic-ref -q HEAD *> $null
if ($LASTEXITCODE -eq 0) {
    Add-Content $runLog ("{0} runner: {1} is on a branch; pin it to a commit (git checkout --detach <sha>)" -f (Stamp), $repo); exit 1
}
$mutex = New-Object System.Threading.Mutex($false, 'Global\G1S1Runner')
if (-not $mutex.WaitOne(0)) { exit 0 }
try {
    $old = Get-StepPid
    if (Test-StepAlive $old) {
        Add-Content $runLog ("{0} runner: step1 already running as pid {1} outside this runner; exiting" -f (Stamp), $old); exit 0
    }
    if ($old) { Add-Content $runLog ("{0} runner: stale pid {1} (not running); starting" -f (Stamp), $old) }
    Set-Location $repo
    $env:PYTHONUTF8 = '1'
    $head = (& git -C $repo rev-parse --short HEAD)
    while ($true) {
        Add-Content $runLog ("{0} runner: start step1 at {1}" -f (Stamp), $head)
        & py -3.13 -X utf8 (Join-Path $repo 'research\g1\step1.py') run *>> $outLog
        Add-Content $runLog ("{0} runner: step1 exited with {1}; restart in 10 s" -f (Stamp), $LASTEXITCODE)
        Start-Sleep -Seconds 10
    }
} finally { $mutex.ReleaseMutex() }
