#Requires -Version 5.1
#Requires -RunAsAdministrator
[CmdletBinding()]
param([switch]$ForceConfig)

$ErrorActionPreference = 'Stop'
$exe = Join-Path $PSScriptRoot 'rustdesk-mini-host.exe'
$options = @('--install', '--prompt-if-needed')
if ($ForceConfig) { $options += '--force-config' }
Write-Host '首次设置永久密码时输入不回显。以下防火墙命令仅供参考，请按实际监听地址和白名单调整。'
$proc = Start-Process -FilePath $exe -ArgumentList $options -NoNewWindow -Wait -PassThru
if ($proc.ExitCode -ne 0) {
    throw "RustDeskMiniSvc 安装失败，退出码 $($proc.ExitCode)"
}
Write-Host "服务已注册并保持停止。请检查 $env:ProgramData\rustdesk-mini\config.toml 和防火墙配置，再执行 Start-Service RustDeskMiniSvc。"
