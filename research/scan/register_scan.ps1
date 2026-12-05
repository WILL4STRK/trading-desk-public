# Registers the S1 Alchemy candidate-scan task (docs/MEME.md section 26). Run from an ADMINISTRATOR PowerShell (an S4U
# "run whether logged on or not" task needs it). Runs as WILLPC\Willr, RunLevel Limited, no stored password. Safe to re-run (-Force).
# Never starts or stops the task. One run a day at 06:15 UTC (01:15 or 02:15 New York: outside 09:00-12:00 ET all year); it scans the
# previous UTC day. Register only after the section 26.1 PR is reviewed.
#
# First, once (pin the clone to a reviewed commit; never the live desk folder):
#   git clone https://github.com/WILL4STRK/trading-desk-public.git C:\Trading\scan\repo
#   git -C C:\Trading\scan\repo checkout --detach <sha>
# Then:
#   powershell -NoProfile -ExecutionPolicy Bypass -File C:\Trading\scan\repo\research\scan\register_scan.ps1
$ErrorActionPreference = 'Stop'
$user = 'WILLPC\Willr'
$file = 'C:\Trading\scan\repo\research\scan\run_scan.ps1'
$name = 'S1 Alchemy scan'
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType S4U -RunLevel Limited
$at = [DateTime]::SpecifyKind([DateTime]'2026-12-03T06:15:00', 'Utc').ToLocalTime()
$trigger = New-ScheduledTaskTrigger -Daily -At $at
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 7 -Minutes 45)
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File $file"
Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
$t = Get-ScheduledTask -TaskName $name
"{0}: {1}, user={2}, logon={3}, run={4}, multiple={5}, start={6}" -f $name, $t.State, $t.Principal.UserId, $t.Principal.LogonType,
    $t.Principal.RunLevel, $t.Settings.MultipleInstances, $t.Triggers[0].StartBoundary
