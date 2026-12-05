[CmdletBinding()]
param(
    [switch] $Install,
    [switch] $SetBridgeKey,
    [switch] $SetModelKey,
    [switch] $AutoStart,
    [switch] $Stop,
    [switch] $Once
)
. (Join-Path $PSScriptRoot 'Common.ps1')
$coordState = Join-Path $env:LOCALAPPDATA 'CarPot\AgentBridgeCoordinator'
$python = Join-Path $coordState '.venv\Scripts\python.exe'
$config = Join-Path $coordState 'coordinator.json'
$bridgeKeyPath = Join-Path $coordState 'bridge-key.dpapi'
$modelKeyPath = Join-Path $coordState 'model-key.dpapi'
$taskName = 'CarPot-Coordinator-' + [Security.Principal.WindowsIdentity]::GetCurrent().User.Value

function Read-ProtectedValue([string] $Path) {
    $secured = Get-Content -LiteralPath $Path | ConvertTo-SecureString
    $buffer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secured)
    try { [Runtime.InteropServices.Marshal]::PtrToStringBSTR($buffer) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($buffer) }
}

New-Item -ItemType Directory -Path $coordState -Force | Out-Null
if ($Stop) {
    New-Item -ItemType File -Path (Join-Path $coordState 'stop') -Force | Out-Null
    return
}
if ($Install) {
    if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
        $envPath = Join-Path $coordState '.venv'
        Invoke-Native { & py -3.12 -m venv $envPath }
        if ($LASTEXITCODE -ne 0) { throw 'Python 3.12 venv creation failed.' }
    }
    $source = (Split-Path -Parent $PSScriptRoot) + '[coordinator]'
    Invoke-Native { & $python -m pip install --disable-pip-version-check $source }
    if ($LASTEXITCODE -ne 0) { throw 'Coordinator package installation failed.' }
    if (-not (Test-Path -LiteralPath $config)) {
        Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'coordinator.example.json') -Destination $config
    }
}
if ($SetBridgeKey) {
    Read-Host 'Coordinator Bridge key' -AsSecureString | ConvertFrom-SecureString |
        Set-Content -LiteralPath $bridgeKeyPath -Encoding Ascii
}
if ($SetModelKey) {
    Read-Host 'Approved Anthropic API key' -AsSecureString | ConvertFrom-SecureString |
        Set-Content -LiteralPath $modelKeyPath -Encoding Ascii
}
if ($AutoStart) {
    if (-not (Test-Path -LiteralPath $python -PathType Leaf)) { throw 'Run -Install first.' }
    $account = [Security.Principal.WindowsIdentity]::GetCurrent().Name
    $action = New-ScheduledTaskAction -Execute (Join-Path $PSHOME 'powershell.exe') -Argument (
        '-NoProfile -NonInteractive -WindowStyle Hidden -File "{0}"' -f $PSCommandPath
    )
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $account
    $identity = New-ScheduledTaskPrincipal -UserId $account -LogonType Interactive -RunLevel Limited
    $settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero)
    $taskArgs = @{TaskName=$taskName; Action=$action; Trigger=$trigger; Principal=$identity; Settings=$settings}
    Register-ScheduledTask @taskArgs -Force | Out-Null
}
if ($Install -or $SetBridgeKey -or $SetModelKey -or $AutoStart) { return }

if (-not (Test-Path -LiteralPath $python -PathType Leaf)) { throw 'Run -Install first.' }
if ((Get-Content -LiteralPath $config -Raw | ConvertFrom-Json).enabled -ne $true) {
    Write-Host 'Coordinator is disabled.'
    return
}
if (-not (Test-Path -LiteralPath $bridgeKeyPath)) {
    $bridgeKeyPath = Join-Path $BridgeState 'agent-key.dpapi'
}
$existingBridge = $env:CARPOT_BRIDGE_KEY
$existingModel = $env:CARPOT_ANTHROPIC_KEY
try {
    $env:CARPOT_BRIDGE_KEY = Read-ProtectedValue $bridgeKeyPath
    $env:CARPOT_ANTHROPIC_KEY = Read-ProtectedValue $modelKeyPath
    $options = @('--bridge-state', $BridgeState, '--state', $coordState)
    if ($Once) { $options += '--once' }
    Invoke-Native { & $python -I -m carpot_local.coordinator_worker @options }
    if ($LASTEXITCODE -ne 0) { throw 'Coordinator worker stopped with an error.' }
}
finally {
    $env:CARPOT_BRIDGE_KEY = $existingBridge
    $env:CARPOT_ANTHROPIC_KEY = $existingModel
}
