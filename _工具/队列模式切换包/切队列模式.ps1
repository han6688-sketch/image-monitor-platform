param([int]$WaitMinutes = 45, [switch]$DetectOnly)

# 切队列模式 v2：视频机不再直接 claim 中台，改成从 NAS 视频队列领单
# v2 修复：不再写死 D:\comfy-worker，改为「运行中进程 -> 常见目录 -> 全盘扫描」自动定位
#          （QGAONLM 的目录其实是 C:\comfy-worker，v1 在这台机器上必然报「找不到工作目录」）

$ErrorActionPreference = 'Continue'
$NAS_ROOT = '\\192.168.202.11\设计素材交付专用\素材Agent\_监控'
$QUEUE = Join-Path $NAS_ROOT '视频队列'
$HostName = $env:COMPUTERNAME

function Ok($t)   { Write-Host ('  [OK]   ' + $t) -ForegroundColor Green }
function Warn($t) { Write-Host ('  [注意] ' + $t) -ForegroundColor Yellow }
function Err($t)  { Write-Host ('  [错]   ' + $t) -ForegroundColor Red }

Write-Host ''
Write-Host ('  视频机 切到队列模式  v2   [' + $HostName + ']') -ForegroundColor White
Write-Host ''

# ============================================================
# 1. 定位工作目录
# ============================================================
$cands = New-Object System.Collections.Generic.List[string]
function Add-Cand([string]$d) {
    if (-not $d) { return }
    if (-not (Test-Path (Join-Path $d 'comfy_video_worker.py'))) { return }
    if (-not $cands.Contains($d)) { $cands.Add($d) | Out-Null }
}

# 1.1 正在跑的 worker 进程命令行里带着完整路径，最可靠
$procPy = $null
try {
    foreach ($p in @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
                $_.CommandLine -and $_.CommandLine -like '*comfy_video_worker.py*' })) {
        $cl = [string]$p.CommandLine
        foreach ($m in [regex]::Matches($cl, '[A-Za-z]:\\[^"]*?comfy_video_worker\.py')) {
            Add-Cand (Split-Path $m.Value -Parent)
        }
        # 顺带记下它当前用的 python，启动时沿用同一个解释器最稳
        if (-not $procPy -and $p.ExecutablePath -and $p.ExecutablePath -match 'python') { $procPy = [string]$p.ExecutablePath }
    }
} catch {}

# 1.2 常见位置
$drives = @()
try {
    $drives = @(Get-PSDrive -PSProvider FileSystem -ErrorAction SilentlyContinue |
            Where-Object { $_.Root -match '^[A-Za-z]:\\$' } | ForEach-Object { $_.Root })
} catch {}
foreach ($r in $drives) {
    foreach ($n in @('comfy-worker', 'comfy-worker2', 'ComfyUI\comfy-worker', 'AI\comfy-worker', 'ai\comfy-worker')) {
        Add-Cand (Join-Path $r $n)
    }
}

# 1.3 全盘扫两层（跳过系统目录，很快）
if ($cands.Count -eq 0) {
    $skip = '^(Windows|Program Files.*|ProgramData|\$Recycle\.Bin|System Volume Information|Users|Recovery|PerfLogs|Intel|NVIDIA|AMD|Windows\.old.*)$'
    foreach ($r in $drives) {
        $lv1 = @()
        try { $lv1 = @(Get-ChildItem -Path $r -Directory -ErrorAction SilentlyContinue) } catch {}
        foreach ($d in $lv1) {
            if ($d.Name -match $skip) { continue }
            Add-Cand $d.FullName
            if ($cands.Count -gt 0) { break }
            try {
                foreach ($d2 in @(Get-ChildItem -Path $d.FullName -Directory -ErrorAction SilentlyContinue)) {
                    Add-Cand $d2.FullName
                    if ($cands.Count -gt 0) { break }
                }
            } catch {}
            if ($cands.Count -gt 0) { break }
        }
        if ($cands.Count -gt 0) { break }
    }
}

