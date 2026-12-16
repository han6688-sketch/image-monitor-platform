param([int]$WaitMinutes = 45)

$ErrorActionPreference = "Continue"

# ---------- 定位工作目录（不需要管理员也能做） ----------
$Tgt = ""
foreach ($c in @("D:\comfy-worker", "E:\comfy-worker", "F:\comfy-worker", "C:\comfy-worker")) {
    if (Test-Path (Join-Path $c "comfy_video_worker.py")) { $Tgt = $c; break }
}
if (-not $Tgt) {
    Write-Host "找不到 comfy-worker 工作目录（D:\comfy-worker 之类）" -ForegroundColor Red
    exit 1
}

# ---------- 全程转录：窗口闪退也能事后看到发生了什么 ----------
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

# ---------- 必须是管理员 ----------
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    Err "不是管理员权限"
    Write-Host "      请不要直接双击 ps1，改用「③ 视频机-换班.bat」，它会自己申请管理员权限。" -ForegroundColor Yellow
    Done 9
}

$Instance = $env:COMPUTERNAME
$stateDir = Join-Path $Tgt "state"
$comfyUrl = "http://127.0.0.1:8188"
try {
    $cfg = Get-Content (Join-Path $Tgt "config.json") -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($cfg.runtime.instance_name) { $Instance = [string]$cfg.runtime.instance_name }
    if ($cfg.runtime.state_dir) {
        $sd = [string]$cfg.runtime.state_dir
        if ([System.IO.Path]::IsPathRooted($sd)) { $stateDir = $sd } else { $stateDir = Join-Path $Tgt $sd }
    }
    if ($cfg.comfy.url) { $comfyUrl = [string]$cfg.comfy.url }
} catch {}
$flag = Join-Path $stateDir "STOP_AFTER_TASK"
$wlog = Join-Path $Tgt "logs\comfy_video_worker.log"

function Get-Workers {
    @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
        $_.CommandLine -and $_.CommandLine -like "*comfy_video_worker.py*"
    })
}

function Comfy-Idle {
    try {
        $q = Invoke-RestMethod -Uri ($comfyUrl.TrimEnd("/") + "/queue") -TimeoutSec 3
        return ((@($q.queue_running).Count -eq 0) -and (@($q.queue_pending).Count -eq 0))
    } catch { return $false }
}

function Window-Ready {
    if (-not (Test-Path $wlog)) { return $false }
    $tail = @(Get-Content $wlog -Tail 40 -Encoding UTF8 -ErrorAction SilentlyContinue)
    $iDone = -1; $iNew = -1
    for ($i = $tail.Count - 1; $i -ge 0; $i--) {
        $l = [string]$tail[$i]
        if ($iDone -lt 0 -and ($l -match '\[回调成功\]' -or $l -match '已转图片队列' -or $l -match '\[回调失败\]')) { $iDone = $i }
        if ($iNew -lt 0 -and $l -match '>>> 领取任务') { $iNew = $i }
        if ($iDone -ge 0 -and $iNew -ge 0) { break }
    }
    if ($iDone -lt 0) { return $false }
    if ($iNew -ge $iDone) { return $false }
    return (Comfy-Idle)
}

Write-Host ""
Write-Host ("  视频机换班   [" + $Instance + "]") -ForegroundColor White
Write-Host ("  工作目录 " + $Tgt) -ForegroundColor DarkGray
Write-Host ("  ComfyUI  " + $comfyUrl) -ForegroundColor DarkGray
Write-Host "  原则：只在这一单跑完、下一单还没领的间隙动手，绝不在任务中途砍断" -ForegroundColor DarkGray
Write-Host ""

$before = Get-Workers
Write-Host ("  当前 worker 进程数：" + $before.Count)

