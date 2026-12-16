# 对齐到 PC-2（本机标准版）
# 1) 比对文件指纹：comfy_video_worker.py / dashboard.py / 工作流 json
# 2) 检查 ComfyUI 启动参数（--reserve-vram / --cache-none）
# 3) 按 state\worker.lock 判定谁是真正持锁接单的进程，区分"持锁/残留"
# 只覆盖指纹不一致的文件；不动 config.json / state / 日志；从不杀任何进程。
# 用法：双击 对齐到本机.bat，或 powershell -ExecutionPolicy Bypass -File align_to_pc2.ps1

$ErrorActionPreference = 'Continue'

$StdDir = Join-Path $PSScriptRoot '本机标准版'
if (-not (Test-Path $StdDir)) {
    Write-Host "[ERROR] 找不到本机标准版目录：$StdDir" -ForegroundColor Red
    exit 1
}

$WorkerDir = $null
foreach ($c in @('D:\comfy-worker', 'C:\comfy-worker', 'E:\comfy-worker')) {
    if (Test-Path (Join-Path $c 'config.json')) { $WorkerDir = $c; break }
}
if (-not $WorkerDir) {
    Write-Host "[ERROR] 没找到 config.json，请确认 worker 装在 D:\comfy-worker" -ForegroundColor Red
    exit 1
}

$CfgPath = Join-Path $WorkerDir 'config.json'
$Cfg = Get-Content $CfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
$Instance = $Cfg.runtime.instance_name
$WorkflowLocal = $Cfg.comfy.workflow
$MonDir = $Cfg.runtime.monitor.dir

Write-Host ""
Write-Host "==== 对齐到 PC-2（本机标准版） ====" -ForegroundColor Cyan
Write-Host "  实例名     : $Instance"
Write-Host "  Worker 目录: $WorkerDir"
Write-Host "  工作流     : $WorkflowLocal"
Write-Host ""

function Get-Md5($path) {
    if (Test-Path $path) { return (Get-FileHash $path -Algorithm MD5).Hash.ToLower() }
    return ''
}

$Targets = @(
    @{ Name = 'comfy_video_worker.py'; Src = (Join-Path $StdDir 'comfy_video_worker.py'); Dst = (Join-Path $WorkerDir 'comfy_video_worker.py') },
    @{ Name = 'dashboard.py';          Src = (Join-Path $StdDir 'dashboard.py');          Dst = (Join-Path $WorkerDir 'dashboard.py') },
    @{ Name = 'comfy_watchdog.py';     Src = (Join-Path $StdDir 'comfy_watchdog.py');     Dst = (Join-Path $WorkerDir 'comfy_watchdog.py') },
    @{ Name = 'start_comfyui.py';      Src = (Join-Path $StdDir 'start_comfyui.py');      Dst = (Join-Path $WorkerDir 'start_comfyui.py') },
    @{ Name = 'workflow_convert.py';   Src = (Join-Path $StdDir 'workflow_convert.py');   Dst = (Join-Path $WorkerDir 'workflow_convert.py') },
    @{ Name = '工作流 json';           Src = (Join-Path $StdDir 'workflow\minimax_h3_t2v-固定生成-精简版.json'); Dst = $WorkflowLocal }
)
# 期望指纹改成实时读标准版文件：以后只更新标准版目录，不用再改这个脚本
foreach ($t in $Targets) { $t.Ref = Get-Md5 $t.Src }

Write-Host "---- 1. 文件指纹 ----"
$Fixed = 0
foreach ($t in $Targets) {
    $cur = Get-Md5 $t.Dst
    $shortCur = ''
    if ($cur.Length -ge 8) { $shortCur = $cur.Substring(0, 8) }
    if (-not $t.Ref) {
        Write-Host ("  [缺源]   {0,-22} 标准版里没有这个文件" -f $t.Name) -ForegroundColor Yellow
    } elseif ($cur -eq $t.Ref) {
        Write-Host ("  [一致]   {0,-22} {1}" -f $t.Name, $shortCur) -ForegroundColor Green
    } else {
        Write-Host ("  [不一致] {0,-22} 本地 {1} -> 覆盖为 {2}" -f $t.Name, $shortCur, $t.Ref.Substring(0, 8)) -ForegroundColor Yellow
        try {
            Copy-Item $t.Src $t.Dst -Force
            $Fixed++
        } catch {
            Write-Host ("           覆盖失败：{0}" -f $_.Exception.Message) -ForegroundColor Red
        }
    }
}
Write-Host ""