# 多个候选时，谁的 worker 日志最近写过就是真正在用的那个
# （有的机器 C 盘和 D 盘都留着旧副本，光看盘符顺序会挑错）
$Tgt = $null
$bestT = [datetime]'1970-01-01'
foreach ($c in $cands) {
    if (-not (Test-Path (Join-Path $c 'config.json'))) { continue }
    $lg = Join-Path $c 'logs\comfy_video_worker.log'
    $t = [datetime]'1970-01-01'
    if (Test-Path $lg) { $t = (Get-Item $lg).LastWriteTime }
    if ($t -gt $bestT) { $bestT = $t; $Tgt = $c }
}
if (-not $Tgt) {
    foreach ($c in $cands) { if (Test-Path (Join-Path $c 'config.json')) { $Tgt = $c; break } }
}
if (-not $Tgt -and $cands.Count -gt 0) { $Tgt = $cands[0] }

if (-not $Tgt) {
    Err '这台机器上没找到 comfy-worker 工作目录'
    Write-Host '      已自动查过：运行中 python 进程的命令行、C:/D:/E:/F:\comfy-worker、各盘根目录两层扫描。' -ForegroundColor DarkGray
    Write-Host '      如果 worker 正跑在别的目录名里，请把那个目录告诉维护的人。' -ForegroundColor DarkGray
    # 尽力把现场信息送到 NAS，便于远程判断
    try {
        $dump = Join-Path $NAS_ROOT ('诊断\' + $HostName + '-队列模式-未找到目录-' + (Get-Date).ToString('MMdd-HHmm') + '.txt')
        $lines = @()
        $lines += '主机 ' + $HostName + '  时间 ' + (Get-Date)
        $lines += '候选：' + ($cands -join ' | ')
        $lines += '--- 各盘根目录 ---'
        foreach ($r in $drives) {
            $lines += '[' + $r + ']'
            try { $lines += (Get-ChildItem -Path $r -Directory -ErrorAction SilentlyContinue | ForEach-Object { '  ' + $_.Name }) } catch {}
        }
        $lines += '--- python 进程 ---'
        try { $lines += (Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { $_.Name -match '^python' } | ForEach-Object { 'PID ' + $_.ProcessId + '  ' + $_.CommandLine }) } catch {}
        Set-Content -Path $dump -Value $lines -Encoding UTF8
        Write-Host ('      现场信息已写到 ' + $dump) -ForegroundColor DarkGray
    } catch {}
    exit 1
}

if ($cands.Count -gt 1) {
    Warn ('找到多个候选，用第一个：' + $Tgt)
    foreach ($c in $cands) { Write-Host ('          候选 ' + $c) -ForegroundColor DarkGray }
}
Ok ('工作目录 = ' + $Tgt)
if ($DetectOnly) { Write-Host '  (仅探测，不做事)'; exit 0 }

$logDir = Join-Path $Tgt 'logs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$transcript = Join-Path $logDir '队列模式.log'
$transcribing = $false
try { Start-Transcript -Path $transcript -Append -Force | Out-Null; $transcribing = $true } catch {}
function Done($code) {
    if ($transcribing) { try { Stop-Transcript | Out-Null } catch {} }
    exit $code
}

# ============================================================
# 2. 管理员
# ============================================================
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    Err '不是管理员权限'
    Write-Host '      请用「⑥ 视频机-切到队列模式.bat」启动，它会自己申请权限。' -ForegroundColor Yellow
    Done 9
}

# ============================================================
# 3. python：优先沿用 worker 现在用的解释器，其次 .venv，最后 PATH
# ============================================================
$py = $null
if ($procPy -and $procPy -match '(?i)pythonw\.exe$') {
    $swap = $procPy -replace '(?i)pythonw\.exe$', 'python.exe'
    if (Test-Path $swap) { $procPy = $swap }
}
$pyTry = @()
if ($procPy) { $pyTry += $procPy }
$pyTry += (Join-Path $Tgt '.venv\Scripts\python.exe')
$pyTry += (Join-Path $Tgt 'python\python.exe')
$pyTry += 'python'
foreach ($c in $pyTry) {
    if ($c -ne 'python' -and -not (Test-Path $c)) { continue }
    $okRun = $false
    try { & $c -c "print('py ok')" | Out-Null; $okRun = ($LASTEXITCODE -eq 0) } catch { $okRun = $false }
    if ($okRun) { $py = $c; break }
}
if (-not $py) {
    Err '找不到可用的 python 解释器'
    Write-Host ('      试过：' + ($pyTry -join ' ; ')) -ForegroundColor DarkGray
    Done 2
}
Ok ('python = ' + $py)

