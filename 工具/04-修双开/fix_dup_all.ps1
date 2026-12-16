# 彻底修双开：杀掉本机所有接单进程，只留一个（需要管理员）
$ErrorActionPreference = 'Continue'
$stamp = Get-Date -Format 'MMdd-HHmmss'
$hostName = $env:COMPUTERNAME
$log = New-Object System.Text.StringBuilder
function W($s) { Write-Host $s; [void]$log.AppendLine([string]$s) }

$NAS = '\\192.168.202.11\设计素材交付专用\素材Agent'
$diag = Join-Path $NAS '_监控\诊断'
try { if (!(Test-Path $diag)) { New-Item -ItemType Directory -Path $diag -Force | Out-Null } } catch {}
$report = Join-Path $diag ("进程-$hostName-$stamp.txt")

function Find-WorkerDir {
    foreach ($d in @('C:\comfy-worker', 'D:\comfy-worker', 'E:\comfy-worker')) {
        if (Test-Path (Join-Path $d 'comfy_video_worker.py')) { return $d }
    }
    return $null
}

function Get-Workers {
    $all = @(Get-CimInstance Win32_Process -Filter "Name like 'python%'" -ErrorAction SilentlyContinue)
    $hit = @()
    foreach ($p in $all) {
        $cl = [string]$p.CommandLine
        if ($cl -match 'comfy_video_worker') { $hit += $p }
    }
    return $hit
}

W "==== 彻底修双开  $hostName  $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') ===="
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
W "管理员权限: $isAdmin"

$wd = Find-WorkerDir
if (-not $wd) { W "[ERR] 没找到 comfy-worker 目录，退出"; $log.ToString() | Set-Content -Path $report -Encoding UTF8; exit 1 }
W "worker 目录: $wd"

# ---------- 1. 动手前先把现场记下来 ----------
W ""
W "---- 1. 当前所有接单进程 ----"
$workers = @(Get-Workers)
W ("接单进程数: " + $workers.Count)
foreach ($p in $workers) {
    $owner = ''
    try { $o = Invoke-CimMethod -InputObject $p -MethodName GetOwner -ErrorAction Stop; $owner = "$($o.Domain)\$($o.User)" } catch {}
    $st = ''
    try { $st = ([Management.ManagementDateTimeConverter]::ToDateTime($p.CreationDate)).ToString('MM-dd HH:mm:ss') } catch { $st = [string]$p.CreationDate }
    $path = ''
    try { $path = [string]$p.ExecutablePath } catch {}
    W ("  PID $($p.ProcessId)  启动 $st  账号 $owner")
    W ("      exe : $path")
    W ("      cmd : $([string]$p.CommandLine)")
}

