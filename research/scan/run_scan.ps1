# S1 daily Chainstack scan (docs/MEME.md section 26): scans the previous UTC day. Runs ONLY from the pinned clone
# C:\Trading\scan\repo (detached), never from the live desk folder. One run at a time (mutex, plus scan.lock inside scan.py).
$ErrorActionPreference = 'Continue'
$repo = 'C:\Trading\scan\repo'
$home2 = 'C:\Trading\research\scan'
$log = Join-Path $home2 'run.log'
function Stamp { (Get-Date).ToUniversalTime().ToString('yyyy-MM-dd HH:mm:ss') + 'Z' }
function Say($m) { Add-Content -Path $log -Value ("{0} {1}" -f (Stamp), $m) -Encoding UTF8 }
New-Item -ItemType Directory -Path $home2 -Force | Out-Null
$here = (Resolve-Path $PSScriptRoot).Path
if (-not $here.StartsWith($repo, [StringComparison]::OrdinalIgnoreCase)) { Say "refusing to run from $here; run from $repo"; exit 1 }
& git -C $repo symbolic-ref -q HEAD *> $null
if ($LASTEXITCODE -eq 0) { Say "$repo is on a branch; pin it (git checkout --detach <sha>)"; exit 1 }
$mutex = New-Object System.Threading.Mutex($false, 'Global\S1ScanRunner')
if (-not $mutex.WaitOne(0)) { exit 0 }
try {
    Set-Location $repo
    $env:PYTHONUTF8 = '1'
    $head = (& git -C $repo rev-parse --short HEAD)
    $out = & py -3.13 -X utf8 research\scan\scan.py run 2>&1 | Out-String
    Say ("at {0}: exit {1} {2}" -f $head, $LASTEXITCODE, (($out -replace '\s+', ' ').Trim()))
} finally { $mutex.ReleaseMutex() }