$pyw = $null
if ($py -match '(?i)python\.exe$') {
    $w = $py -replace '(?i)python\.exe$', 'pythonw.exe'
    if (Test-Path $w) { $pyw = $w }
}
if (-not $pyw) {
    $w = Join-Path $Tgt '.venv\Scripts\pythonw.exe'
    if (Test-Path $w) { $pyw = $w }
}

# ============================================================
# 4. 读配置（拿 instance / comfy 地址 / state 目录）
# ============================================================
$cfgPath = Join-Path $Tgt 'config.json'
$cfg = $null
try { $cfg = Get-Content $cfgPath -Raw -Encoding UTF8 | ConvertFrom-Json } catch { Err 'config.json 读不出来，停止'; Done 1 }

$instance = $HostName
if ($cfg.runtime -and $cfg.runtime.instance_name) { $instance = [string]$cfg.runtime.instance_name }
$comfyUrl = 'http://127.0.0.1:8188'
if ($cfg.comfy -and $cfg.comfy.url) { $comfyUrl = [string]$cfg.comfy.url }
$stateDir = Join-Path $Tgt 'state'
if ($cfg.runtime -and $cfg.runtime.state_dir) {
    $sd = [string]$cfg.runtime.state_dir
    if ([System.IO.Path]::IsPathRooted($sd)) { $stateDir = $sd } else { $stateDir = Join-Path $Tgt $sd }
}
$flag = Join-Path $stateDir 'STOP_AFTER_TASK'
$wlog = Join-Path $logDir 'comfy_video_worker.log'

Write-Host ('  实例 ' + $instance + '  ComfyUI ' + $comfyUrl) -ForegroundColor DarkGray
Write-Host ('  视频队列 ' + $QUEUE) -ForegroundColor DarkGray

$hadNas = $false
try { if ($cfg.source -and [string]$cfg.source.mode -eq 'nas') { $hadNas = $true } } catch {}
if ($hadNas) { Write-Host '  这台机器已经是队列模式，本次只是重新校验并重启' -ForegroundColor DarkGray }

# ============================================================
# 5. 备份配置
# ============================================================
$bak = Join-Path $Tgt ('config.json.bak-队列模式-' + (Get-Date).ToString('HHmmss'))
Copy-Item $cfgPath $bak -Force
Ok ('已备份 config.json -> ' + (Split-Path $bak -Leaf))

