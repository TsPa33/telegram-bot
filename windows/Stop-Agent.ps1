[CmdletBinding()]
param([string] $InstallRoot = 'C:\CarPot\agent-bridge')
. (Join-Path $PSScriptRoot 'Common.ps1')
Invoke-Bridge -Python (Get-BridgePython $InstallRoot) -BridgeArgs @('stop')
Write-Host 'CarPot Bridge stopped.'