if ($before.Count -eq 0) {
    Warn "没有 worker 在跑，直接启动新的（不涉及换班）"
} else {
    New-Item -ItemType Directory -Force -Path $stateDir | Out-Null
    Set-Content -Path $flag -Value (Get-Date -Format "yyyy-MM-dd HH:mm:ss") -Encoding UTF8
    Write-Host "  已放「干完这单就下班」标记，等 3 分钟看它自己退不退..." -ForegroundColor Gray

    $t0 = Get-Date
    while (((Get-Date) - $t0).TotalSeconds -lt 180) {
        Start-Sleep -Seconds 3
        if ((Get-Workers).Count -eq 0) { break }
    }

    if ((Get-Workers).Count -eq 0) {
        Ok "worker 认识这个标记，做完手上的活自己退了"
    } else {
        Warn "进程没理标记（跑的是换班前的老代码），改用「盯日志抓窗口」"
        Write-Host "      第一次换班都会走到这里，正常。最多等 $WaitMinutes 分钟。" -ForegroundColor DarkGray

        $deadline = (Get-Date).AddMinutes($WaitMinutes)
        $hit = $false
        $lastNote = Get-Date
        while ((Get-Date) -lt $deadline) {
            if (Window-Ready) { $hit = $true; break }
            if (((Get-Date) - $lastNote).TotalSeconds -ge 60) {
                $left = (Get-Workers).Count
                Write-Host ("  " + (Get-Date -Format "HH:mm:ss") + "  还在忙（进程 " + $left + " 个），继续等") -ForegroundColor Gray
                $lastNote = Get-Date
            }
            Start-Sleep -Milliseconds 300
        }
        if (-not $hit) {
            Remove-Item $flag -Force -ErrorAction SilentlyContinue
            Err ("等了 " + $WaitMinutes + " 分钟没等到空隙")
            Write-Host "      已撤掉标记，什么都没动。过一会儿再双击一次即可。" -ForegroundColor DarkGray
            Done 3
        }
        Ok "抓到空隙：上一单已回调完成、ComfyUI 空闲、下一条还没领"
    }
}

$taskName = "ComfyVideoWorker"
$t = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
if ($t) { Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue; Ok "已停止计划任务 $taskName" }

foreach ($p in (Get-Workers)) {
    try { Stop-Process -Id $p.ProcessId -Force -ErrorAction Stop; Ok ("已结束 PID " + $p.ProcessId) } catch {}
}
Start-Sleep -Seconds 2
$left = Get-Workers
if ($left.Count -gt 0) {
    Remove-Item $flag -Force -ErrorAction SilentlyContinue
    Err ("还有 " + $left.Count + " 个进程结束不掉")
    Write-Host "      多半是以管理员/系统身份起的。重启这台电脑，开机后双击「④ 视频机-启动.bat」。" -ForegroundColor DarkGray
    Done 4
}

Remove-Item $flag -Force -ErrorAction SilentlyContinue
Ok "已撤掉下班标记"

if ($t) {
    Start-ScheduledTask -TaskName $taskName
    Ok "已启动计划任务 $taskName"
} else {
    $pyw = Join-Path $Tgt ".venv\Scripts\pythonw.exe"
    if (-not (Test-Path $pyw)) { Err "找不到 $pyw"; Done 2 }
    Start-Process -FilePath $pyw -ArgumentList "comfy_video_worker.py" -WorkingDirectory $Tgt -WindowStyle Hidden
    Ok "已直接启动 worker"
}
Start-Sleep -Seconds 10

$now = Get-Workers
if ($now.Count -eq 1) { Ok "worker 已起，且只有一个进程" }
elseif ($now.Count -eq 0) { Err "worker 没起来，看 logs\comfy_video_worker.log" }
else { Warn ("有 " + $now.Count + " 个 worker 同时在跑，建议再执行一次") }

if (Test-Path $wlog) {
    Write-Host ""
    Write-Host "  最近 8 行日志：" -ForegroundColor DarkGray
    Get-Content $wlog -Tail 8 -Encoding UTF8 -ErrorAction SilentlyContinue | ForEach-Object { Write-Host ("    " + $_) }
}

Write-Host ""
Write-Host "  换班完成。等它领到一单，日志里应出现： [分诊] ... 判定=image ... 已转图片队列" -ForegroundColor Green
Done 0
