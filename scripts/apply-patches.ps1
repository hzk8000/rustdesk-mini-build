#!/usr/bin/env pwsh
<#
.SYNOPSIS
    拉取锁定版本的 RustDesk 上游源码，严格校验主仓与 libs/hbb_common 提交哈希，
    并按顺序校验和应用 patches/hbb_common 与 patches/rustdesk 中的 Git Patch 队列。
#>
[CmdletBinding()]
param(
    [Parameter()]
    [string]$UpstreamDir = "upstream-src",

    [Parameter()]
    [string]$UpstreamEnv = "",

    [Parameter()]
    [string]$PatchesDir = "",

    [Parameter()]
    [switch]$CheckOnly,

    [Parameter()]
    [switch]$SkipClone
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
if ([string]::IsNullOrWhiteSpace($UpstreamEnv)) {
    $UpstreamEnv = Join-Path $RepoRoot "upstream.env"
}
if ([string]::IsNullOrWhiteSpace($PatchesDir)) {
    $PatchesDir = Join-Path $RepoRoot "patches"
}

function Invoke-Git {
    param(
        [Parameter(Mandatory = $true)]
        [string[]]$Arguments,
        [Parameter()]
        [string]$WorkingDirectory = ""
    )

    if (-not [string]::IsNullOrWhiteSpace($WorkingDirectory)) {
        $output = & git -C $WorkingDirectory @Arguments 2>&1
    } else {
        $output = & git @Arguments 2>&1
    }
    $exitCode = $LASTEXITCODE
    return [PSCustomObject]@{
        ExitCode = $exitCode
        Output   = ($output -join [Environment]::NewLine).Trim()
    }
}

function Read-EnvFile {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Path
    )

    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        throw "未找到上游基线配置文件: $Path"
    }

    $map = @{}
    foreach ($rawLine in Get-Content -LiteralPath $Path -Encoding UTF8) {
        $line = $rawLine.Trim()
        if ([string]::IsNullOrWhiteSpace($line) -or $line.StartsWith("#")) {
            continue
        }
        $idx = $line.IndexOf("=")
        if ($idx -lt 1) {
            continue
        }
        $key = $line.Substring(0, $idx).Trim()
        $val = $line.Substring($idx + 1).Trim()
        if (($val.StartsWith('"') -and $val.EndsWith('"')) -or ($val.StartsWith("'") -and $val.EndsWith("'"))) {
            $val = $val.Substring(1, $val.Length - 2)
        }
        $map[$key] = $val
    }
    return $map
}

function Apply-PatchQueue {
    param(
        [Parameter(Mandatory = $true)]
        [string]$QueueName,
        [Parameter(Mandatory = $true)]
        [string]$PatchFolder,
        [Parameter(Mandatory = $true)]
        [string]$TargetRepoDir,
        [Parameter()]
        [switch]$CheckOnlyMode
    )

    if (-not (Test-Path -LiteralPath $PatchFolder -PathType Container)) {
        Write-Host "[INFO] Patch 目录不存在，跳过 [$QueueName]: $PatchFolder"
        return 0
    }

    $patchFiles = @(Get-ChildItem -LiteralPath $PatchFolder -Filter "*.patch" -File |
        Sort-Object -Property { $_.Name } -CaseSensitive)

    if ($patchFiles.Count -eq 0) {
        Write-Host "[INFO] [$QueueName] 暂无 .patch 文件，跳过: $PatchFolder"
        return 0
    }

    $appliedCount = 0
    foreach ($patch in $patchFiles) {
        $patchPath = $patch.FullName
        Write-Host "[PATCH] [$QueueName] 校验: $($patch.Name)"
        $checkRes = Invoke-Git -WorkingDirectory $TargetRepoDir -Arguments @("apply", "--check", "--verbose", $patchPath)
        if ($checkRes.ExitCode -ne 0) {
            Write-Error "[FAIL] [$QueueName] Patch 校验失败: $($patch.Name)`n路径: $patchPath`n错误详情:`n$($checkRes.Output)"
            exit 1
        }

        if (-not $CheckOnlyMode) {
            Write-Host "[PATCH] [$QueueName] 应用: $($patch.Name)"
            $applyRes = Invoke-Git -WorkingDirectory $TargetRepoDir -Arguments @("apply", "--verbose", $patchPath)
            if ($applyRes.ExitCode -ne 0) {
                Write-Error "[FAIL] [$QueueName] Patch 应用失败: $($patch.Name)`n路径: $patchPath`n错误详情:`n$($applyRes.Output)"
                exit 1
            }
        }
        $appliedCount++
    }
    return $appliedCount
}

# 1. 读取并校验 upstream.env
$envMap = Read-EnvFile -Path $UpstreamEnv
$requiredKeys = @("UPSTREAM_REPO", "UPSTREAM_TAG", "UPSTREAM_COMMIT", "HBB_COMMON_COMMIT")
foreach ($k in $requiredKeys) {
    if (-not $envMap.ContainsKey($k) -or [string]::IsNullOrWhiteSpace($envMap[$k])) {
        Write-Error "[FAIL] upstream.env 缺少必要字段: $k"
        exit 1
    }
}

