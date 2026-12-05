[CmdletBinding()]
param([string] $InstallRoot = 'C:\CarPot\agent-bridge')
. (Join-Path $PSScriptRoot 'Common.ps1')
$python = Get-BridgePython $InstallRoot
$status = Invoke-Bridge -Python $python -BridgeArgs @('status') | Out-String | ConvertFrom-Json
if ($status.running) { Write-Host 'CarPot Bridge is already running.'; return }
Invoke-Bridge -Python $python -BridgeArgs @('check-config')
$keyFile = Join-Path $BridgeState 'agent-key.dpapi'
$key = Get-Content -LiteralPath $keyFile | ConvertTo-SecureString
$buffer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($key)
$existing = $env:CARPOT_BRIDGE_KEY
try {
    $env:CARPOT_BRIDGE_KEY = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($buffer)
    if ($env:CARPOT_BRIDGE_KEY -cnotmatch '^[A-Za-z0-9_-]{43,128}$') { throw 'Invalid Bridge signing key.' }
    $agentArgs = '-I -m carpot_local --state "{0}" run' -f $BridgeState
    $process = Start-Process -FilePath $python -ArgumentList $agentArgs -WindowStyle Hidden -PassThru
}
finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($buffer)
    $env:CARPOT_BRIDGE_KEY = $existing
}
for ($attempt = 0; $attempt -lt 20; $attempt++) {
    Start-Sleep -Milliseconds 250
    $status = Invoke-Bridge -Python $python -BridgeArgs @('status') | Out-String | ConvertFrom-Json
    if ($status.running) { Write-Host 'CarPot Bridge started.'; return }
    if ($process.HasExited) { break }
}
throw 'CarPot Bridge did not start. Check its configuration and Get-AgentStatus.ps1.'
