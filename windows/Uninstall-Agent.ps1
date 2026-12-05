[CmdletBinding()]
param([string] $InstallRoot = 'C:\CarPot\agent-bridge')
. (Join-Path $PSScriptRoot 'Common.ps1')
$python = Get-BridgePython $InstallRoot
$marker = Join-Path $InstallRoot '.carpot-agent-bridge'
if (-not (Test-Path -LiteralPath $marker -PathType Leaf)) { throw 'No marked CarPot Bridge installation at this path.' }
if (Get-ScheduledTask -TaskName $BridgeTaskName -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $BridgeTaskName -Confirm:$false
}
Invoke-Bridge -Python $python -BridgeArgs @('stop')
Invoke-Bridge -Python $python -BridgeArgs @('hooks-remove')
Remove-Item -LiteralPath (Join-Path $InstallRoot '.venv') -Recurse
Remove-Item -LiteralPath $marker
Write-Host "CarPot Bridge uninstalled. Local queue, configuration and DPAPI key are in $BridgeState."