Write-Host "---- 2. ComfyUI 启动参数 ----"
$CuiProcs = @(Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -like '*ComfyUI*main.py*' })
if ($CuiProcs.Count -eq 0) {
    Write-Host "  [注意] 没检测到 ComfyUI 进程（可能以 pythonw 承载，或尚未启动）" -ForegroundColor Yellow
} else {
    foreach ($p in $CuiProcs) {
        $cl = $p.CommandLine
        $hasReserve = $cl -like '*--reserve-vram*'
        $hasCacheNone = $cl -like '*--cache-none*'
        Write-Host ("  PID {0}  reserve-vram:{1}  cache-none:{2}" -f $p.ProcessId, $hasReserve, $hasCacheNone)
        if (-not $hasReserve) { Write-Host "          缺少 --reserve-vram 2.0，12G 卡容易 OOM" -ForegroundColor Yellow }
        if (-not $hasCacheNone) { Write-Host "          缺少 --cache-none，12G 卡容易 OOM" -ForegroundColor Yellow }
    }
}
Write-Host ""

Write-Host "---- 3. Worker 进程（关键） ----"
$LockPath = Join-Path $WorkerDir 'state\worker.lock'
$OwnerPid = 0
if (Test-Path $LockPath) {
    $raw = Get-Content $LockPath -Raw -ErrorAction SilentlyContinue
    if ($raw) {
        $tmp = 0
        if ([int]::TryParse($raw.Trim(), [ref]$tmp)) { $OwnerPid = $tmp }
    }
}
$Workers = @(Get-CimInstance Win32_Process -Filter "Name='python.exe' or Name='pythonw.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -like '*comfy_video_worker.py*' })

if ($OwnerPid -gt 0) {
    Write-Host ("  持锁接单 PID : {0}" -f $OwnerPid) -ForegroundColor Cyan
} else {
    Write-Host "  持锁接单 PID : 无（worker.lock 为空或缺失）" -ForegroundColor Yellow
}

$Orphans = @()
foreach ($w in $Workers) {
    $mem = 0
    if ($w.WorkingSetSize) { $mem = [int]($w.WorkingSetSize / 1KB) }
    if ($w.ProcessId -eq $OwnerPid) {
        Write-Host ("    PID {0,-7} {1,7} KB  持锁，正在接单" -f $w.ProcessId, $mem) -ForegroundColor Green
    } else {
        Write-Host ("    PID {0,-7} {1,7} KB  未持锁（残留）" -f $w.ProcessId, $mem) -ForegroundColor Yellow
        $Orphans += $w
    }
}

if ($Workers.Count -eq 0) {
    Write-Host "  [注意] 当前没有 worker 进程" -ForegroundColor Yellow
} elseif ($OwnerPid -eq 0 -and $Workers.Count -gt 0) {
    Write-Host "  [警告] 有进程但没人持锁，worker 可能卡在启动阶段" -ForegroundColor Red
} elseif ($Orphans.Count -gt 0) {
    Write-Host ("  [提示] 除持锁进程外还有 {0} 个残留进程（未持锁、不领单，但白占内存）" -f $Orphans.Count) -ForegroundColor Yellow
    $killCmd = ($Orphans | ForEach-Object { "Stop-Process -Id $($_.ProcessId) -Force" }) -join '; '
    Write-Host ("         确认后可用：$killCmd") -ForegroundColor DarkGray
} else {
    Write-Host "  [一致] 只有一个 worker 且正常持锁，与 PC-2 相同" -ForegroundColor Green
}
Write-Host ""

if ($Fixed -gt 0) {
    Write-Host ("已覆盖 {0} 个文件，需要重启 worker 才生效。" -f $Fixed) -ForegroundColor Yellow
    Write-Host "  停止：停止服务.bat    启动：启动服务.bat" -ForegroundColor Yellow
} else {
    Write-Host "文件层面与本机完全一致，无需覆盖。" -ForegroundColor Green
}

$Report = @()
$Report += "对齐到 PC-2 报告  $Instance  $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')"
$Report += "worker目录=$WorkerDir"
$Report += "工作流=$WorkflowLocal"
foreach ($t in $Targets) { $Report += ("{0} md5={1} 期望={2}" -f $t.Name, (Get-Md5 $t.Dst), $t.Ref) }
$Report += "持锁PID=$OwnerPid  进程总数=$($Workers.Count)  残留=$($Orphans.Count)"
$Report += "覆盖文件数=$Fixed"

if ($MonDir -and (Test-Path $MonDir)) {
    $OutDir = Join-Path $MonDir '诊断'
    try {
        if (-not (Test-Path $OutDir)) { New-Item -ItemType Directory -Path $OutDir -Force | Out-Null }
        $OutFile = Join-Path $OutDir ("对齐-PC2-{0}-{1}.txt" -f $Instance, (Get-Date -Format 'MMdd-HHmmss'))
        $Report | Set-Content -Path $OutFile -Encoding UTF8
        Write-Host ""
        Write-Host "报告已写入：$OutFile" -ForegroundColor Cyan
    } catch {
        Write-Host "报告写入 NAS 失败：$($_.Exception.Message)" -ForegroundColor Yellow
    }
}

Write-Host ""
