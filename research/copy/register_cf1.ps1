# Registers CF1, filtered consensus (docs/MEME.md section 24), as the scheduled task "CF1". Run from an ADMINISTRATOR
# PowerShell (an S4U "run whether logged on or not" task needs it). Runs as WILLPC\Willr, RunLevel Limited, no stored
# password. Safe to re-run: -Force replaces the task. Never starts or stops it.
#
# First, once (pin the clone to the merged commit; never the live folder):
#   git clone https://github.com/WILL4STRK/trading-desk-public.git C:\Trading\cf1\repo
#   git -C C:\Trading\cf1\repo checkout --detach <sha>
# Then:
#   powershell -NoProfile -ExecutionPolicy Bypass -File C:\Trading\cf1\repo\research\copy\register_cf1.ps1
$ErrorActionPreference = 'Stop'
$user = 'WILLPC\Willr'
$file = 'C:\Trading\cf1\repo\research\copy\run_cf1.ps1'
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType S4U -RunLevel Limited
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File $file"
# Boot (1 min delay) + every 5 minutes, indefinitely. IgnoreNew: a repeat never starts a second runner.
$boot = New-ScheduledTaskTrigger -AtStartup; $boot.Delay = 'PT1M'
$rep  = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 5)
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable
Register-ScheduledTask -TaskName 'CF1' -Action $action -Trigger @($boot, $rep) -Principal $principal -Settings $settings -Force | Out-Null
$t = Get-ScheduledTask -TaskName 'CF1'
"CF1: {0}, user={1}, logon={2}, run={3}, multiple={4}, triggers={5}" -f $t.State, $t.Principal.UserId, $t.Principal.LogonType,
    $t.Principal.RunLevel, $t.Settings.MultipleInstances, (($t.Triggers | ForEach-Object { $_.CimClass.CimClassName -replace 'MSFT_Task', '' }) -join '+')
