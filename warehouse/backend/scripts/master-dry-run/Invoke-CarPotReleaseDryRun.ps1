#Requires -Version 5.1
[CmdletBinding()]
param(
    [string]$Package,
    [string]$PartDirectory = (Join-Path $env:USERPROFILE 'Downloads'),
    [string]$Reference,
    [string]$PreparedAleto,
    [string]$OracleCaptures,
    [string]$ResultDirectory,
    [string]$Python = 'C:/CarPot/release-venv312/Scripts/python.exe',
    [string]$Railway = 'railway.cmd'
)

$ErrorActionPreference = 'Stop'
$scripts = Split-Path -Parent $PSScriptRoot
$temp = Join-Path ([IO.Path]::GetTempPath()) ('CarPotRelease-' + [Guid]::NewGuid().ToString('N'))
$previousUrl = $env:WAREHOUSE_DATABASE_URL
$previousEnvironment = $env:WAREHOUSE_ENV
$previousRailwayEnvironment = $env:RAILWAY_ENVIRONMENT_NAME
try {
    $target = if ($previousUrl) { $previousUrl } else { $env:DATABASE_URL }
    if (-not $target -or $target -notmatch '^postgres(?:ql)?(?:\+psycopg)?://') {
        throw 'Configure DATABASE_URL for the warehouse-staging PostgreSQL tunnel first.'
    }
    $target = $target -replace '^postgres(?:ql)?(?:\+psycopg)?://', 'postgresql+psycopg://'
    if (([Uri]$target).AbsolutePath -ne '/warehouse') {
        throw 'Expected the warehouse staging database.'
    }
    $env:WAREHOUSE_DATABASE_URL = $target
    $env:WAREHOUSE_ENV = 'staging'
    $env:RAILWAY_ENVIRONMENT_NAME = 'warehouse-staging'

    New-Item -ItemType Directory -Path $temp | Out-Null
    if ($Package) {
        $source = (Resolve-Path -LiteralPath $Package).Path
    } else {
        $source = Join-Path $temp 'source-046'
        & $Python (Join-Path $scripts 'unpack_master_catalogue.py') $PartDirectory $source
        if ($LASTEXITCODE -ne 0) { throw 'Extracting the two original CarPot ZIP files failed.' }
    }
    if ($ResultDirectory) {
        New-Item -ItemType Directory -Force -Path $ResultDirectory | Out-Null
        if (-not $OracleCaptures) {
            $OracleCaptures = Join-Path $ResultDirectory ('oracle-' + [Guid]::NewGuid().ToString('N'))
        }
    }
    if (-not $Reference) {
        $Reference = Join-Path $temp 'master.sqlite3'
        & $Python (Join-Path $scripts 'prepare_master_catalogue.py') $source $Reference | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'Master Catalogue preparation failed.' }
    }
    if (-not $PreparedAleto) {
        $PreparedAleto = Join-Path $temp 'aleto'
        & $Python (Join-Path $scripts 'prepare_aleto_studio_prices.py') $source $PreparedAleto | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'Aleto preparation failed.' }
    }
    $dryRun = & $Python (Join-Path $scripts 'release_master_catalogue.py') $Reference $source $PreparedAleto --tunnel-port 55436
    if ($LASTEXITCODE -ne 0) { throw 'Consolidated read-only dry-run failed.' }
    $report = ConvertFrom-Json -InputObject ($dryRun -join [Environment]::NewLine)
    if ($report.database -ne 'warehouse' -or $report.transaction_read_only -ne $true) {
        throw 'Expected a read-only dry-run against the warehouse database.'
    }
    if ($ResultDirectory) {
        $reportPath = Join-Path $ResultDirectory 'dry-run.json'
        $dryRun | Set-Content -LiteralPath $reportPath -Encoding UTF8
    }
    $dryRun
    $captureExitCode = 0
    if ($OracleCaptures) {
        & $Railway run --project ff2f3a14-2ffa-49ba-9b9d-9889ce98da5d --environment warehouse-staging --service confident-sparkle --no-local -- $Python (Join-Path $scripts 'capture_master_catalogue_oracle.py') $OracleCaptures
        $captureExitCode = $LASTEXITCODE
    }
    if ($ResultDirectory) {
        $evidenceFiles = @($reportPath)
        if ($OracleCaptures -and (Test-Path -LiteralPath $OracleCaptures -PathType Container)) {
            $evidenceFiles += @(Get-ChildItem -LiteralPath $OracleCaptures -Filter 'oracle-*.json' -File |
                Select-Object -ExpandProperty FullName)
        }
        $bundle = Join-Path $ResultDirectory 'release-evidence.zip'
        Compress-Archive -LiteralPath $evidenceFiles -DestinationPath $bundle -Force
        Write-Output $bundle
    }
    if ($captureExitCode -ne 0) {
        throw 'Some Oracle acceptance captures were unavailable. Dry-run and available captures were saved.'
    }
} finally {
    $env:WAREHOUSE_DATABASE_URL = $previousUrl
    $env:WAREHOUSE_ENV = $previousEnvironment
    $env:RAILWAY_ENVIRONMENT_NAME = $previousRailwayEnvironment
    if (Test-Path -LiteralPath $temp) {
        Remove-Item -LiteralPath $temp -Recurse -Force
    }
}
