<#
.SYNOPSIS
    Backs up Receipt Wrangler and Firefly III into a single timestamped zip archive.

.DESCRIPTION
    The archive contains:
      - configuration files (docker-compose.yml, .env, .db.env);
      - a consistent MariaDB dump of the Firefly III database;
      - Firefly III uploaded attachments;
      - the Receipt Wrangler SQLite database and receipt files.

    The destination defaults to Google Drive for desktop, then OneDrive, then D:\Backups.
    Only the newest -Keep archives are retained.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\backup.ps1

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\backup.ps1 -Dest "E:\Backups"
#>
param(
    [string]$Dest = "",   # Target folder for archives (auto-detected when empty)
    [int]$Keep = 14       # Number of most recent archives to retain
)
$ErrorActionPreference = 'Continue'
$root = $PSScriptRoot

# Google Drive for desktop mounts as a separate drive (usually G:) containing a
# "My Drive" folder. The folder name is localized, so the Russian variant is checked as well.
function Find-GoogleDrive {
    foreach ($d in Get-PSDrive -PSProvider FileSystem) {
        foreach ($name in 'My Drive', 'Мой диск') {
            $p = Join-Path $d.Root $name
            if (Test-Path $p) { return $p }
        }
    }
    return $null
}

if (-not $Dest) {
    $gd = Find-GoogleDrive
    if ($gd) { $Dest = Join-Path $gd 'Backups\ReceiptWrangler-Firefly' }
    elseif ($env:OneDrive) { $Dest = Join-Path $env:OneDrive 'Backups\ReceiptWrangler-Firefly' }
    else { $Dest = 'D:\Backups\ReceiptWrangler-Firefly' }
}
$stamp = Get-Date -Format 'yyyy-MM-dd_HH-mm'
$work  = Join-Path $env:TEMP "rwff-backup-$stamp"
New-Item -ItemType Directory -Force -Path $Dest, $work, "$work\config\firefly-iii", "$work\config\receipt-wrangler", "$work\receipt-wrangler" | Out-Null
$log = Join-Path $Dest 'backup.log'

function Log([string]$m) {
    $line = "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')  $m"
    Write-Host $line
    Add-Content -Path $log -Value $line -Encoding UTF8
}
function Check([string]$what) {
    if ($LASTEXITCODE -ne 0) { throw "$what failed (exit code $LASTEXITCODE)" }
}

$ok = $false
try {
    Log "=== Backup started -> $Dest"

    docker info 2>&1 | Out-Null
    Check 'Docker availability check (is Docker Desktop running?)'

    # --- 1. Configuration. The .env files hold the keys: without ENCRYPTION_KEY
    #        the Receipt Wrangler data cannot be decrypted.
    foreach ($f in 'docker-compose.yml', '.env', '.db.env') {
        $p = Join-Path "$root\firefly-iii" $f
        if (Test-Path $p) { Copy-Item $p "$work\config\firefly-iii\" }
    }
    foreach ($f in 'docker-compose.yml', '.env') {
        $p = Join-Path "$root\receipt-wrangler" $f
        if (Test-Path $p) { Copy-Item $p "$work\config\receipt-wrangler\" }
    }
    Log 'Configuration files copied'

    # --- 2. Firefly III: online MariaDB dump (the application keeps running)
    docker exec firefly_iii_db sh -c 'mariadb-dump --single-transaction --routines -ufirefly -p$MYSQL_PASSWORD firefly > /tmp/firefly.sql'
    Check 'Firefly database dump'
    docker cp firefly_iii_db:/tmp/firefly.sql "$work\firefly-db.sql" | Out-Null
    Check 'Firefly dump copy'
    docker exec firefly_iii_db rm -f /tmp/firefly.sql | Out-Null
    Log ("Firefly: database saved ({0:N0} KB)" -f ((Get-Item "$work\firefly-db.sql").Length / 1KB))

    # --- 3. Firefly III: uploaded attachments
    $vol = docker volume ls -q --filter name=firefly_iii_upload | Select-Object -First 1
    if ($vol) {
        # The archive is built inside a temporary container and retrieved with docker cp.
        # No Windows folder is bind-mounted, so Docker Desktop never prompts for file sharing.
        docker rm -f rwff-backup-helper 2>&1 | Out-Null
        docker run --name rwff-backup-helper -v "${vol}:/data:ro" alpine tar czf /tmp/firefly-upload.tgz -C /data . 2>&1 | Out-Null
        Check 'Firefly attachments archive'
        docker cp rwff-backup-helper:/tmp/firefly-upload.tgz "$work\firefly-upload.tgz" 2>&1 | Out-Null
        Check 'Firefly attachments copy'
        docker rm -f rwff-backup-helper 2>&1 | Out-Null
        Log "Firefly: attachments saved (volume $vol)"
    } else {
        Log 'Firefly: attachments volume not found, skipping'
    }

    # --- 4. Receipt Wrangler: SQLite database and receipt files.
    #        The container is stopped briefly so the database is copied in a consistent state.
    Push-Location "$root\receipt-wrangler"
    try {
        docker compose stop receipt-wrangler 2>&1 | Out-Null
        Check 'Receipt Wrangler stop'
        Copy-Item -Recurse -Force '.\sqlite' "$work\receipt-wrangler\sqlite"
        Copy-Item -Recurse -Force '.\data'   "$work\receipt-wrangler\data"
    } finally {
        docker compose start receipt-wrangler 2>&1 | Out-Null
        Pop-Location
    }
    $n = (Get-ChildItem "$work\receipt-wrangler\data" -Recurse -File | Measure-Object).Count
    Log "Receipt Wrangler: database and $n receipt file(s) saved, container restarted"

    # --- 5. Pack into a zip archive (tar.exe ships with Windows 10/11)
    $zip = Join-Path $Dest "backup-$stamp.zip"
    tar.exe -a -c -f "$zip" -C "$work" .
    Check 'Archive creation'
    Log ("Archive: $zip ({0:N1} MB)" -f ((Get-Item $zip).Length / 1MB))

    # --- 6. Rotate: keep only the newest $Keep archives
    Get-ChildItem $Dest -Filter 'backup-*.zip' | Sort-Object LastWriteTime -Descending |
        Select-Object -Skip $Keep | ForEach-Object { Remove-Item $_.FullName -Force; Log "Removed old archive $($_.Name)" }

    $ok = $true
    Log '=== Backup completed'
}
catch {
    Log "!!! ERROR: $($_.Exception.Message)"
}
finally {
    Remove-Item -Recurse -Force $work -ErrorAction SilentlyContinue
}
if (-not $ok) { exit 1 }
