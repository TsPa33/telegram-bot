#Requires -Version 5.1
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Package,
    [string]$Reference,
    [string]$PreparedAleto,
    [string]$OracleCaptures,
    [string]$Python = 'python.exe'
)

$ErrorActionPreference = 'Stop'
$scripts = Split-Path -Parent $PSScriptRoot
$source = (Resolve-Path -LiteralPath $Package).Path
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
    & $Python (Join-Path $scripts 'release_master_catalogue.py') $Reference $source $PreparedAleto --tunnel-port 55436
    if ($LASTEXITCODE -ne 0) { throw 'Consolidated read-only dry-run failed.' }
    if ($OracleCaptures) {
        & railway run --project ff2f3a14-2ffa-49ba-9b9d-9889ce98da5d --environment warehouse-staging --service confident-sparkle --no-local -- $Python (Join-Path $scripts 'capture_master_catalogue_oracle.py') $OracleCaptures
        if ($LASTEXITCODE -ne 0) { throw 'Some Oracle acceptance captures were unavailable.' }
    }
} finally {
    $env:WAREHOUSE_DATABASE_URL = $previousUrl
    $env:WAREHOUSE_ENV = $previousEnvironment
    $env:RAILWAY_ENVIRONMENT_NAME = $previousRailwayEnvironment
    if (Test-Path -LiteralPath $temp) {
        Remove-Item -LiteralPath $temp -Recurse -Force
    }
}
