[CmdletBinding()]
param(
    [string] $InstallRoot = 'C:\CarPot\agent-bridge',
    [string] $ConfigPath,
    [string] $ProjectRoot,
    [switch] $SetKey,
    [switch] $AutoStart
)
. (Join-Path $PSScriptRoot 'Common.ps1')
$InstallRoot = [IO.Path]::GetFullPath($InstallRoot)
$package = Split-Path -Parent $PSScriptRoot
$python = Get-BridgePython $InstallRoot
$config = Join-Path $BridgeState 'config.json'
$keyFile = Join-Path $BridgeState 'agent-key.dpapi'
New-Item -ItemType Directory -Path $BridgeState -Force | Out-Null
New-Item -ItemType Directory -Path $InstallRoot -Force | Out-Null

$venv = Join-Path $InstallRoot '.venv'
$marker = Join-Path $InstallRoot '.carpot-agent-bridge'
if ((Test-Path -LiteralPath $venv) -and -not (Test-Path -LiteralPath $marker)) {
    throw 'The target contains a virtual environment that is not marked as a CarPot Bridge installation.'
}
if (-not (Test-Path -LiteralPath $python)) {
    New-Item -ItemType File -Path $marker -Force | Out-Null
    Invoke-Native { & py -3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' }
    if ($LASTEXITCODE -ne 0) { throw 'Install Python 3.11 or later with the py launcher.' }
    Invoke-Native { & py -3 -m venv $venv }
    if ($LASTEXITCODE -ne 0) { throw 'Virtual environment creation failed.' }
}
else {
    Invoke-Native { & $python -I -c 'import importlib.util,sys; sys.exit(importlib.util.find_spec(''carpot_local'') is None)' }
    if ($LASTEXITCODE -eq 0) { Invoke-Bridge -Python $python -BridgeArgs @('stop') }
}

Invoke-Native { & $python -m pip install --disable-pip-version-check --quiet $package }
if ($LASTEXITCODE -ne 0) { throw 'Package installation failed.' }
$tools = Join-Path $InstallRoot 'windows'
New-Item -ItemType Directory -Path $tools -Force | Out-Null
if ([IO.Path]::GetFullPath($PSScriptRoot) -ne [IO.Path]::GetFullPath($tools)) {
    Get-ChildItem -LiteralPath $PSScriptRoot -File | Copy-Item -Destination $tools
}

if ($ConfigPath) {
    $from = (Resolve-Path -LiteralPath $ConfigPath).Path
    if ($from -ne $config) { Copy-Item -LiteralPath $from -Destination $config -Force }
}
elseif (-not (Test-Path -LiteralPath $config)) {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'config.example.json') -Destination $config
    Write-Host "Edit $config, then rerun Install-Agent.ps1 with your desired options."
    return
}
Invoke-Bridge -Python $python -BridgeArgs @('check-config')
Invoke-Bridge -Python $python -BridgeArgs @('init')

if ($SetKey -or -not (Test-Path -LiteralPath $keyFile)) {
    $secret = Read-Host 'Bridge signing key' -AsSecureString
    $secret | ConvertFrom-SecureString | Set-Content -LiteralPath $keyFile -Encoding Ascii
}
if ($ProjectRoot) {
    Invoke-Bridge -Python $python -BridgeArgs @('hooks-install', $ProjectRoot)
}
if ($AutoStart) {
    $account = [Security.Principal.WindowsIdentity]::GetCurrent().Name
    $start = Join-Path $tools 'Start-Agent.ps1'
    $action = New-ScheduledTaskAction -Execute (Join-Path $PSHOME 'powershell.exe') -Argument (
        '-NoProfile -NonInteractive -WindowStyle Hidden -File "{0}" -InstallRoot "{1}"' -f $start, $InstallRoot
    )
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $account
    $taskUser = New-ScheduledTaskPrincipal -UserId $account -LogonType Interactive -RunLevel Limited
    $taskSettings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    Register-ScheduledTask -TaskName $BridgeTaskName -Action $action -Trigger $trigger -Principal $taskUser -Settings $taskSettings -Force | Out-Null
}
Write-Host "CarPot Bridge installed in $InstallRoot."
