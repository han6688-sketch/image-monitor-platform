# 重启后一键恢复：确保 ComfyUI / 接单 worker / 看板 三件套都在跑
# 用法：双击同目录「重启后一键恢复.bat」（会自动提权）
# 原则：只补不改。缺计划任务就补注册，缺进程就拉起，不杀任何正在跑的进程。

$ErrorActionPreference = 'SilentlyContinue'

function Test-Admin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    return (New-Object Security.Principal.WindowsPrincipal($id)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

if (-not (Test-Admin)) {
    Start-Process powershell.exe -Verb RunAs -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', ('"' + $PSCommandPath + '"'))
    exit
}

# 三台安装位置不同（PC-2 在 D 盘，小卢/海珊在 C 盘），自动探测
$base = $null
foreach ($cand in @('D:\comfy-worker', 'C:\comfy-worker', 'E:\comfy-worker')) {
    if (Test-Path (Join-Path $cand 'comfy_video_worker.py')) { $base = $cand; break }
}
if (-not $base) {
    # 兜底：从已有计划任务的动作里反查安装目录
    $t = Get-ScheduledTask -TaskName 'ComfyVideoWorker' -ErrorAction SilentlyContinue
    if ($t -and $t.Actions[0].Arguments) {
        $guess = Split-Path -Parent ($t.Actions[0].Arguments -replace '"', '')
        if (Test-Path (Join-Path $guess 'comfy_video_worker.py')) { $base = $guess }
    }
}
if (-not $base) {
    Write-Output ''
    Write-Output '  找不到接单程序目录（找过 D:\comfy-worker、C:\comfy-worker）。'
    Write-Output '  这台机器可能还没装过，请先运行「安装-新电脑.bat」。'
    Write-Output ''
    if ($env:CB_NO_PAUSE -ne '1') { $null = $Host.UI.RawUI.ReadKey('NoEcho,IncludeKeyDown') }
    exit 1
}

$py     = Join-Path $base '.venv\Scripts\pythonw.exe'
if (-not (Test-Path $py)) {
    # 小卢/海珊 的 worker 是用 ComfyUI 自带 python 跑的，没有 venv
    $pyAlt = 'C:\cmofyui\ComfyUI-aki-v1.6\python\pythonw.exe'
    if (Test-Path $pyAlt) { $py = $pyAlt }
}
$logDir = Join-Path $base 'logs'
if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir -Force | Out-Null }
$log = Join-Path $logDir 'recover.log'

function W([string]$msg) {
    Write-Output $msg
    $line = '[{0}] {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $msg
    Add-Content -Path $log -Value $line -Encoding UTF8
}

function Blank { Write-Output ' ' }

function Test-Port([int]$port) {
    $c = New-Object System.Net.Sockets.TcpClient
    try {
        $iar = $c.BeginConnect('127.0.0.1', $port, $null, $null)
        if ($iar.AsyncWaitHandle.WaitOne(700, $false)) { $c.EndConnect($iar); return $true }
    } catch { } finally { $c.Close() }
    return $false
}

function Count-Proc([string]$pattern) {
    return @(Get-CimInstance Win32_Process -Filter "Name like 'python%'" |
             Where-Object { $_.CommandLine -match $pattern }).Count
}

function Ensure-Task([string]$name, [string]$argLine, [string]$scriptName) {
    if (-not (Test-Path (Join-Path $base $scriptName))) { return 'no-script' }
    $t = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
    if ($t) {
        if ($t.State -eq 'Disabled') { Enable-ScheduledTask -TaskName $name | Out-Null; return 'was-disabled' }
        return 'ok'
    }
    if (-not (Test-Path $py)) { return 'no-venv' }
    $a  = New-ScheduledTaskAction -Execute $py -Argument $argLine -WorkingDirectory $base
    $tr = New-ScheduledTaskTrigger -AtLogOn
    $s  = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero)
    $p  = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Highest
    Register-ScheduledTask -TaskName $name -Action $a -Trigger $tr -Settings $s -Principal $p -Force | Out-Null
    return 'created'
}