# ============================================================
# 6. 复制代码
# ============================================================
$need = @('comfy_video_worker.py', 'task_router.py', 'prompt_source.py', 'dispatcher.py')
foreach ($f in $need) {
    $src = Join-Path $PSScriptRoot ('files\' + $f)
    if (Test-Path $src) {
        Copy-Item $src (Join-Path $Tgt $f) -Force
        Write-Host ('  已更新 ' + $f) -ForegroundColor DarkGray
    } else {
        Warn ('包内缺少 files\' + $f + '，跳过')
    }
}
if (-not (Test-Path (Join-Path $Tgt 'task_router.py'))) { Err '关键文件 task_router.py 不在，分诊会失效，停止'; Done 1 }

# ============================================================
# 7. 改配置：source.mode = nas
# ============================================================
$pyCode = @'
import io, json, sys
p, q = sys.argv[1], sys.argv[2]
with io.open(p, encoding="utf-8") as f:
    c = json.load(f)
c["source"] = {"mode": "nas", "video_queue": q}
with io.open(p, "w", encoding="utf-8") as f:
    json.dump(c, f, ensure_ascii=False, indent=2)
print(json.dumps(c.get("source"), ensure_ascii=False))
'@
$tmpPy = Join-Path $env:TEMP 'patch_cfg_nas.py'
Set-Content -Path $tmpPy -Value $pyCode -Encoding UTF8
& $py $tmpPy $cfgPath $QUEUE
if ($LASTEXITCODE -ne 0) {
    Err '改配置失败，已回滚'
    Copy-Item $bak $cfgPath -Force
    Done 5
}
$mode = (& $py -c "import io,json;print(json.load(io.open(r'$cfgPath',encoding='utf-8')).get('source',{}).get('mode',''))").Trim()
if ($mode -ne 'nas') {
    Err ('配置校验失败（mode=' + $mode + '），已回滚')
    Copy-Item $bak $cfgPath -Force
    Done 5
}
Ok '配置已切换：source.mode = nas'

# ============================================================
# 8. 换班：只在两单之间动手
# ============================================================
function Get-Workers {
    @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
        $_.CommandLine -and $_.CommandLine -like '*comfy_video_worker.py*' })
}
function Get-QueueState {
    # $true=空闲  $false=正在跑  $null=探不到
    try {
        $q = Invoke-RestMethod -Uri ($comfyUrl.TrimEnd('/') + '/queue') -TimeoutSec 3
        if ($null -eq $q) { return $null }
        return ((@($q.queue_running).Count -eq 0) -and (@($q.queue_pending).Count -eq 0))
    } catch { return $null }
}
function Worker-Safe {
    # 只有同时满足才算「可以动手」：
    #   1) 日志里最后一条「领取任务」已经有收尾（回调成功/失败/已转图片队列）
    #      —— 没有收尾说明手上还有单，绝不砍
    #   2) ComfyUI 队列是空的（探不到时以日志为准，比如 ComfyUI 没起）
    # 空闲待机的机器日志里根本没有「领取任务」，会立刻判定安全，不会白等 45 分钟
    $idle = Get-QueueState
    if ($idle -eq $false) { return $false }
    if (-not (Test-Path $wlog)) { return [bool]$idle }
    $tail = @(Get-Content $wlog -Tail 200 -Encoding UTF8 -ErrorAction SilentlyContinue)
    $iClaim = -1; $iDone = -1
    for ($i = 0; $i -lt $tail.Count; $i++) {
        $l = [string]$tail[$i]
        if ($l -match '>>> 领取任务') { $iClaim = $i }
        if ($l -match '\[回调成功\]|\[回调失败\]|已转图片队列') { $iDone = $i }
    }
    if ($iClaim -gt $iDone) { return $false }
    return $true
}

$before = Get-Workers
Write-Host ('  当前 worker 进程数：' + $before.Count)

$clean = $false
if ($before.Count -eq 0) {
    Ok '没有 worker 在跑，直接启动新的'
    $clean = $true
} else {
    New-Item -ItemType Directory -Force -Path $stateDir | Out-Null
    Set-Content -Path $flag -Value (Get-Date -Format 'yyyy-MM-dd HH:mm:ss') -Encoding UTF8
    Write-Host '  已放「干完这单就下班」标记，等 3 分钟看它自己退不退...' -ForegroundColor Gray
    $t0 = Get-Date
    while (((Get-Date) - $t0).TotalSeconds -lt 180) {
        Start-Sleep -Seconds 3
        if ((Get-Workers).Count -eq 0) { break }
    }
    if ((Get-Workers).Count -eq 0) {
        Ok 'worker 认识这个标记，做完手上的活自己退了'
        $clean = $true
    } else {
        Warn '进程没理标记（跑的是换班前的老代码），改用「盯日志抓空隙」'
        Write-Host ('      最多等 ' + $WaitMinutes + ' 分钟。第一次换班都会走到这里，正常。') -ForegroundColor DarkGray
        $deadline = (Get-Date).AddMinutes($WaitMinutes)
        $hit = $false
        $lastNote = Get-Date
        while ((Get-Date) -lt $deadline) {
            if (Worker-Safe) {
                # 二次确认：老进程从「回调完成」到「领下一单」只隔 1 秒左右
                Start-Sleep -Milliseconds 900
                if (Worker-Safe) { $hit = $true; break }
            }
            if (((Get-Date) - $lastNote).TotalSeconds -ge 60) {
                Write-Host ('  ' + (Get-Date -Format 'HH:mm:ss') + '  还在忙（进程 ' + (Get-Workers).Count + ' 个），继续等') -ForegroundColor Gray
                $lastNote = Get-Date
            }
            Start-Sleep -Milliseconds 400
        }
        if (-not $hit) {
            Remove-Item $flag -Force -ErrorAction SilentlyContinue
            Warn ('等了 ' + $WaitMinutes + ' 分钟没等到空隙')
            Write-Host '      已撤掉标记，什么都没动。配置已改成 nas，但进程还是老样子；' -ForegroundColor DarkGray
            Write-Host '      过一会儿再双击一次 ⑥ 即可（会接着走这一步）。' -ForegroundColor DarkGray
            Done 3
        }
        Ok '抓到空隙：上一单已回调、ComfyUI 空闲、下一单还没领'
        $clean = $true
    }
}

