$ErrorActionPreference = 'Stop'
$BridgeState = Join-Path $env:LOCALAPPDATA 'CarPot\AgentBridge'
$BridgeTaskName = 'CarPot-Agent-Bridge-' + [Security.Principal.WindowsIdentity]::GetCurrent().User.Value

function Get-BridgePython([string] $InstallRoot) {
    Join-Path $InstallRoot '.venv\Scripts\python.exe'
}

# Windows PowerShell 5.1 turns any stderr line of a native program into a terminating error under
# ErrorActionPreference=Stop once output is redirected (scheduled task, 2>&1, a capturing host).
# Native programs therefore run with Continue: stderr goes to the host, stdout stays in the pipeline,
# and success is judged by the exit code only.
function Invoke-Native([scriptblock] $Command) {
    $saved = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        & $Command 2>&1 | ForEach-Object {
            if ($_ -is [Management.Automation.ErrorRecord]) { Write-Host $_.ToString() } else { $_ }
        }
    }
    finally { $ErrorActionPreference = $saved }
}

function Invoke-Bridge([string] $Python, [string[]] $BridgeArgs) {
    if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
        throw 'CarPot Bridge Python is missing. Run Install-Agent.ps1.'
    }
    Invoke-Native { & $Python -I -m carpot_local --state $BridgeState @BridgeArgs }
    if ($LASTEXITCODE -ne 0) { throw 'CarPot Bridge command failed.' }
}