$UpstreamRepo    = $envMap["UPSTREAM_REPO"]
$UpstreamTag     = $envMap["UPSTREAM_TAG"]
$UpstreamCommit  = $envMap["UPSTREAM_COMMIT"]
$HbbCommonCommit = $envMap["HBB_COMMON_COMMIT"]

Write-Host "[INFO] 上游基线配置:"
Write-Host "       UPSTREAM_REPO     = $UpstreamRepo"
Write-Host "       UPSTREAM_TAG      = $UpstreamTag"
Write-Host "       UPSTREAM_COMMIT   = $UpstreamCommit"
Write-Host "       HBB_COMMON_COMMIT = $HbbCommonCommit"
Write-Host "       UPSTREAM_DIR      = $UpstreamDir"

# 2. 克隆或复用已有本地上游目录
if (-not (Test-Path -LiteralPath $UpstreamDir -PathType Container)) {
    if ($SkipClone) {
        Write-Error "[FAIL] 指定了 -SkipClone，但目录不存在: $UpstreamDir"
        exit 1
    }

    Write-Host "[INFO] 正在拉取上游仓库 tag=$UpstreamTag ..."
    $cloneRes = Invoke-Git -Arguments @("clone", "--depth", "1", "--branch", $UpstreamTag, $UpstreamRepo, $UpstreamDir)
    if ($cloneRes.ExitCode -ne 0) {
        Write-Error "[FAIL] 克隆上游仓库失败:`n$($cloneRes.Output)"
        exit 1
    }

    Write-Host "[INFO] 正在初始化子模块 libs/hbb_common ..."
    $subRes = Invoke-Git -WorkingDirectory $UpstreamDir -Arguments @("submodule", "update", "--init", "--depth", "1", "libs/hbb_common")
    if ($subRes.ExitCode -ne 0) {
        Write-Host "[WARN] 浅克隆子模块失败，回退完整初始化 libs/hbb_common ..."
        $subRes = Invoke-Git -WorkingDirectory $UpstreamDir -Arguments @("submodule", "update", "--init", "libs/hbb_common")
        if ($subRes.ExitCode -ne 0) {
            Write-Error "[FAIL] 初始化子模块 libs/hbb_common 失败:`n$($subRes.Output)"
            exit 1
        }
    }
} else {
    Write-Host "[INFO] 检测到已有上游目录，跳过克隆: $UpstreamDir"
}

$ResolvedUpstreamDir = (Resolve-Path -LiteralPath $UpstreamDir).Path
$HbbCommonDir = Join-Path $ResolvedUpstreamDir (Join-Path "libs" "hbb_common")

if (-not (Test-Path -LiteralPath $HbbCommonDir -PathType Container)) {
    Write-Error "[FAIL] 未找到子模块目录: $HbbCommonDir（请确认已初始化 libs/hbb_common 子模块）"
    exit 1
}

# 3. 严格校验主仓与 libs/hbb_common 的 commit SHA
$headRes = Invoke-Git -WorkingDirectory $ResolvedUpstreamDir -Arguments @("rev-parse", "HEAD")
if ($headRes.ExitCode -ne 0) {
    Write-Error "[FAIL] 无法读取主仓 HEAD: $($headRes.Output)"
    exit 1
}
$actualUpstreamCommit = $headRes.Output
if ($actualUpstreamCommit -ne $UpstreamCommit) {
    Write-Error "[FAIL] 上游主仓 commit 不匹配！`n期望: $UpstreamCommit`n实际: $actualUpstreamCommit"
    exit 1
}
Write-Host "[PASS] 上游主仓 commit 校验通过: $actualUpstreamCommit"

$hbbRes = Invoke-Git -WorkingDirectory $HbbCommonDir -Arguments @("rev-parse", "HEAD")
if ($hbbRes.ExitCode -ne 0) {
    Write-Error "[FAIL] 无法读取 libs/hbb_common HEAD: $($hbbRes.Output)"
    exit 1
}
$actualHbbCommit = $hbbRes.Output
if ($actualHbbCommit -ne $HbbCommonCommit) {
    Write-Error "[FAIL] 子模块 libs/hbb_common commit 不匹配！`n期望: $HbbCommonCommit`n实际: $actualHbbCommit"
    exit 1
}
Write-Host "[PASS] 子模块 libs/hbb_common commit 校验通过: $actualHbbCommit"

# 4. 依次校验并应用 hbb_common 与主仓 patch 队列
$hbbPatchesDir = Join-Path $PatchesDir "hbb_common"
$rustdeskPatchesDir = Join-Path $PatchesDir "rustdesk"

$hbbCount = Apply-PatchQueue -QueueName "hbb_common" -PatchFolder $hbbPatchesDir -TargetRepoDir $HbbCommonDir -CheckOnlyMode:$CheckOnly
$mainCount = Apply-PatchQueue -QueueName "rustdesk" -PatchFolder $rustdeskPatchesDir -TargetRepoDir $ResolvedUpstreamDir -CheckOnlyMode:$CheckOnly

$modeText = if ($CheckOnly) { "仅校验 (--check)" } else { "校验并应用" }
Write-Host "[DONE] Patch 队列处理完成（模式: $modeText）：hbb_common=$hbbCount，rustdesk=$mainCount"
exit 0
