param([switch]$Yes)

$ErrorActionPreference = "Continue"

# ---------- 定位工作目录 ----------
$Tgt = ""
foreach ($c in @("D:\comfy-worker", "E:\comfy-worker", "F:\comfy-worker", "C:\comfy-worker")) {
    if (Test-Path (Join-Path $c "comfy_video_worker.py")) { $Tgt = $c; break }
}
if (-not $Tgt) {
    Write-Host "  [错] 找不到 comfy-worker 工作目录（D:\comfy-worker 之类）" -ForegroundColor Red
    exit 1
}

$logDir = Join-Path $Tgt "logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$transcript = Join-Path $logDir "换班.log"
$transcribing = $false
try { Start-Transcript -Path $transcript -Append -Force | Out-Null; $transcribing = $true } catch {}

function Done($code) {
    if ($transcribing) { try { Stop-Transcript | Out-Null } catch {} }
    exit $code
}
function Ok($t)   { Write-Host ("  [OK]   " + $t) -ForegroundColor Green }
function Warn($t) { Write-Host ("  [注意] " + $t) -ForegroundColor Yellow }
function Err($t)  { Write-Host ("  [错]   " + $t) -ForegroundColor Red }

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    Err "不是管理员权限"
    Write-Host "      请双击「⑤ 视频机-强行换班.bat」，它会自己申请管理员权限。" -ForegroundColor Yellow
    Done 9
}

$Instance = $env:COMPUTERNAME
$comfyUrl = "http://127.0.0.1:8188"
try {
    $cfg = Get-Content (Join-Path $Tgt "config.json") -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($cfg.runtime.instance_name) { $Instance = [string]$cfg.runtime.instance_name }
    if ($cfg.comfy.url) { $comfyUrl = [string]$cfg.comfy.url }
} catch {}

$wlog = Join-Path $Tgt "logs\comfy_video_worker.log"

function Get-Workers {
    @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
        $_.CommandLine -and $_.CommandLine -like "*comfy_video_worker.py*"
    })
}
function Comfy-Queue {
    try {
        $q = Invoke-RestMethod -Uri ($comfyUrl.TrimEnd("/") + "/queue") -TimeoutSec 3
        return (($q | ConvertTo-Json -Compress -Depth 4))
    } catch { return $null }
}

Write-Host ""
Write-Host ("  强行换班   [" + $Instance + "]") -ForegroundColor White
Write-Host ("  工作目录 " + $Tgt) -ForegroundColor DarkGray
Write-Host ("  ComfyUI  " + $comfyUrl) -ForegroundColor DarkGray
Write-Host ""

# ---------- 1. 先把代码放到位（不依赖 ① 是否点过） ----------
$src = Join-Path $PSScriptRoot "files"
if (Test-Path (Join-Path $src "task_router.py")) {
    if (-not (Test-Path (Join-Path $Tgt "_备份_分诊前"))) {
        New-Item -ItemType Directory -Force -Path (Join-Path $Tgt "_备份_分诊前") | Out-Null
    }
    Copy-Item (Join-Path $Tgt "comfy_video_worker.py") (Join-Path $Tgt "_备份_分诊前\comfy_video_worker.py") -Force -ErrorAction SilentlyContinue
    Copy-Item (Join-Path $src "task_router.py") (Join-Path $Tgt "task_router.py") -Force
    Copy-Item (Join-Path $src "comfy_video_worker.py") (Join-Path $Tgt "comfy_video_worker.py") -Force
    Ok "已把分诊代码放到 $Tgt"
} else {
    Warn "包里没找到 files\task_router.py，跳过复制，直接用现有代码重启"
}

# ---------- 2. 看它现在忙不忙 ----------
$workers = Get-Workers
Write-Host ("  当前 worker 进程数：" + $workers.Count)

$busy = $false
$q = Comfy-Queue
if ($q) {
    if ($q -match '"queue_running":\[\{') { $busy = $true }
    if ($q -match '"queue_pending":\[\{') { $busy = $true }
}

