# ComfyUI 节点安装：保存图片（按名字建文件夹 + 序号）
# 由 一键安装.bat 调用，不要直接双击本文件

$ErrorActionPreference = 'SilentlyContinue'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$src  = Join-Path $here 'image_save_by_name.py'
$name = 'image_save_by_name.py'

Write-Host ''
Write-Host '=== ComfyUI 节点安装：保存图片（按名字建文件夹 + 序号）===' -ForegroundColor Cyan
Write-Host ('    这台电脑：' + $env:COMPUTERNAME)
Write-Host ''

if (-not (Test-Path $src)) {
    Write-Host ('[错误] 找不到节点文件：' + $src) -ForegroundColor Red
    Write-Host '       整个文件夹要一起拷，不能只拷 bat。'
    exit 1
}

# ---------- 1. 找 ComfyUI 的 custom_nodes ----------
$found = New-Object System.Collections.ArrayList

# 1.1 正在运行的 ComfyUI（最准）
Get-CimInstance Win32_Process -Filter "Name='python.exe'" | ForEach-Object {
    if ($_.CommandLine -and $_.CommandLine -match '([A-Za-z]:\\[^"]*?)[\\/]main\.py') {
        $cn = Join-Path $matches[1] 'custom_nodes'
        if (Test-Path $cn) { [void]$found.Add($cn) }
    }
}

# 1.2 常见安装位置
foreach ($d in @('C','D','E','F','G')) {
    foreach ($sub in @('ComfyUI','comfyui','ComfyUI_windows_portable\ComfyUI')) {
        $cn = Join-Path ($d + ':\') (Join-Path $sub 'custom_nodes')
        if (Test-Path $cn) { [void]$found.Add($cn) }
    }
}

# 1.3 整合包常见结构：X:\xxx\ComfyUI-aki-vX.Y\ComfyUI\custom_nodes
if ($found.Count -eq 0) {
    Write-Host '没检测到正在运行的 ComfyUI，开始扫描磁盘（最多一两分钟）...' -ForegroundColor Yellow
    foreach ($d in @('C:\','D:\','E:\','F:\','G:\')) {
        if (-not (Test-Path $d)) { continue }
        Get-ChildItem -LiteralPath $d -Directory -Filter 'custom_nodes' -Recurse -Depth 5 -Force |
            ForEach-Object { [void]$found.Add($_.FullName) }
    }
}

$targets = @($found | Select-Object -Unique)

if ($targets.Count -eq 0) {
    Write-Host '[没找到 ComfyUI]' -ForegroundColor Red
    Write-Host '请把 ComfyUI 的 custom_nodes 完整路径粘进来，直接回车放弃：'
    $manual = Read-Host
    if ($manual -and (Test-Path $manual)) { $targets = @($manual.Trim('"')) } else { exit 1 }
}

Write-Host ('找到 ' + $targets.Count + ' 个 ComfyUI 目录：') -ForegroundColor Green
$targets | ForEach-Object { Write-Host ('  ' + $_) }
Write-Host ''

# ---------- 2. 复制 ----------
$ok = 0
$restartNeeded = 0
foreach ($cn in $targets) {
    $dst = Join-Path $cn $name
    if (Test-Path $dst) {
        $h1 = (Get-FileHash $dst -Algorithm MD5).Hash
        $h2 = (Get-FileHash $src -Algorithm MD5).Hash
        if ($h1 -eq $h2) {
            Write-Host ('  [已是最新] ' + $cn) -ForegroundColor Green
            $ok++
            continue
        }
        $bak = $dst + '.bak_' + (Get-Date -Format 'yyyyMMdd_HHmmss')
        Copy-Item $dst $bak -Force
        Write-Host ('  [旧版已备份] ' + (Split-Path $bak -Leaf)) -ForegroundColor Yellow
    }
    Copy-Item $src $dst -Force
    if (Test-Path $dst) {
        Write-Host ('  [已安装] ' + $dst) -ForegroundColor Green
        $ok++
        $restartNeeded++
    } else {
        Write-Host ('  [失败] 没写入权限：' + $cn) -ForegroundColor Red
        Write-Host '         试试右键 一键安装.bat -> 以管理员身份运行'
    }
}

if ($ok -eq 0) {
    Write-Host ''
    Write-Host '一个都没装成功，请把上面的报错发给我。' -ForegroundColor Red
    exit 1
}

Write-Host ''
Write-Host '复制完成。新节点必须重启 ComfyUI 才会加载。' -ForegroundColor Cyan

# ---------- 3. 可选：远程重启 ComfyUI ----------
$alive = $false
try {
    $r = Invoke-WebRequest -Uri 'http://127.0.0.1:8188/system_stats' -TimeoutSec 3 -UseBasicParsing
    if ($r.StatusCode -eq 200) { $alive = $true }
} catch { }

if ($alive) {
    Write-Host '检测到本机 ComfyUI 正在运行（8188 通）。' -ForegroundColor Yellow
    Write-Host '重启会中断正在跑的任务。现在重启让它生效吗？输入 y 回车确认，其它键跳过：'
    $ans = Read-Host
    if ($ans -eq 'y' -or $ans -eq 'Y') {
        try {
            Invoke-WebRequest -Uri 'http://127.0.0.1:8188/manager/reboot' -Method Post -TimeoutSec 5 -UseBasicParsing | Out-Null
            Write-Host '已发出重启指令，等 15 秒...' -ForegroundColor Yellow
            Start-Sleep -Seconds 15
        } catch {
            Write-Host '自动重启没成功（可能没装 ComfyUI-Manager），请手动关掉 ComfyUI 再打开。' -ForegroundColor Yellow
        }
    } else {
        Write-Host '已跳过重启。请手动关掉 ComfyUI 再打开。' -ForegroundColor Yellow
    }
}

# ---------- 4. 验证 ----------
Write-Host ''
Write-Host '验证（ComfyUI 重启后才会变）：' -ForegroundColor Cyan
try {
    $o = Invoke-WebRequest -Uri 'http://127.0.0.1:8188/object_info/SaveImagesByName' -TimeoutSec 5 -UseBasicParsing
    if ($o.Content.Length -gt 50) {
        Write-Host '  ✓ 节点已加载，画布双击搜索「保存图片」即可' -ForegroundColor Green
    } else {
        Write-Host '  ✗ 还没加载（返回空），说明 ComfyUI 还没重启或启动失败' -ForegroundColor Yellow
    }
} catch {
    Write-Host '  - 连不上 8188，ComfyUI 没开或还在启动，稍后自己确认' -ForegroundColor Yellow
}

Write-Host ''
Write-Host '按任意键结束。'
