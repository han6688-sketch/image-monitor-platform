# 更新「视频生成中台」看板程序并重启看板生成器
# 只动 dashboard.py 与看板进程，不碰接单 worker、不碰 ComfyUI、不打断生成
$ErrorActionPreference = 'SilentlyContinue'
$stamp   = Get-Date -Format 'MMdd-HHmmss'
$monitor = '\\192.168.202.11\设计素材交付专用\素材Agent\_监控'
$report  = Join-Path $monitor ("诊断\更新看板-{0}-{1}.txt" -f $env:COMPUTERNAME, $stamp)
$lines   = New-Object System.Collections.ArrayList
function W($s) { Write-Host $s; [void]$lines.Add([string]$s) }

function Test-Admin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    return (New-Object Security.Principal.WindowsPrincipal($id)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

Write-Host ''
Write-Host '  更新看板程序（不动接单进程与 ComfyUI）' -ForegroundColor Cyan
Write-Host ''

if (-not (Test-Admin)) {
    Write-Host '  需要管理员权限才能替换文件并重启计划任务，正在提权...' -ForegroundColor Yellow
    Start-Process powershell.exe -Verb RunAs -ArgumentList @(
        '-NoProfile', '-ExecutionPolicy', 'Bypass', '-NoExit', '-File', ('"' + $PSCommandPath + '"')
    )
    exit
}

$src = Join-Path $PSScriptRoot 'dashboard.py'
if (-not (Test-Path $src)) {
    W '[错误] 缺少 dashboard.py，请把整个「更新看板」文件夹一起复制过来'
    Read-Host '按回车关闭'
    exit 1
}
$srcHash = (Get-FileHash $src -Algorithm MD5).Hash
W ("包内 dashboard.py 指纹: " + $srcHash.Substring(0, 8))

# ---------- 1. 找到 worker 目录并替换 ----------
$dirs = @(@('C:\comfy-worker', 'D:\comfy-worker', 'E:\comfy-worker') |
         Where-Object { Test-Path (Join-Path $_ 'dashboard.py') })
if (-not $dirs.Count) {
    W '[错误] 没找到含 dashboard.py 的 worker 目录（C/D/E:\comfy-worker）'
    Read-Host '按回车关闭'
    exit 1
}
W ("worker 目录: " + ($dirs -join ' , '))

$changed = 0
foreach ($d in $dirs) {
    $dst = Join-Path $d 'dashboard.py'
    $h = (Get-FileHash $dst -Algorithm MD5).Hash
    if ($h -eq $srcHash) {
        W ("  [跳过] $dst 已是最新")
        continue
    }
    Copy-Item $dst ("$dst.bak-$stamp") -Force
    Copy-Item $src $dst -Force
    $h2 = (Get-FileHash $dst -Algorithm MD5).Hash
    if ($h2 -eq $srcHash) {
        W ("  [已更新] $dst  ($($h.Substring(0,8)) -> $($h2.Substring(0,8)))")
        $changed++
    } else {
        W ("  [失败] $dst 覆盖后指纹仍不一致")
    }
}

# ---------- 2. 重启看板生成器 ----------
Stop-ScheduledTask -TaskName 'ComfyDashboard'
Start-Sleep -Seconds 2
$killed = 0
@(Get-CimInstance Win32_Process -Filter "Name like 'python%'" |
  Where-Object { $_.CommandLine -match 'dashboard\.py' }) | ForEach-Object {
    Stop-Process -Id $_.ProcessId -Force
    $killed++
}
W ("已结束看板进程: $killed 个")
Start-Sleep -Seconds 1
Start-ScheduledTask -TaskName 'ComfyDashboard'
Start-Sleep -Seconds 8

$dash = @(Get-CimInstance Win32_Process -Filter "Name like 'python%'" |
          Where-Object { $_.CommandLine -match 'dashboard\.py' })
$wk = @(Get-CimInstance Win32_Process -Filter "Name like 'python%'" |
        Where-Object { $_.CommandLine -match 'comfy_video_worker' })
W ("现在看板进程: $($dash.Count) 个 ｜ 接单进程: $($wk.Count) 个（接单进程不应变化）")
W '  提示：venv 的 pythonw 会有「启动器 + 实际进程」两个，看板进程 2 个属正常。'
foreach ($p in $dash) {
    $st = ''
    try { $st = ([Management.ManagementDateTimeConverter]::ToDateTime($p.CreationDate)).ToString('HH:mm:ss') } catch {}
    W ("  PID $($p.ProcessId)  启动 $st")
}

# ---------- 3. 等一版新 HTML，确认日期筛选已生成 ----------
$html = Join-Path $monitor '看板.html'
Start-Sleep -Seconds 12
if (Test-Path $html) {
    $t = Get-Content $html -Raw -Encoding UTF8
    $hasDate = $t -match "id=.fdate."
    $mt = (Get-Item $html).LastWriteTime.ToString('HH:mm:ss')
    W ("看板.html 更新时间 $mt ｜ 含日期筛选: $hasDate")
} else {
    W '看板.html 不存在'
}

# ---------- 4. 落盘报告 ----------
try {
    New-Item -ItemType Directory -Path (Split-Path $report) -Force | Out-Null
    Set-Content -Path $report -Value ($lines -join "`r`n") -Encoding UTF8
    W "报告已写入: 诊断\更新看板-$env:COMPUTERNAME-$stamp.txt"
} catch {
    W "报告写入失败: $($_.Exception.Message)"
}

W ''
if ($dash.Count -ge 1) {
    Write-Host '  完成：看板程序已更新并重启。' -ForegroundColor Green
} else {
    Write-Host '  注意：看板进程没有起来，请检查计划任务 ComfyDashboard。' -ForegroundColor Yellow
}
Read-Host '按回车关闭'
