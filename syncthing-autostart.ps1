<#
.SYNOPSIS
    Configures Syncthing to start hidden (no console window, no admin rights) at every Windows logon.

.DESCRIPTION
    Places a small VBScript launcher in the user's Startup folder and restarts
    Syncthing in the background. To remove the autostart, delete
    syncthing-hidden.vbs from the shell:startup folder.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\syncthing-autostart.ps1

.EXAMPLE
    .\syncthing-autostart.ps1 -Path "C:\Tools\syncthing\syncthing.exe"
#>
param([string]$Path = "")
$ErrorActionPreference = 'Continue'

# 1. Locate syncthing.exe
$exe = $Path
if (-not $exe) { $exe = (Get-Process syncthing -ErrorAction SilentlyContinue | Where-Object Path | Select-Object -First 1).Path }
if (-not $exe) { $exe = (Get-Command syncthing.exe -ErrorAction SilentlyContinue).Source }
if (-not $exe) {
    $places = @("$env:LOCALAPPDATA\Microsoft\WinGet\Packages", "$env:LOCALAPPDATA\Programs", "$env:ProgramFiles",
                "${env:ProgramFiles(x86)}", "$env:USERPROFILE\Downloads", "$env:USERPROFILE\Desktop", 'C:\syncthing', 'D:\')
    foreach ($p in $places) {
        if (-not (Test-Path $p)) { continue }
        $hit = Get-ChildItem $p -Recurse -Filter syncthing.exe -ErrorAction SilentlyContinue -Depth 4 | Select-Object -First 1
        if ($hit) { $exe = $hit.FullName; break }
    }
}
if (-not $exe -or -not (Test-Path $exe)) {
    Write-Host 'syncthing.exe not found. Specify it explicitly:  .\syncthing-autostart.ps1 -Path "C:\path\to\syncthing.exe"' -ForegroundColor Red
    exit 1
}
Write-Host "Syncthing: $exe"

# 2. Remove the scheduled task created by earlier versions of this script, if present
Unregister-ScheduledTask -TaskName 'Syncthing' -Confirm:$false -ErrorAction SilentlyContinue

# 3. VBScript launcher in the Startup folder; window style 0 = fully hidden.
#    Works without admin rights and with Windows Terminal as the default console on Windows 11.
$startup = [Environment]::GetFolderPath('Startup')
$vbs = Join-Path $startup 'syncthing-hidden.vbs'
$q = '""'   # escaped double quote inside a VBScript string
$content = @(
    "' Starts Syncthing hidden at logon",
    'Set sh = CreateObject("WScript.Shell")',
    "sh.Run ""$q$exe$q --no-console --no-browser"", 0, False"
) -join "`r`n"
Set-Content -Path $vbs -Value $content -Encoding Unicode   # UTF-16 so that non-ASCII paths are preserved
Write-Host "Autostart entry: $vbs"

# 4. Stop any Syncthing instance attached to a terminal and start the hidden one
Get-Process syncthing -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep -Seconds 2
Start-Process wscript.exe -ArgumentList "`"$vbs`""
Start-Sleep -Seconds 6
if (Get-Process syncthing -ErrorAction SilentlyContinue) {
    Write-Host 'Done: Syncthing is running in the background and will start at every logon.' -ForegroundColor Green
    Write-Host 'Web UI: http://localhost:8384'
} else {
    Write-Host 'Syncthing did not start. Run it manually to see the error output:' -ForegroundColor Yellow
    Write-Host "  & `"$exe`" --no-browser"
}
