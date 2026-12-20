#Requires -Version 5.1
#Requires -RunAsAdministrator
[CmdletBinding()]
param([switch]$PurgeConfig, [switch]$RemoveInstallDir)

$ErrorActionPreference = 'Stop'
$service = 'RustDeskMiniSvc'
$installDir = Join-Path $env:ProgramFiles 'rustdesk-mini'
$exe = Join-Path $installDir 'rustdesk-mini-host.exe'
$configDir = Join-Path $env:ProgramData 'rustdesk-mini'

if (Get-Service -Name $service -ErrorAction SilentlyContinue) {
    Stop-Service -Name $service
    & sc.exe delete $service
    if ($LASTEXITCODE -ne 0) {
        throw "sc.exe delete $service 失败，退出码: $LASTEXITCODE"
    }
}
Get-CimInstance Win32_Process -Filter "Name='rustdesk-mini-host.exe'" |
    Where-Object { $_.ExecutablePath -eq $exe -and $_.CommandLine -match '\s--tray\s*$' } |
    ForEach-Object {
        $process = Get-Process -Id $_.ProcessId -ErrorAction SilentlyContinue
        if ($process -and $process.Path -eq $exe) {
            [void]$process.CloseMainWindow()
            if (!$process.WaitForExit(5000)) { Stop-Process -InputObject $process -Force }
        }
    }

function Remove-MiniDirectory([string]$Path) {
    if (!(Test-Path -LiteralPath $Path)) { return }
    if ((Get-Item -LiteralPath $Path -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw "拒绝重解析点 $Path"
    }
    Remove-Item -LiteralPath $Path -Recurse -Force
}
if ($PurgeConfig) { Remove-MiniDirectory $configDir }
if ($RemoveInstallDir) { Remove-MiniDirectory $installDir }
Write-Host '卸载完成。请按需移除手动添加的防火墙规则。'
