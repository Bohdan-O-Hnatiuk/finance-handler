<#
.SYNOPSIS
    (Re)creates the daily Windows scheduled task that runs backup.ps1 silently.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\register-backup-task.ps1

.EXAMPLE
    .\register-backup-task.ps1 -Time 22:30
#>
param([string]$Time = '21:00')
$ErrorActionPreference = 'Stop'

$taskName = 'Receipt Wrangler Backup'
$script = Join-Path $PSScriptRoot 'backup.ps1'
if (-not (Test-Path $script)) { throw "File not found: $script" }

# conhost --headless runs PowerShell without any visible window
$action = New-ScheduledTaskAction -Execute "$env:WINDIR\System32\conhost.exe" `
    -Argument "--headless powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$script`"" `
    -WorkingDirectory $PSScriptRoot
$trigger = New-ScheduledTaskTrigger -Daily -At $Time
# StartWhenAvailable: if the machine was off at the scheduled time, run as soon as it is back on
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Hours 1)

Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings `
    -Description 'Daily backup of Receipt Wrangler and Firefly III' | Out-Null

$t = Get-ScheduledTask -TaskName $taskName
Write-Host "Scheduled task created: daily at $Time" -ForegroundColor Green
Write-Host "Command: $($t.Actions[0].Execute) $($t.Actions[0].Arguments)"
Write-Host "Run it now to verify:  Start-ScheduledTask -TaskName `"$taskName`""