W ""
W "---- 2. 开机自启项（自查，不自动改） ----"
foreach ($k in @('HKCU:\Software\Microsoft\Windows\CurrentVersion\Run', 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Run')) {
    try {
        $it = Get-ItemProperty $k -ErrorAction Stop
        foreach ($n in $it.PSObject.Properties) {
            if ($n.Name -like 'PS*') { continue }
            if ([string]$n.Value -match 'comfy|worker') { W ("  [$k] $($n.Name) = $($n.Value)") }
        }
    } catch {}
}
foreach ($sf in @("$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup", "$env:ProgramData\Microsoft\Windows\Start Menu\Programs\Startup")) {
    try { Get-ChildItem $sf -ErrorAction Stop | Where-Object { $_.Name -match 'comfy|worker' } | ForEach-Object { W ("  [启动文件夹] $($_.FullName)") } } catch {}
}
foreach ($t in @(Get-ScheduledTask -ErrorAction SilentlyContinue)) {
    $act = @($t.Actions) | Where-Object { [string]$_.Execute -ne '' -and ([string]$_.Arguments + [string]$_.Execute) -match 'comfy_video_worker' }
    if ($act) { W ("  [计划任务] $($t.TaskPath)$($t.TaskName)  状态=$($t.State)") }
}

if ($workers.Count -eq 0) {
    W ""
    W "[WARN] 现在没有任何接单进程在跑"
}

# ---------- 3. 结束全部，清锁，换代码，起一个 ----------
W ""
W "---- 3. 处理 ----"
foreach ($p in $workers) {
    try { Stop-Process -Id $p.ProcessId -Force -ErrorAction Stop; W "  已结束 PID $($p.ProcessId)" }
    catch { W "  结束 PID $($p.ProcessId) 失败: $($_.Exception.Message)" }
}
Start-Sleep -Seconds 3
$left = @(Get-Workers)
W ("结束后剩余接单进程: " + $left.Count)

$allDirs = @(@('C:\comfy-worker', 'D:\comfy-worker', 'E:\comfy-worker') | Where-Object { Test-Path (Join-Path $_ 'comfy_video_worker.py') })
W ("发现 worker 目录: " + ($allDirs -join ' , '))
foreach ($d in $allDirs) {
    $lock = Join-Path $d 'state\worker.lock'
    if (Test-Path $lock) { try { Remove-Item $lock -Force; W "  已清除锁文件 $lock" } catch { W "  清锁失败: $($_.Exception.Message)" } }
}
$mlock = Join-Path $env:ProgramData 'ComfyWorker\worker.lock'
if (Test-Path $mlock) { try { Remove-Item $mlock -Force; W "  已清除机器锁 $mlock" } catch { W "  清机器锁失败: $($_.Exception.Message)" } }

$src = Join-Path $PSScriptRoot 'worker\comfy_video_worker.py'
foreach ($d in $allDirs) {
    $dst = Join-Path $d 'comfy_video_worker.py'
    if (Test-Path $src) {
        $m1 = (Get-FileHash $dst -Algorithm MD5).Hash.Substring(0, 8)
        $m2 = (Get-FileHash $src -Algorithm MD5).Hash.Substring(0, 8)
        W "  [$d] py 指纹: 本地 $m1 -> 包内 $m2"
        if ($m1 -ne $m2) {
            Copy-Item $dst "$dst.bak-$stamp" -Force
            Copy-Item $src $dst -Force
            W "  [$d] 已替换 comfy_video_worker.py（旧版备份 .bak-$stamp）"
        } else { W "  [$d] 代码已是最新，无需替换" }
    }
}

# 清掉 ComfyUI 队列里排队的废弃任务（不动正在跑的那条，避免触发显存释放崩溃）
try {
    $q = Invoke-RestMethod 'http://127.0.0.1:8188/queue' -TimeoutSec 6
    $pend = @($q.queue_pending | ForEach-Object { $_[1] })
    if ($pend.Count -gt 0) {
        $body = @{ delete = $pend } | ConvertTo-Json -Compress
        Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8188/queue' -Body $body -ContentType 'application/json' -TimeoutSec 8 | Out-Null
        W ("  已从 ComfyUI 队列撤掉 " + $pend.Count + " 条排队任务")
    } else { W "  ComfyUI 队列无排队项" }
    W ("  正在执行: " + @($q.queue_running).Count + " 条")
} catch { W "  查询/清理 ComfyUI 队列失败（不影响后续）: $($_.Exception.Message)" }

$task = Get-ScheduledTask -TaskName 'ComfyVideoWorker' -ErrorAction SilentlyContinue
if ($task) {
    try { Start-ScheduledTask -TaskName 'ComfyVideoWorker'; W "  已通过计划任务 ComfyVideoWorker 拉起一个" }
    catch { W "  启动计划任务失败: $($_.Exception.Message)" }
} else {
    $pyw = 'C:\cmofyui\ComfyUI-aki-v1.6\python\pythonw.exe'
    if (!(Test-Path $pyw)) { $pyw = Join-Path $wd '.venv\Scripts\pythonw.exe' }
    try { Start-Process -FilePath $pyw -ArgumentList "`"$dst`"" -WorkingDirectory $wd -WindowStyle Hidden; W "  已直接拉起一个 worker" }
    catch { W "  直接启动失败: $($_.Exception.Message)" }
}

Start-Sleep -Seconds 14
$after = @(Get-Workers)
W ""
W "---- 4. 结果 ----"
W ("接单进程数: " + $after.Count)
foreach ($p in $after) {
    $st = ''
    try { $st = ([Management.ManagementDateTimeConverter]::ToDateTime($p.CreationDate)).ToString('HH:mm:ss') } catch { $st = [string]$p.CreationDate }
    W ("  PID $($p.ProcessId)  启动 $st")
}
if ($after.Count -eq 1) { W "完成：只有一个接单进程，代码已是最新。" }
elseif ($after.Count -eq 0) { W "异常：没有接单进程起来，请看上面的报错。" }
else { W "异常：仍有多个接单进程（新版代码理论上会自我退出，请把本报告发给助手）。" }

try { $log.ToString() | Set-Content -Path $report -Encoding UTF8; W ""; W "报告已写入: $report" } catch { W "报告写入失败: $($_.Exception.Message)" }
Write-Host ""
Read-Host "按回车关闭"
