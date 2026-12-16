# 改图片机出片根目录（PowerShell 版 - 不依赖 Python）
param([switch]$NoRestart)
$ErrorActionPreference = 'Continue'

$NEW = '\\192.168.202.11\设计素材交付专用\素材Agent\元素库\图片区'
$OLD_SIGN = '1A新一代'
$LOG_DIR = '\\192.168.202.11\设计素材交付专用\素材Agent\_监控\诊断\改路径日志'
$MACHINE = $env:COMPUTERNAME
$script:log = @()
$script:total = 0

function L {
    param([string]$m)
    $line = '[' + (Get-Date -Format 'HH:mm:ss') + '] ' + $m
    $script:log += $line
    Write-Host $line
}

function Replace-Old {
    param($v)
    if ($v -isnot [string]) { return @($v, $false) }
    if (-not $v.Contains($OLD_SIGN)) { return @($v, $false) }
    if (-not $v.ToLowerInvariant().Contains('home')) { return @($v, $false) }
    $m = [regex]::Match($v, '^\\\\192\.168\.202\.11\\home\\[^\\]+\\[^\\]+(.*)$')
    if ($m.Success) { return @($NEW + $m.Groups[1].Value, $true) }
    $idx = $v.IndexOf($OLD_SIGN)
    if ($idx -gt 0) {
        $cut = $v.LastIndexOf('\', $idx - 1)
        if ($cut -gt 0) { return @($NEW + $v.Substring($cut), $true) }
    }
    return @($NEW, $true)
}

function Walk {
    param($obj)
    if ($null -eq $obj) { return $null }
    if ($obj -is [string]) {
        $r = Replace-Old $obj
        if ($r[1]) { $script:walkChanged++; return [string]$r[0] }
        return $obj
    }
    if ($obj -is [System.Collections.IDictionary]) {
        foreach ($k in @($obj.Keys)) { $obj[$k] = Walk $obj[$k] }
        return $obj
    }
    if ($obj -is [System.Collections.IEnumerable] -and $obj -isnot [string]) {
        for ($i = 0; $i -lt $obj.Count; $i++) { $obj[$i] = Walk $obj[$i] }
        return $obj
    }
    if ($obj.PSObject -and $obj.PSObject.Properties) {
        foreach ($p in @($obj.PSObject.Properties)) {
            try { $p.Value = Walk $p.Value } catch { }
        }
    }
    return $obj
}

function Patch-Json {
    param([string]$path)
    try {
        $raw = [System.IO.File]::ReadAllText($path, [System.Text.Encoding]::UTF8)
        $data = $raw | ConvertFrom-Json
    } catch {
        L ('  [跳过] 读不了 ' + $path + ' : ' + $_.Exception.Message)
        return
    }
    $script:walkChanged = 0
    $data = Walk $data
    if ($script:walkChanged -eq 0) { return }
    $bak = $path + '.bak-' + (Get-Date -Format 'yyyyMMdd-HHmmss')
    try {
        Copy-Item -LiteralPath $path -Destination $bak -Force
        $json = $data | ConvertTo-Json -Depth 100
        $enc = New-Object System.Text.UTF8Encoding($false)
        [System.IO.File]::WriteAllText($path, $json + "`n", $enc)
        L ('  [已改] ' + $path + '  (替换 ' + $script:walkChanged + ' 处)')
        L ('         备份: ' + $bak)
        $script:total += $script:walkChanged
    } catch {
        L ('  [失败] 写入 ' + $path + ' : ' + $_.Exception.Message)
    }
}

function Flush-Log {
    try {
        New-Item -ItemType Directory -Path $LOG_DIR -Force | Out-Null
        $p = Join-Path $LOG_DIR ($MACHINE + '.txt')
        $content = '===== ' + (Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + ' =====`n' + ($script:log -join "`n") + "`n"
        $enc = New-Object System.Text.UTF8Encoding($false)
        [System.IO.File]::AppendAllText($p, $content, $enc)
        Write-Host ('日志已上报: ' + $p)
    } catch {
        Write-Host ('日志上报失败: ' + $_.Exception.Message)
    }
}

L ('=== 开始改根目录: ' + $MACHINE + ' ===')
L ('目标: ' + $NEW)

$dirs = @()
foreach ($letter in 'CDEFGHIJKLMNOPQRSTUVWXYZ'.ToCharArray()) {
    foreach ($name in @('comfy-worker', 'comfy-worker-master')) {
        $p = $letter + ':\' + $name
        if (Test-Path -LiteralPath $p -PathType Container) { $dirs += $p }
    }
}
L ('扫描到 worker 目录: ' + ($dirs -join ', '))
if ($dirs.Count -eq 0) {
    L '[错误] 没找到 comfy-worker 目录'
    Flush-Log
    exit 1
}

foreach ($base in $dirs) {
    L ('[目录] ' + $base)
    foreach ($name in @('config.json', 'img_config.json', 'img_config.local.json')) {
        $p = Join-Path $base $name
        if (Test-Path -LiteralPath $p -PathType Leaf) { Patch-Json $p }
    }
    $wf = Join-Path $base 'api_workflows'
    if (Test-Path -LiteralPath $wf -PathType Container) {
        foreach ($f in Get-ChildItem -LiteralPath $wf -Filter '*.json' -File) { Patch-Json $f.FullName }
    }
}
L ('=== 完成，共替换 ' + $script:total + ' 处 ===')
if ($script:total -eq 0) { L '提示: 一处都没改。可能已经是新路径，或脚本跑在了错误的机器上。' }
Flush-Log

if (-not $NoRestart) {
    Write-Host ''
    Write-Host 'Step 2: restarting worker (UAC prompt may appear, click Yes)...'
    try {
        $src = Join-Path $PSScriptRoot 'restart_worker.ps1'
        $dst = Join-Path $env:TEMP 'restart_worker_copy.ps1'
        Copy-Item -LiteralPath $src -Destination $dst -Force
        $proc = Start-Process powershell -Verb RunAs -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $dst) -PassThru -Wait
        Write-Host ('重启脚本已执行 (exit ' + $proc.ExitCode + ')')
    } catch {
        Write-Host ('重启步骤跳过/失败: ' + $_.Exception.Message)
    }
}
Write-Host ''
Write-Host 'Done. Check heartbeat in ~30s.'
