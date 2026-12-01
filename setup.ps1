<#
.SYNOPSIS
    Generates .env files with random secrets and starts Firefly III and Receipt Wrangler.

.DESCRIPTION
    Existing .env files are never overwritten: the Firefly III database password
    cannot be changed after the first start, and the Receipt Wrangler ENCRYPTION_KEY
    is required to read existing data.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\setup.ps1

.EXAMPLE
    .\setup.ps1 -TimeZone 'Europe/Berlin'
#>
param([string]$TimeZone = 'Europe/Copenhagen')
$ErrorActionPreference = 'Stop'

function New-Secret([int]$n) {
    $chars = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789'
    $bytes = New-Object byte[] $n
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    -join ($bytes | ForEach-Object { $chars[$_ % 62] })
}
function Write-Lf([string]$path, [string[]]$lines) {
    [IO.File]::WriteAllText($path, (($lines -join "`n") + "`n"))   # UTF-8 without BOM, LF line endings
}

$root = $PSScriptRoot
$ff = Join-Path $root 'firefly-iii'
$rw = Join-Path $root 'receipt-wrangler'

# --- Firefly III ---
if (Test-Path "$ff\.env") {
    Write-Host 'firefly-iii\.env already exists, leaving it unchanged (the database password cannot change after the first start).'
} else {
    $dbPass = New-Secret 24
    $env = (Get-Content "$ff\env.template") `
        -replace '^APP_KEY=.*', "APP_KEY=$(New-Secret 32)" `
        -replace '^DB_PASSWORD=.*', "DB_PASSWORD=$dbPass" `
        -replace '^STATIC_CRON_TOKEN=.*', "STATIC_CRON_TOKEN=$(New-Secret 32)" `
        -replace '^APP_URL=.*', 'APP_URL=http://localhost:8081' `
        -replace '^TZ=.*', "TZ=$TimeZone"
    Write-Lf "$ff\.env" $env
    $db = (Get-Content "$ff\db.env.template") -replace '^MYSQL_PASSWORD=.*', "MYSQL_PASSWORD=$dbPass"
    Write-Lf "$ff\.db.env" $db
    Write-Host 'Created firefly-iii\.env and firefly-iii\.db.env'
}

# --- Receipt Wrangler ---
if (Test-Path "$rw\.env") {
    Write-Host 'receipt-wrangler\.env already exists, leaving it unchanged.'
} else {
    $env = (Get-Content "$rw\env.template") `
        -replace '__SECRET_KEY__', (New-Secret 48) `
        -replace '__ENCRYPTION_KEY__', (New-Secret 32)
    Write-Lf "$rw\.env" $env
    Write-Host 'Created receipt-wrangler\.env'
}

# --- Start services ---
foreach ($dir in @($ff, $rw)) {
    Write-Host "`n>>> docker compose up -d in $dir"
    Push-Location $dir
    try { docker compose up -d --pull=always } finally { Pop-Location }
}

Write-Host "`nDone. The services will be available in 1-2 minutes:"
Write-Host '  Firefly III:      http://localhost:8081'
Write-Host '  Receipt Wrangler: http://localhost:8080'
