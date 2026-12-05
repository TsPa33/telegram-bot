$ErrorActionPreference = 'Stop'
$BridgeState = Join-Path $env:LOCALAPPDATA 'CarPot\AgentBridge'
$BridgeTaskName = 'CarPot-Agent-Bridge-' + [Security.Principal.WindowsIdentity]::GetCurrent().User.Value

function Get-BridgePython([string] $InstallRoot) {
    Join-Path $InstallRoot '.venv\Scripts\python.exe'
}

function Invoke-Bridge([string] $Python, [string[]] $BridgeArgs) {
    if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
        throw 'CarPot Bridge Python is missing. Run Install-Agent.ps1.'
    }
    & $Python -I -m carpot_local --state $BridgeState @BridgeArgs
    if ($LASTEXITCODE -ne 0) { throw 'CarPot Bridge command failed.' }
}