# 看门狗任务：登录触发 + 每 2 分钟重复，检查 8188 掉了就拉起 ComfyUI
function Ensure-Watchdog {
    $name = 'ComfyWatchdog'
    $script = Join-Path $base 'comfy_watchdog.py'
    if (-not (Test-Path $script)) { return 'no-script' }
    if (-not (Test-Path $py)) { return 'no-venv' }

    $t = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
    if ($t) {
        if ($t.State -eq 'Disabled') { Enable-ScheduledTask -TaskName $name | Out-Null; return 'was-disabled' }
        $hasRep = $false
        foreach ($tr in $t.Triggers) {
            if ($tr.Repetition -and $tr.Repetition.Interval) { $hasRep = $true }
            if ($tr -is [Microsoft.Management.Infrastructure.CimInstance] -and $tr.CimClass.CimClassName -eq 'MSFT_TaskTimeTrigger') { $hasRep = $true }
        }
        if ($hasRep) { return 'ok' }
        # 老版本注册的没有重复间隔，补上
    }

    $a = New-ScheduledTaskAction -Execute $py -Argument ('"' + $script + '"') -WorkingDirectory $base
    $wdLogon = New-ScheduledTaskTrigger -AtLogOn
    $wdOnce = New-ScheduledTaskTrigger -Once -At ((Get-Date).AddMinutes(1)) `
        -RepetitionInterval (New-TimeSpan -Minutes 2) -RepetitionDuration (New-TimeSpan -Days 3650)
    $s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 10)
    $p = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Highest
    Register-ScheduledTask -TaskName $name -Action $a -Trigger @($wdLogon, $wdOnce) -Settings $s -Principal $p -Force | Out-Null
    return 'created'
}

Blank
W ('==== 重启后一键恢复 ====  计算机名 ' + $env:COMPUTERNAME)
W ('程序目录: ' + $base)
Blank

# 看板只让一台机器生成：多台同时写会互相覆盖 看板.html，数据会跳。
# 由 config.json 的 runtime.dashboard_enabled 控制，默认关闭。
$dashEnabled = $false
$cfgPath = Join-Path $base 'config.json'
if (Test-Path $cfgPath) {
    try {
        $cfgTmp = Get-Content -Path $cfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($cfgTmp.runtime.dashboard_enabled -eq $true) { $dashEnabled = $true }
    } catch { }
}

# ---------- 1. 四个计划任务 ----------
$r1 = Ensure-Task 'ComfyUIServer'    ('"' + (Join-Path $base 'start_comfyui.py') + '"') 'start_comfyui.py'
$r2 = Ensure-Task 'ComfyVideoWorker' (Join-Path $base 'comfy_video_worker.py')           'comfy_video_worker.py'
if ($dashEnabled) {
    $r3 = Ensure-Task 'ComfyDashboard'   ('"' + (Join-Path $base 'dashboard.py') + '" --loop 15') 'dashboard.py'
} else {
    $r3 = 'off'
}
$r4 = Ensure-Watchdog

foreach ($pair in @(@('ComfyUIServer', $r1), @('ComfyVideoWorker', $r2), @('ComfyDashboard', $r3), @('ComfyWatchdog', $r4))) {
    $name = $pair[0]; $res = $pair[1]
    switch ($res) {
        'ok'           { W ("  [OK]   计划任务 {0,-16} 正常" -f $name) }
        'was-disabled' { W ("  [FIX]  计划任务 {0,-16} 原来是禁用，已启用" -f $name) }
        'created'      { W ("  [FIX]  计划任务 {0,-16} 缺失，已重新注册" -f $name) }
        'no-venv'      { W ("  [ERR]  计划任务 {0,-16} 缺失，且找不到 python" -f $name) }
        'no-script'    { W ("  [SKIP] 计划任务 {0,-16} 本机没有对应程序，跳过" -f $name) }
        'off'          { W ("  [--]   计划任务 {0,-16} 本机不生成看板，跳过" -f $name) }
    }
}

# 计划任务默认带 72 小时运行上限，跑满 3 天会被系统掐掉，这里统一改成不限时。
foreach ($name in 'ComfyUIServer', 'ComfyVideoWorker', 'ComfyDashboard') {
    $t = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
    if (-not $t) { continue }
    $limit = $t.Settings.ExecutionTimeLimit
    if ($limit -eq 'PT0S' -and $t.Settings.StartWhenAvailable -eq $true -and $t.Settings.DisallowStartIfOnBatteries -eq $false) { continue }
    try {
        $s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
        Set-ScheduledTask -TaskName $name -Settings $s -ErrorAction Stop | Out-Null
    } catch {
        $st = $t.Settings
        $st.ExecutionTimeLimit = 'PT0S'
        $st.DisallowStartIfOnBatteries = $false
        $st.StartWhenAvailable = $true
        Set-ScheduledTask -TaskName $name -Settings $st -ErrorAction SilentlyContinue | Out-Null
    }
    W ("  [FIX]  计划任务 {0,-16} 原来是 {1} 上限，已改为不限时" -f $name, $limit)
}
Blank

# ---------- 2. ComfyUI ----------
$hasComfyTask = $null -ne (Get-ScheduledTask -TaskName 'ComfyUIServer' -ErrorAction SilentlyContinue)
if (Test-Port 8188) {
    W '  [OK]   ComfyUI 8188      已在运行'
} elseif (-not $hasComfyTask) {
    W '  [ERR]  ComfyUI 8188      未运行，且本机没有自启任务，需要手动启动 ComfyUI'
} else {
    W '  [WAIT] ComfyUI 8188      未运行，正在启动（模型加载要一会儿）...'
    Start-ScheduledTask -TaskName 'ComfyUIServer'
    $ok = $false
    for ($i = 0; $i -lt 120; $i++) {
        if (Test-Port 8188) { $ok = $true; break }
        Start-Sleep -Seconds 2
    }
    if ($ok) { W '  [OK]   ComfyUI 8188      已就绪' }
    else {
        W '  [WARN] ComfyUI 4 分钟内没起来，看日志 C:\cmofyui\ComfyUI-aki-v1.6\comfyui_autostart.log'
        W '         模型加载慢会超过 4 分钟，可以再等一会儿或直接把日志发我。'
    }
}

# ---------- 2b. 看门狗 ----------
$wdTask = Get-ScheduledTask -TaskName 'ComfyWatchdog' -ErrorAction SilentlyContinue
if (-not $wdTask) {
    W '  [ERR]  ComfyUI 看门狗     未注册，8188 掉了不会自动拉起（再跑一次本脚本可补）'
} else {
    $wi = Get-ScheduledTaskInfo -TaskName 'ComfyWatchdog' -ErrorAction SilentlyContinue
    $wdLog = Join-Path $logDir 'watchdog.log'
    $lastLine = '（还没产生日志）'
    if (Test-Path $wdLog) {
        $tail = @(Get-Content $wdLog -Tail 1 -Encoding UTF8)
        if ($tail.Count -gt 0 -and $tail[0]) { $lastLine = $tail[0] }
    }
    if ($wi -and $wi.LastRunTime) {
        $minsAgo = [int]((Get-Date) - $wi.LastRunTime).TotalMinutes
        W ("  [OK]   ComfyUI 看门狗     已注册，上次巡检 {0} 分钟前" -f $minsAgo)
    } else {
        W '  [OK]   ComfyUI 看门狗     已注册，还没巡检过（2 分钟内会自动跑）'
    }
    W ("         最近一条：{0}" -f $lastLine)
}

# ---------- 3. 接单 worker ----------
$before = Count-Proc 'comfy_video_worker'
if ($before -ge 1) {
    W ("  [OK]   接单 worker        已在运行（进程 {0}）" -f $before)
} else {
    W '  [WAIT] 接单 worker        未运行，正在启动...'
    Start-ScheduledTask -TaskName 'ComfyVideoWorker'
    Start-Sleep -Seconds 5
    $after = Count-Proc 'comfy_video_worker'
    if ($after -ge 1) { W ("  [OK]   接单 worker        已启动（进程 {0}）" -f $after) }
    else { W '  [ERR]  接单 worker        没能起来，看 logs\comfy_video_worker.log' }
}

# ---------- 4. 看板 ----------
$dash = Count-Proc 'dashboard\.py'
if (-not $dashEnabled) {
    W '  [--]   看板生成器         本机不生成看板（由主控机负责），跳过'
} elseif ($dash -ge 1) {
    W ("  [OK]   看板生成器         已在运行（进程 {0}）" -f $dash)
} else {
    W '  [WAIT] 看板生成器         未运行，正在启动...'
    Start-ScheduledTask -TaskName 'ComfyDashboard'
    Start-Sleep -Seconds 8
    $dash = Count-Proc 'dashboard\.py'
    if ($dash -ge 1) { W ("  [OK]   看板生成器         已启动（进程 {0}）" -f $dash) }
    else { W '  [ERR]  看板生成器         没能起来，看 logs\dashboard.log' }
}

# ---------- 5. NAS 与心跳自检 ----------
$nasMon = '\\192.168.202.11\设计素材交付专用\素材Agent\_监控'
if (Test-Path $nasMon) { W '  [OK]   NAS 共享           可访问' }
else { W '  [ERR]  NAS 共享           连不上，先确认网络和共享账号，否则成片和心跳都写不进去' }

$inst = $env:COMPUTERNAME
try {
    $cfg = Get-Content (Join-Path $base 'config.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($cfg.runtime -and $cfg.runtime.instance_name) { $inst = $cfg.runtime.instance_name }
} catch { }
W ("  [INFO] 本机实例名         {0}" -f $inst)

$hb = '\\192.168.202.11\设计素材交付专用\素材Agent\_监控\heartbeat\' + $inst + '.json'
if (Test-Path $hb) {
    $txt = Get-Content $hb -Raw -Encoding UTF8
    if ($txt -match '"updated_at":\s*([0-9.]+)') {
        $age = [int](([DateTimeOffset]::UtcNow.ToUnixTimeSeconds() - [double]$matches[1]))
        if ($age -le 90)      { W ("  [OK]   云端心跳           正常（{0} 秒前更新）" -f $age) }
        elseif ($age -le 900) { W ("  [WAIT] 云端心跳           有点旧（{0} 秒前），刚起来的话再等等" -f $age) }
        else                  { W ("  [ERR]  云端心跳           已停更 {0} 秒，worker 没在领单" -f $age) }
    } else { W '  [WARN] 云端心跳           文件在但读不出时间戳' }
} else {
    W '  [WAIT] 云端心跳           文件还没生成，worker 起来后 10~60 秒内会出现'
}

# ---------- 6. 云队列 ----------
try {
    $j = Invoke-RestMethod -Uri 'https://junbo-cy.jetmobo.com/api/video-processing/tasks/stats' -TimeoutSec 10
    $pending = $null
    if ($j.pending -ne $null) { $pending = $j.pending }
    elseif ($j.data -ne $null -and $j.data.pending -ne $null) { $pending = $j.data.pending }
    if ($pending -ne $null) { W ("  [INFO] 云队列待领         {0} 条" -f $pending) }
} catch { }

Blank
Write-Output '  说明：三项为 [OK] 就说明这台已经能正常接单，1~2 分钟内云端会派活。'
Write-Output '  若 ComfyUI 显示 [WARN]，多等 1 分钟再刷新看板，仍无任务再找我。'
Write-Output ''
if ($env:CB_NO_PAUSE -ne '1') {
    Write-Output '按任意键关闭...'
    $null = $Host.UI.RawUI.ReadKey('NoEcho,IncludeKeyDown')
}
