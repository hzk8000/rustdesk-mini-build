#Requires -Version 5.1
#Requires -RunAsAdministrator
[CmdletBinding()]
param([switch]$PurgeConfig, [switch]$RemoveInstallDir)

$ErrorActionPreference = 'Stop'
$exe = Join-Path $PSScriptRoot 'rustdesk-mini-host.exe'
$options = @('--uninstall')
if ($PurgeConfig) { $options += '--purge-config' }
if ($RemoveInstallDir) { $options += '--remove-install-dir' }
$proc = Start-Process -FilePath $exe -ArgumentList $options -NoNewWindow -Wait -PassThru
if ($proc.ExitCode -ne 0) {
    throw "RustDeskMiniSvc 卸载失败，退出码 $($proc.ExitCode)"
}
Write-Host '卸载完成。请按需移除手动添加的防火墙规则。'
