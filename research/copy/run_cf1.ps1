# CF1, filtered consensus (docs/MEME.md section 24). Paper only: no wallet, no signing key, no order path, no Helius.
#
#   run_cf1.ps1   the runner: keeps `cf1.py run` going, restarts it 10 s after any exit. One runner at a time (named mutex,
#                 plus a stale-PID check of cf1.pid; cf1.py itself holds an OS lock on cf1.lock).
#
# Runs ONLY from the pinned clone C:\Trading\cf1\repo (detached at a commit), never from the live desk folder.
$ErrorActionPreference = 'Continue'
$repo   = 'C:\Trading\cf1\repo'
$home1  = 'C:\Trading\research\cf1'
$runLog = Join-Path $home1 'runner.log'
$outLog = Join-Path $home1 'cf1.out.log'
$pidF   = Join-Path $home1 'cf1.pid'
New-Item -ItemType Directory -Path $home1 -Force | Out-Null

function Stamp { (Get-Date).ToUniversalTime().ToString('yyyy-MM-dd HH:mm:ss') + 'Z' }

function Get-Cf1Pid {
    if (-not (Test-Path $pidF)) { return $null }
    $n = 0
    try { $txt = [IO.File]::ReadAllText($pidF) } catch { return $null }
    if ($txt -and [int]::TryParse($txt.Trim(), [ref]$n)) { return $n }
    return $null
}

function Test-Cf1Alive($procId) {
    if (-not $procId) { return $false }
    $p = Get-CimInstance Win32_Process -Filter "ProcessId=$procId" -ErrorAction SilentlyContinue
    return [bool]($p -and $p.CommandLine -like '*cf1.py*')
}

$here = (Resolve-Path $PSScriptRoot).Path
if (-not $here.StartsWith($repo, [StringComparison]::OrdinalIgnoreCase)) {
    Add-Content $runLog ("{0} runner: refusing to run from {1}; run from {2}" -f (Stamp), $here, $repo); exit 1
}
& git -C $repo symbolic-ref -q HEAD *> $null
if ($LASTEXITCODE -eq 0) {
    Add-Content $runLog ("{0} runner: {1} is on a branch; pin it to a commit (git checkout --detach <sha>)" -f (Stamp), $repo); exit 1
}
$mutex = New-Object System.Threading.Mutex($false, 'Global\CF1Runner')
if (-not $mutex.WaitOne(0)) { exit 0 }
try {
    $old = Get-Cf1Pid
    if (Test-Cf1Alive $old) {
        Add-Content $runLog ("{0} runner: cf1 already running as pid {1} outside this runner; exiting" -f (Stamp), $old); exit 0
    }
    if ($old) { Add-Content $runLog ("{0} runner: stale pid {1} (not running); starting" -f (Stamp), $old) }
    Set-Location $repo
    $env:PYTHONUTF8 = '1'
    $head = (& git -C $repo rev-parse --short HEAD)
    while ($true) {
        Add-Content $runLog ("{0} runner: start cf1 at {1}" -f (Stamp), $head)
        & py -3.13 -X utf8 (Join-Path $repo 'research\copy\cf1.py') run *>> $outLog
        Add-Content $runLog ("{0} runner: cf1 exited with {1}; restart in 10 s" -f (Stamp), $LASTEXITCODE)
        Start-Sleep -Seconds 10
    }
} finally { $mutex.ReleaseMutex() }
