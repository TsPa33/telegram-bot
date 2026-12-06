<#
.SYNOPSIS
  Запуск локального CarPot Price Worker.
.EXAMPLE
  .\Start-PriceWorker.ps1 -LocalTest                      # перевірка на цьому комп'ютері: тестова черга, Worker, один запит
  .\Start-PriceWorker.ps1 -ServerUrl https://queue.example  # перший запуск: запитає токен і ключ підпису
  .\Start-PriceWorker.ps1                                 # наступні запуски
  .\Start-PriceWorker.ps1 -External On                    # дозволити обмежений пошук у зовнішньому джерелі (Off вимикає)
  .\Start-PriceWorker.ps1 -Check                          # показати налаштування й доступність баз
  .\Start-PriceWorker.ps1 -ResetSecrets                   # ввести токен і ключ заново
#>
[CmdletBinding()]
param(
    [string]$ServerUrl,
    [string[]]$Database,
    [ValidateSet('On', 'Off')][string]$External,
    [switch]$Check,
    [switch]$ResetSecrets,
    [switch]$LocalTest,
    [string]$Request,
    [string]$HomeDir = (Join-Path $env:LOCALAPPDATA 'CarPot\PriceWorker')
)
$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = New-Object Text.UTF8Encoding $false } catch { }
$repo = Split-Path -Parent $PSScriptRoot
$utf8 = New-Object Text.UTF8Encoding $false
$configPath = Join-Path $HomeDir 'worker.json'
$secretPath = Join-Path $HomeDir 'secrets.xml'
$python = Join-Path $HomeDir 'venv\Scripts\python.exe'

function Install-Environment {
    $requirements = Join-Path $PSScriptRoot 'requirements.txt'
    $stamp = Join-Path $HomeDir 'venv\requirements.sha256'
    $wanted = (Get-FileHash $requirements -Algorithm SHA256).Hash
    if ((Test-Path $python) -and (Test-Path $stamp) -and ((Get-Content $stamp -Raw).Trim() -eq $wanted)) { return }
    if (-not (Test-Path $python)) {
        $version = $null
        foreach ($candidate in '3.11', '3.12') {
            $found = $false
            try { & py "-$candidate" -c 'pass' 2>$null; $found = ($LASTEXITCODE -eq 0) } catch { }
            if ($found) { $version = $candidate; break }
        }
        if (-not $version) { throw 'Потрібен Python 3.11 або 3.12 (python.org) разом із Python Launcher.' }
        Write-Host "Створюю середовище Python $version..."
        & py "-$version" -m venv (Join-Path $HomeDir 'venv')
        if ($LASTEXITCODE -ne 0) { throw 'Не вдалося створити середовище Python.' }
    }
    Write-Host 'Встановлюю залежності...'
    & $python -m pip install --quiet --disable-pip-version-check -r $requirements
    if ($LASTEXITCODE -ne 0) { throw 'Не вдалося встановити залежності. Перевірте інтернет і запустіть ще раз.' }
    [IO.File]::WriteAllText($stamp, $wanted, $utf8)
}

function Get-DefaultDatabase {
    # Накопичені бази Catalogue Studio та першого парсера. Відкриваються лише для читання.
    @((Join-Path $env:LOCALAPPDATA 'CarPot\LocalAleto-Qt\local_aleto.sqlite3'),
      'C:\CarPot\aleto_parser_mvp\aleto_parser_mvp\data\aleto.sqlite3') | Where-Object { Test-Path -LiteralPath $_ }
}

function Save-Config($config, $path) {
    [IO.File]::WriteAllText($path, ($config | ConvertTo-Json -Depth 5), $utf8)
}

function New-Config($url, $dataDir) {
    [ordered]@{ server_url = $url; worker_id = 'windows-1'; data_dir = $dataDir; databases = @(Get-DefaultDatabase)
                policy = [ordered]@{ external_enabled = $false }; daily_pages = 60; poll_seconds = 5 }
}

function ConvertTo-Plain([Security.SecureString]$value) {
    (New-Object Net.NetworkCredential('', $value)).Password
}

function New-Secret {
    $bytes = New-Object byte[] 32
    $random = [Security.Cryptography.RandomNumberGenerator]::Create()
    $random.GetBytes($bytes); $random.Dispose()
    -join ($bytes | ForEach-Object { $_.ToString('x2') })
}

