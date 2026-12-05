# S1 daily Alchemy scan (docs/MEME.md section 26): scans the previous UTC day. Runs ONLY from the pinned clone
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
    $now = (Get-Date).ToUniversalTime()
    $stopBy = $now.ToString('yyyy-MM-dd') + 'T13:45:00Z'   # no call after 13:45Z (MEME 26.1d.D), before the 14:00Z trading window
    $retryAt = [DateTime]::SpecifyKind($now.Date.AddHours(7).AddMinutes(15), 'Utc')
    foreach ($try in 1, 2) {
        $out = & py -3.13 -X utf8 research\scan\scan.py run --stop-by $stopBy 2>&1 | Out-String
        $code = $LASTEXITCODE
        Say ("at {0}: try {1}, stop-by {2}: exit {3} {4}" -f $head, $try, $stopBy, $code, (($out -replace '\s+', ' ').Trim()))
        if ($code -ne 3) { break }                          # 3 = alchemy_busy: another user holds alchemy.lock, no call was made
        if ($try -eq 2) { Say "alchemy_busy again at the retry: giving up for the day"; break }
        $wait = ($retryAt - (Get-Date).ToUniversalTime()).TotalSeconds
        Say ("alchemy_busy: one retry at {0:yyyy-MM-dd HH:mm:ss}Z" -f $retryAt)
        if ($wait -gt 0) { Start-Sleep -Seconds ([int][Math]::Ceiling($wait)) }
    }
} finally { $mutex.ReleaseMutex() }
