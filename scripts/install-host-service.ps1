#Requires -Version 5.1
#Requires -RunAsAdministrator
[CmdletBinding()]
param([switch]$ForceConfig)

$ErrorActionPreference = 'Stop'
$service = 'RustDeskMiniSvc'
$installDir = Join-Path $env:ProgramFiles 'rustdesk-mini'
$exe = Join-Path $installDir 'rustdesk-mini-host.exe'
$configDir = Join-Path $env:ProgramData 'rustdesk-mini'
$config = Join-Path $configDir 'config.toml'
if ($env:RUSTDESK_MINI_CONFIG) { throw '请先移除 RUSTDESK_MINI_CONFIG 环境变量。' }

function Assert-NativeSuccess([string]$Action) {
    if ($LASTEXITCODE -ne 0) {
        throw "$Action 失败，退出码: $LASTEXITCODE"
    }
}

function Invoke-ScRaw([string]$Arguments) {
    $proc = Start-Process -FilePath 'sc.exe' -ArgumentList $Arguments -Wait -NoNewWindow -PassThru
    if ($proc.ExitCode -ne 0) {
        throw "sc.exe $Arguments 失败，退出码: $($proc.ExitCode)"
    }
}

function Set-PrivateConfigAcl([string]$Path) {
    $item = Get-Item -LiteralPath $Path -Force
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "拒绝重解析点 $Path" }
    $acl = Get-Acl -LiteralPath $Path
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($rule in $acl.Access) { $acl.RemoveAccessRuleSpecific($rule) }
    $admins = New-Object Security.Principal.SecurityIdentifier('S-1-5-32-544')
    $acl.SetOwner($admins)
    $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($admins, 'FullControl', 'Allow')))
    Set-Acl -LiteralPath $Path -AclObject $acl
    $rights = if ($item.PSIsContainer) { '(OI)(CI)F' } else { 'F' }
    & icacls.exe $Path /inheritance:r /grant:r "*S-1-5-18:$rights" "*S-1-5-32-544:$rights"
    Assert-NativeSuccess "icacls.exe 设置 $Path ACL"
}

$source = Get-Item "$PSScriptRoot/rustdesk-mini-host.exe"
$example = Get-Item "$PSScriptRoot/config.example.toml"
foreach ($path in $installDir,$configDir,$exe,$config) {
    $item = Get-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue
    if ($item -and ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw "拒绝重解析点 $path" }
}
$existing = Get-Service -Name $service -ErrorAction SilentlyContinue
if ($existing) { Stop-Service -Name $service }
New-Item -ItemType Directory -Path $installDir,$configDir -Force | Out-Null
Set-PrivateConfigAcl $configDir
Copy-Item -LiteralPath $source.FullName -Destination $exe -Force
$initialize = $ForceConfig -or !(Test-Path -LiteralPath $config)
if ($initialize) { Copy-Item -LiteralPath $example.FullName -Destination $config -Force }
Set-PrivateConfigAcl $config
if ($initialize) {
    Write-Host '初始化永久密码，输入时不回显。'
    & $exe --set-password
    Assert-NativeSuccess '设置永久密码'
    Set-PrivateConfigAcl $config
}
& $exe --check-config
Assert-NativeSuccess '校验受控端配置与 ACL'

$operation = if ($existing) { 'config' } else { 'create' }
$binPathArg = '\"' + $exe + '\" --service'
Invoke-ScRaw "$operation $service binPath= `"$binPathArg`" start= auto obj= LocalSystem DisplayName= `"RustDesk Mini Host`""
Invoke-ScRaw "description $service `"RustDesk Mini 单端口受控端`""
Invoke-ScRaw "failure $service reset= 86400 actions= restart/5000/restart/15000/restart/60000"
Write-Host @"
服务已注册，当前保持停止。请在首次启动或重启系统前配置防火墙。
修改 '$config' 中的内网监听地址和来源白名单，将下列示例 IP 换成实际值。
New-NetFirewallRule -DisplayName 'RustDesk Mini Block Out' -Direction Outbound -Action Block -Program '$exe' -Profile Any
New-NetFirewallRule -DisplayName 'RustDesk Mini TCP' -Direction Inbound -Action Allow -Program '$exe' -Protocol TCP -LocalPort 21118 -LocalAddress 10.0.6.2 -RemoteAddress 10.0.6.1/32 -Profile Private,Domain
需要重设永久密码时执行 & '$exe' --set-password
& '$exe' --check-config
Start-Service RustDeskMiniSvc
"@