if ($clean) {
    $taskName = 'ComfyVideoWorker'
    $t = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    if ($t) { Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue; Ok ('已停止计划任务 ' + $taskName) }

    foreach ($p in (Get-Workers)) {
        try { Stop-Process -Id $p.ProcessId -Force -ErrorAction Stop; Ok ('已结束 PID ' + $p.ProcessId) } catch {}
    }
    Start-Sleep -Seconds 2
    $left = Get-Workers
    if ($left.Count -gt 0) {
        Remove-Item $flag -Force -ErrorAction SilentlyContinue
        Err ('还有 ' + $left.Count + ' 个进程结束不掉')
        Write-Host '      多半是以系统身份起的。重启这台电脑，开机后会自动起来。' -ForegroundColor DarkGray
        Done 4
    }
    Remove-Item $flag -Force -ErrorAction SilentlyContinue
    Ok '已撤掉下班标记'

    if ($t) {
        Start-ScheduledTask -TaskName $taskName
        Ok ('已通过计划任务 ' + $taskName + ' 启动')
    } elseif ($pyw) {
        Start-Process -FilePath $pyw -ArgumentList 'comfy_video_worker.py' -WorkingDirectory $Tgt -WindowStyle Hidden
        Ok '已用 pythonw 直接启动 worker'
    } else {
        Start-Process -FilePath $py -ArgumentList 'comfy_video_worker.py' -WorkingDirectory $Tgt -WindowStyle Hidden
        Ok '已直接启动 worker'
    }
    Start-Sleep -Seconds 12
}

# ============================================================
# 9. 校验
# ============================================================
$now = Get-Workers
if ($now.Count -eq 0) {
    Err '启动后没有进程，看 logs\comfy_video_worker.log'
    Done 4
}
Ok ('worker 进程数 = ' + $now.Count)

$hit = $false
for ($i = 0; $i -lt 8; $i++) {
    if (Test-Path $wlog) {
        $tail = @(Get-Content $wlog -Tail 60 -Encoding UTF8 -ErrorAction SilentlyContinue)
        if (($tail -join "`n") -match 'NAS 模式') { $hit = $true; break }
    }
    Start-Sleep -Seconds 5
}
if ($hit) {
    Ok '日志确认：已进入 NAS 模式，不再 claim 中台'
} else {
    Warn '日志里还没看到「NAS 模式」字样，可能刚重启；稍后看 logs\comfy_video_worker.log'
}

$pending = -1
try { $pending = @(Get-ChildItem -Path (Join-Path $QUEUE 'inbox') -Filter 'task_*.json' -ErrorAction SilentlyContinue).Count } catch {}
if ($pending -ge 0) { Write-Host ('  视频队列待领：' + $pending + ' 单') -ForegroundColor DarkGray }

if (Test-Path $wlog) {
    Write-Host ''
    Write-Host '  最近 8 行日志：' -ForegroundColor DarkGray
    Get-Content $wlog -Tail 8 -Encoding UTF8 -ErrorAction SilentlyContinue | ForEach-Object { Write-Host ('    ' + $_) }
}

Ok '切换完成'
Write-Host ''

# 过程记录送一份到 NAS，远程也能看到这台机器发生了什么
try {
    if ($transcribing) { try { Stop-Transcript | Out-Null; $transcribing = $false } catch {} }
    $dst = Join-Path $NAS_ROOT ('诊断\' + $HostName + '-队列模式-' + (Get-Date).ToString('MMdd-HHmm') + '.log')
    Copy-Item $transcript $dst -Force -ErrorAction Stop
    Write-Host ('  过程记录已留档 ' + $dst) -ForegroundColor DarkGray
} catch {}

Done 0