if ($busy) {
    Warn "这台机器手上还有活（ComfyUI 队列非空）"
    Write-Host "      现在重启会让这一单断掉，任务会卡在「处理中」，需要人工重排。" -ForegroundColor Yellow
    Write-Host "      更稳的做法是关掉本窗口，改用「③ 视频机-换班.bat」等它跑完。" -ForegroundColor Yellow
    Write-Host ""
    if (-not $Yes) {
        $a = Read-Host "      确实要现在强行重启吗？输入 GO 继续，其它任意键放弃"
        if ($a -ne "GO") {
            Write-Host "      已放弃，什么都没动。" -ForegroundColor DarkGray
            Done 3
        }
    }
} else {
    Ok "ComfyUI 此刻空闲，重启不会打断任务"
}

# ---------- 3. 停旧进程 ----------
$taskName = "ComfyVideoWorker"
$t = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
if ($t) { Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue; Ok "已停止计划任务 $taskName" }

foreach ($p in (Get-Workers)) {
    try { Stop-Process -Id $p.ProcessId -Force -ErrorAction Stop; Ok ("已结束 PID " + $p.ProcessId) } catch { Err ("结束不掉 PID " + $p.ProcessId) }
}
Start-Sleep -Seconds 3

$left = Get-Workers
if ($left.Count -gt 0) {
    Err ("还有 " + $left.Count + " 个进程结束不掉")
    Write-Host "      多半是以别的账户/系统身份起的。重启这台电脑，开机后双击「④ 视频机-启动.bat」。" -ForegroundColor DarkGray
    Done 4
}
Ok "旧进程已全部退出"

# 顺手清掉可能残留的「下班标记」，否则新进程干完一单就自己退了
try {
    $stateDir = Join-Path $Tgt "state"
    $cfg = Get-Content (Join-Path $Tgt "config.json") -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($cfg.runtime.state_dir) {
        $sd = [string]$cfg.runtime.state_dir
        if ([System.IO.Path]::IsPathRooted($sd)) { $stateDir = $sd } else { $stateDir = Join-Path $Tgt $sd }
    }
    Remove-Item (Join-Path $stateDir "STOP_AFTER_TASK") -Force -ErrorAction SilentlyContinue
} catch {}

# ---------- 4. 起新进程 ----------
if ($t) {
    Start-ScheduledTask -TaskName $taskName
    Ok "已启动计划任务 $taskName"
} else {
    $pyw = Join-Path $Tgt ".venv\Scripts\pythonw.exe"
    if (-not (Test-Path $pyw)) { Err "找不到 $pyw"; Done 2 }
    Start-Process -FilePath $pyw -ArgumentList "comfy_video_worker.py" -WorkingDirectory $Tgt -WindowStyle Hidden
    Ok "已直接启动 worker"
}
Start-Sleep -Seconds 12

$now = Get-Workers
if ($now.Count -eq 1) { Ok "新 worker 已起来，只有 1 个进程" }
elseif ($now.Count -eq 0) { Err "没起来，看 logs\comfy_video_worker.log 末尾" }
else { Warn ("有 " + $now.Count + " 个 worker 同时在跑，建议再执行一次本脚本") }

if (Test-Path $wlog) {
    Write-Host ""
    Write-Host "  最近 10 行日志：" -ForegroundColor DarkGray
    Get-Content $wlog -Tail 10 -Encoding UTF8 -ErrorAction SilentlyContinue | ForEach-Object { Write-Host ("    " + $_) }
}

Write-Host ""
Write-Host "  等它领到一单，日志里出现下面这行就说明分诊生效了：" -ForegroundColor Green
Write-Host "    [分诊] ... 判定=image ... 已转图片队列" -ForegroundColor Green
Write-Host "  过程记录：$transcript" -ForegroundColor DarkGray
Done 0
