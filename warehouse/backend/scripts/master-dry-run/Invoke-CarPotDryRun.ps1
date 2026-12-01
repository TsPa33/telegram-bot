#Requires -Version 5.1
[CmdletBinding()]
param([string]$Psql = 'psql.exe', [switch]$Contextual)

$ErrorActionPreference = 'Stop'
$runner = (Get-Command $Psql -CommandType Application).Source
$sqlName = if ($Contextual) { 'registry-contextual.sql' } else { 'registry.sql' }
$sql = Join-Path $PSScriptRoot $sqlName
if (-not (Test-Path -LiteralPath $sql -PathType Leaf)) {
    throw "$sqlName is required next to this script."
}
if (-not $env:DATABASE_URL) {
    throw 'Set DATABASE_URL in the current process using your existing staging configuration.'
}

try {
    $uri = [Uri]$env:DATABASE_URL
    if ($uri.Scheme -notin @('postgres', 'postgresql', 'postgresql+psycopg') -or
        $uri.AbsolutePath -ne '/warehouse' -or -not $uri.UserInfo) {
        throw 'Invalid target'
    }
    $auth = $uri.UserInfo.Split([char[]]@(':'), 2, [StringSplitOptions]::None)
    $login = [Uri]::UnescapeDataString($auth[0])
    if (-not $login -or $login.StartsWith('-')) {
        throw 'Invalid user'
    }
} catch {
    throw 'DATABASE_URL must be a PostgreSQL URI for database warehouse and include a username.'
}

$previousPassword = $env:PGPASSWORD
try {
    if ($auth.Length -eq 2) {
        $env:PGPASSWORD = [Uri]::UnescapeDataString($auth[1])
    }
    $result = & $runner -X -qAt -w -h 127.0.0.1 -p 55436 -U $login -d warehouse -v ON_ERROR_STOP=1 -f $sql
    if ($LASTEXITCODE -ne 0) {
        throw 'Read-only dry-run failed. Verify the SSH tunnel and staging credentials.'
    }
    $json = ($result -join [Environment]::NewLine).Trim()
    $report = ConvertFrom-Json -InputObject $json
    if ($report.database -ne 'warehouse' -or -not $report.transaction_read_only) {
        throw 'The server response did not verify the expected read-only transaction.'
    }
    $json
} finally {
    $env:PGPASSWORD = $previousPassword
}