function Invoke-LocalTest {
    $dir = Join-Path $HomeDir 'local-test'
    New-Item -ItemType Directory -Force $dir | Out-Null
    $listener = New-Object Net.Sockets.TcpListener ([Net.IPAddress]::Loopback), 0
    $listener.Start(); $port = $listener.LocalEndpoint.Port; $listener.Stop()
    $url = "http://127.0.0.1:$port"
    foreach ($name in 'PRICE_CLIENT_TOKEN', 'PRICE_AUDIT_TOKEN', 'PRICE_WORKER_TOKEN', 'PRICE_SIGNING_KEY') { Set-Item "env:$name" (New-Secret) }
    $env:PRICE_SERVER_URL = $url
    $env:PRICE_QUEUE_DATABASE = Join-Path $dir 'queue.sqlite3'
    $config = New-Config $url (Join-Path $dir 'data')
    if ($Database) { $config.databases = @($Database) }
    $config.policy.external_enabled = ($External -eq 'On')
    $testConfig = Join-Path $dir 'worker.json'
    Save-Config $config $testConfig
    if (-not $Request) { $Request = Join-Path $PSScriptRoot 'examples\request.json' }
    $requestPath = (Resolve-Path -LiteralPath $Request).Path
    $started = @()
    try {
        $started += Start-Process $python -ArgumentList "-m uvicorn --factory price_engine.server:from_environment --host 127.0.0.1 --port $port --log-level warning" `
            -WorkingDirectory $repo -PassThru -WindowStyle Hidden -RedirectStandardError (Join-Path $dir 'server.log')
        $ready = $false
        for ($i = 0; $i -lt 60 -and -not $ready; $i++) {
            try { $ready = (Invoke-WebRequest "$url/healthz" -UseBasicParsing -TimeoutSec 2).StatusCode -eq 200 } catch { Start-Sleep -Milliseconds 500 }
        }
        if (-not $ready) { throw "Тестова черга не запустилася. Журнал: $dir\server.log" }
        $started += Start-Process $python -ArgumentList "-m price_engine.worker --config `"$testConfig`"" `
            -WorkingDirectory $repo -PassThru -WindowStyle Hidden -RedirectStandardError (Join-Path $dir 'worker.log')
        Write-Host 'Черга й Worker працюють. Перший запит читає накопичені бази, це до хвилини...'
        & $python -m price_engine.client $requestPath --wait 180
        $script:code = $LASTEXITCODE
    }
    finally {
        # venv python.exe запускає дочірній процес, тому зупиняємо дерево.
        foreach ($process in $started) { if (-not $process.HasExited) { & taskkill /PID $process.Id /T /F | Out-Null } }
        foreach ($name in 'PRICE_CLIENT_TOKEN', 'PRICE_AUDIT_TOKEN', 'PRICE_WORKER_TOKEN', 'PRICE_SIGNING_KEY', 'PRICE_SERVER_URL', 'PRICE_QUEUE_DATABASE') {
            Remove-Item "env:$name" -ErrorAction SilentlyContinue
        }
    }
}

New-Item -ItemType Directory -Force $HomeDir | Out-Null
$env:PYTHONUTF8 = '1'
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:PYTHONPATH = $repo
$code = 0
Install-Environment
Push-Location $repo
try {
    if ($LocalTest) { Invoke-LocalTest }
    else {
        if (Test-Path $configPath) { $config = Get-Content $configPath -Raw -Encoding UTF8 | ConvertFrom-Json }
        else {
            if (-not $ServerUrl) { $ServerUrl = Read-Host 'Адреса сервера черги (https://...)' }
            $config = New-Config $ServerUrl.Trim() (Join-Path $HomeDir 'data') | ConvertTo-Json -Depth 5 | ConvertFrom-Json
        }
        if ($ServerUrl) { $config.server_url = $ServerUrl.Trim() }
        if ($Database) { $config.databases = @($Database) }
        if ($External) { $config.policy.external_enabled = ($External -eq 'On') }
        Save-Config $config $configPath
        if ($Check) {
            & $python -m price_engine.worker --config $configPath --check
            $code = $LASTEXITCODE
        }
        else {
            if ($ResetSecrets -or -not (Test-Path $secretPath)) {
                # Export-Clixml шифрує SecureString через DPAPI: прочитає лише цей користувач Windows на цьому комп'ютері.
                @{ token = Read-Host 'Токен Worker' -AsSecureString; key = Read-Host 'Ключ підпису' -AsSecureString } | Export-Clixml $secretPath
            }
            $secrets = Import-Clixml $secretPath
            $env:PRICE_WORKER_TOKEN = ConvertTo-Plain $secrets.token
            $env:PRICE_SIGNING_KEY = ConvertTo-Plain $secrets.key
            Write-Host 'Price Worker працює. Зупинити: Ctrl+C.'
            & $python -m price_engine.worker --config $configPath
            $code = $LASTEXITCODE
        }
    }
}
finally {
    Remove-Item env:PRICE_WORKER_TOKEN, env:PRICE_SIGNING_KEY -ErrorAction SilentlyContinue
    Pop-Location
}
exit $code
