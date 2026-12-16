#Requires -Version 5.1
<#
  在【新图片机】上运行：装图片接单程序 + 注册开机自启

  做的事：
    1) 定位 ComfyUI / python
    2) 把接单程序复制到工作目录（默认 D:\comfy-worker）
    3) 生成 config.json（kind=image、本机名做实例名、指向本机 ComfyUI）
    4) 放进 img_config.json（NAS 图片队列取单 + 生图库）和两个工作流
    5) 注册三个计划任务：ComfyUI 本体 / 接单程序 / 看门狗
    6) 启动并验收

  用法：
    双击「④ 安装接单程序.bat」
    可选：-WorkerDir D:\comfy-worker   -ComfyRoot D:\comfyui\ComfyUI-aki-v1.6   -Check（只体检）
#>
[CmdletBinding()]
param(
    [string]$WorkerDir = '',
    [string]$ComfyRoot = '',
    [switch]$Check
)

$ErrorActionPreference = 'Stop'
$Kit = $PSScriptRoot
$SrcDir = Join-Path $Kit 'files'
$Log = New-Object System.Collections.ArrayList
$TaskComfy = 'ComfyImageServer'
$TaskWorker = 'ComfyImageWorker'
$TaskWatchdog = 'ComfyImageWatchdog'

function Say($t = '', $c = 'Gray') { Write-Host $t -ForegroundColor $c; [void]$Log.Add([string]$t) }
function Ok($t) { Say ('  [OK]   ' + $t) 'Green' }
function Warn($t) { Say ('  [注意] ' + $t) 'Yellow' }
function Bad($t) { Say ('  [失败] ' + $t) 'Red' }

function Find-ComfyRoot {
    try {
        $procs = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
                   Where-Object { $_.Name -match '^python' -and $_.CommandLine -and $_.CommandLine -match 'main\.py' })
        $listen = @(Get-NetTCPConnection -LocalPort 8188 -State Listen -ErrorAction SilentlyContinue)
        $owner = 0
        if ($listen.Count -gt 0) { $owner = $listen[0].OwningProcess }
        foreach ($p in ($procs | Where-Object { $_.ProcessId -eq $owner }) + $procs) {
            $m = [regex]::Match([string]$p.CommandLine, '(?i)([A-Za-z]:\\[^"\s]*)\\ComfyUI\\main\.py')
            if ($m.Success -and (Test-Path (Join-Path $m.Groups[1].Value 'ComfyUI\main.py'))) {
                return $m.Groups[1].Value
            }
        }
    } catch {}
    foreach ($d in 'C', 'D', 'E', 'F') {
        foreach ($n in 'cmofyui\ComfyUI-aki-v1.6', 'comfyui\ComfyUI-aki-v1.6', 'ComfyUI-aki-v1.6', 'comfyui') {
            $c = Join-Path ($d + ':\') $n
            if (Test-Path (Join-Path $c 'ComfyUI\main.py')) { return $c }
        }
    }
    return $null
}

Say '============================================================'
Say ('  图片机接入   计算机 ' + $env:COMPUTERNAME + '   ' + (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'))
Say '============================================================'

# ---------- 0 防呆 ----------
Say ''
Say '=== 0/8 检查这台机器现在的身份 ==='
$videoTask = Get-ScheduledTask -TaskName 'ComfyVideoWorker' -ErrorAction SilentlyContinue
if ($videoTask) {
    Bad '这台机器已经装了【视频】接单程序（ComfyVideoWorker）'
    Say '  一台机器只能跑一条线：视频机装了图片程序会抢同一块显卡，心跳也会打架。'
    Say '  确实要把这台从视频改成图片，请先在管理员 PowerShell 里执行：'
    Say '    Unregister-ScheduledTask -TaskName ComfyVideoWorker -Confirm:$false'
    Say '  然后重启本安装包。'
    Read-Host '按回车退出'
    exit 3
}
$old = Get-ScheduledTask -TaskName $TaskWorker -ErrorAction SilentlyContinue
if ($old) { Warn '这台机器已经装了图片接单程序，本次会覆盖配置并重注册任务' }

# ---------- 1 定位 ----------
Say ''
Say '=== 1/8 定位 ComfyUI ==='
if (-not $ComfyRoot) { $ComfyRoot = Find-ComfyRoot }
if (-not $ComfyRoot -or -not (Test-Path (Join-Path $ComfyRoot 'ComfyUI\main.py'))) {
    Bad '没找到 ComfyUI（应含 ComfyUI\main.py）。先启动一次 ComfyUI，或用 -ComfyRoot 指定'
    Read-Host '按回车退出'
    exit 1
}
Ok ('ComfyUI 根目录 = ' + $ComfyRoot)
$Comfy = Join-Path $ComfyRoot 'ComfyUI'

# 沿用当前在跑的 ComfyUI 启动参数，保证自启后行为一致
$launchArgs = @()
try {
    $p = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
           Where-Object { $_.Name -match '^python' -and $_.CommandLine -match 'main\.py' } |
           Select-Object -First 1)
    if ($p) {
        $m2 = [regex]::Match([string]$p.CommandLine, '(?i)main\.py["'']?\s+(.*)$')
        if ($m2.Success) {
            $launchArgs = @($m2.Groups[1].Value.Trim() -split '\s+' | Where-Object { $_ -and $_ -ne '--auto-launch' })
        }
    }
} catch {}
if ($launchArgs.Count -eq 0) { $launchArgs = @('--listen', '--preview-method', 'none') }
Ok ('ComfyUI 启动参数：' + ($launchArgs -join ' '))

if (-not $WorkerDir) {
    if (Test-Path 'D:\') { $WorkerDir = 'D:\comfy-worker' } else { $WorkerDir = 'C:\comfy-worker' }
}
Say ('  工作目录 = ' + $WorkerDir)

# ---------- 2 体检 ----------
Say ''
Say '=== 2/8 环境体检（节点 / 模型） ==='
$py = $null
foreach ($c in (Join-Path $ComfyRoot 'python\python.exe'),
                (Join-Path $ComfyRoot '.venv\Scripts\python.exe')) {
    if (Test-Path $c) { $py = $c; break }
}
if (-not $py) {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) { $py = $cmd.Source }
}
if (-not $py) { Bad '找不到 python'; Read-Host '按回车退出'; exit 2 }
Ok ('python = ' + $py)
& $py -c "import requests" 2>$null
if ($LASTEXITCODE -ne 0) {
    Bad ($py + ' 里没有 requests，接单程序跑不起来')
    Say ('  修：& "' + $py + '" -m pip install requests')
    Read-Host '按回车退出'
    exit 2
}
Ok 'requests 已就绪'

$envReport = Join-Path $WorkerDir 'logs\env_check.txt'
New-Item -ItemType Directory -Path (Split-Path $envReport) -Force | Out-Null
& $py (Join-Path $SrcDir 'check_image_env.py') --report $envReport --comfy-root $ComfyRoot 2>&1 | Out-Null
$envCode = $LASTEXITCODE
if (Test-Path $envReport) { Get-Content $envReport -Encoding UTF8 | ForEach-Object { Say ('  ' + $_) } }
if ($envCode -ne 0) {
    Warn '环境没全绿（模型或插件缺）。可以继续装，但出图前必须补齐，否则每个任务都会失败。'
    $go = Read-Host '  仍然继续安装？输入 Y 继续，直接回车放弃'
    if ($go -notmatch '^[Yy]') { Say '已取消，什么都没改。'; Read-Host '按回车退出'; exit 4 }
}

if ($Check) {
    Say ''
    Say '=== 体检模式，未做任何修改 ==='
    Read-Host '按回车退出'
    exit 0
}

# ---------- 3 复制程序 ----------
Say ''
Say '=== 3/8 复制接单程序 ==='
New-Item -ItemType Directory -Path $WorkerDir -Force | Out-Null
$files = @('img_local_worker.py', 'comfy_video_worker.py', 'image_pipeline.py', 'prompt_source.py',
           'task_router.py', 'workflow_convert.py', 'start_comfyui.py', 'comfy_watchdog.py',
           'check_image_env.py')
foreach ($f in $files) {
    $s = Join-Path $SrcDir $f
    if (Test-Path $s) { Copy-Item $s (Join-Path $WorkerDir $f) -Force; Ok ('复制 ' + $f) }
    else { Bad ('包里缺 ' + $f); Read-Host '按回车退出'; exit 5 }
}
$dstWf = Join-Path $WorkerDir 'api_workflows'
New-Item -ItemType Directory -Path $dstWf -Force | Out-Null
Copy-Item (Join-Path $SrcDir 'api_workflows\*.json') $dstWf -Force
Ok ('复制工作流 ' + (@(Get-ChildItem $dstWf -Filter *.json).Count) + ' 个')
Copy-Item (Join-Path $SrcDir 'img_config.json') (Join-Path $WorkerDir 'img_config.json') -Force
Ok '复制 img_config.json（NAS 图片队列取单）'
foreach ($d in 'logs', 'state', 'tmp', 'tmp\img_incoming') {
    New-Item -ItemType Directory -Path (Join-Path $WorkerDir $d) -Force | Out-Null
}

# ---------- 4 写配置 ----------
Say ''
Say '=== 4/8 写 config.json ==='
$cfgPath = Join-Path $WorkerDir 'config.json'
if (Test-Path $cfgPath) {
    $bak = $cfgPath + '.bak_' + (Get-Date -Format 'yyyyMMdd_HHmmss')
    Copy-Item $cfgPath $bak -Force
    Warn ('旧配置已备份：' + (Split-Path $bak -Leaf))
}
$cfg = Get-Content (Join-Path $SrcDir 'config.image.template.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$cfg.runtime.comfy_root = $ComfyRoot
$cfg.runtime.instance_name = $env:COMPUTERNAME
$cfg.runtime.comfy_args = $launchArgs
$cfg.comfy.output_dir = (Join-Path $Comfy 'output')
$utf8 = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText($cfgPath, ($cfg | ConvertTo-Json -Depth 10), $utf8)
Ok ('配置已写：实例名=' + $env:COMPUTERNAME + '，kind=image')
Ok ('生图库 = ' + $cfg.nas.root)

# ---------- 5 计划任务 ----------
Say ''
Say '=== 5/8 注册计划任务 ==='
$userId = $env:USERDOMAIN + '\' + $env:USERNAME
$principal = New-ScheduledTaskPrincipal -UserId $userId -LogonType Interactive -RunLevel Highest
$pyw = Join-Path $ComfyRoot 'python\pythonw.exe'
if (-not (Test-Path $pyw)) { $pyw = $py }

$s1 = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
      -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
$t1 = New-ScheduledTaskTrigger -AtLogOn
try { $t1.Delay = 'PT10S' } catch {}
$a1 = New-ScheduledTaskAction -Execute $pyw -Argument ('"' + (Join-Path $WorkerDir 'start_comfyui.py') + '"') -WorkingDirectory $WorkerDir
Unregister-ScheduledTask -TaskName $TaskComfy -Confirm:$false -ErrorAction SilentlyContinue
Register-ScheduledTask -TaskName $TaskComfy -Action $a1 -Trigger $t1 -Settings $s1 -Principal $principal `
    -Description 'ComfyUI 本体（开机自启，无窗口）' -Force | Out-Null
Ok ('已注册 ' + $TaskComfy)

$s2 = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
      -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew `
      -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
$t2 = New-ScheduledTaskTrigger -AtLogOn
try { $t2.Delay = 'PT30S' } catch {}
$a2 = New-ScheduledTaskAction -Execute $pyw -Argument ('"' + (Join-Path $WorkerDir 'img_local_worker.py') + '"') -WorkingDirectory $WorkerDir
Unregister-ScheduledTask -TaskName $TaskWorker -Confirm:$false -ErrorAction SilentlyContinue
Register-ScheduledTask -TaskName $TaskWorker -Action $a2 -Trigger $t2 -Settings $s2 -Principal $principal `
    -Description '图片接单（从 NAS 图片队列取单，kind=image）' -Force | Out-Null
Ok ('已注册 ' + $TaskWorker)

$s3 = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
      -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 10)
$t3a = New-ScheduledTaskTrigger -AtLogOn
$t3b = New-ScheduledTaskTrigger -Once -At ((Get-Date).AddMinutes(1)) `
       -RepetitionInterval (New-TimeSpan -Minutes 2) -RepetitionDuration (New-TimeSpan -Days 3650)
$a3 = New-ScheduledTaskAction -Execute $pyw -Argument ('"' + (Join-Path $WorkerDir 'comfy_watchdog.py') + '"') -WorkingDirectory $WorkerDir
Unregister-ScheduledTask -TaskName $TaskWatchdog -Confirm:$false -ErrorAction SilentlyContinue
Register-ScheduledTask -TaskName $TaskWatchdog -Action $a3 -Trigger @($t3a, $t3b) -Settings $s3 -Principal $principal `
    -Description 'ComfyUI 看门狗（每 2 分钟巡检 8188，掉了自动拉起）' -Force | Out-Null
Ok ('已注册 ' + $TaskWatchdog)

# ---------- 6 起 ComfyUI ----------
Say ''
Say '=== 6/8 启动 ComfyUI ==='
$up = $false
try { Invoke-RestMethod -Uri 'http://127.0.0.1:8188/system_stats' -TimeoutSec 3 | Out-Null; $up = $true } catch {}
if ($up) {
    Ok 'ComfyUI 已经在跑'
} else {
    Start-ScheduledTask -TaskName $TaskComfy
    Say '  正在等 8188 起来（最多 3 分钟）...'
    for ($i = 0; $i -lt 90; $i++) {
        try { Invoke-RestMethod -Uri 'http://127.0.0.1:8188/system_stats' -TimeoutSec 3 | Out-Null; $up = $true; break }
        catch { Start-Sleep -Seconds 2 }
    }
    if ($up) { Ok 'ComfyUI 已就绪' }
    else { Warn ('3 分钟没起来，看 ' + (Join-Path $ComfyRoot 'comfyui_autostart.log')) }
}

# ---------- 7 自检 ----------
Say ''
Say '=== 7/8 接单程序自检 ==='
Push-Location $WorkerDir
$checkTxt = Join-Path $WorkerDir 'logs\check.txt'
try {
    & $py (Join-Path $WorkerDir 'img_local_worker.py') --check --limit 3 2>&1 |
        Out-File -FilePath $checkTxt -Encoding UTF8
    $chk = $LASTEXITCODE
} finally { Pop-Location }
if (Test-Path $checkTxt) { Get-Content $checkTxt -Encoding UTF8 | ForEach-Object { Say ('  ' + $_) } }
if ($chk -eq 0) { Ok '自检通过：ComfyUI 通、工作流在、队列能取到单' }
else { Warn '自检没过（上面有原因）。常见：ComfyUI 没起来、图片队列打不开、工作流文件缺。' }

# ---------- 8 起接单 ----------
Say ''
Say '=== 8/8 启动接单程序 ==='
Start-ScheduledTask -TaskName $TaskWorker
Start-Sleep -Seconds 6
$wlog = Join-Path $WorkerDir 'logs\img_local_worker.log'
if (Test-Path $wlog) {
    Say '  日志最后 15 行：'
    Get-Content $wlog -Tail 15 -Encoding UTF8 | ForEach-Object { Say ('    ' + $_) }
} else {
    Warn ('没看到日志 ' + $wlog + '，接单程序可能没起来')
}
$proc = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
          Where-Object { $_.CommandLine -like '*img_local_worker.py*' -and $_.Name -match 'python' })
Ok ('接单进程 ' + $proc.Count + ' 个')

Say ''
Say '============================================================'
Say '  装完了，验收三件事：'
Say '    1) 本窗口日志里应有「[启动] 取单来源=NasSource」'
Say ('    2) 打开看板「图片」页，多一台 ' + $env:COMPUTERNAME)
Say '    3) 发一单图片任务，看生图库分类目录是否多出 task_<id>_1.jpg'
Say ''
Say '  日常操作：双击工作目录里的「启动图片服务.bat」「停止图片服务.bat」'
Say '  关闭自启：双击「看门狗开关.bat」选 [1]'
Say '============================================================'
try {
    $diag = '\\192.168.202.11\设计素材交付专用\素材Agent\_监控\诊断'
    if (Test-Path $diag) {
        $lp = Join-Path $diag ($env:COMPUTERNAME + '-图片机安装-' + (Get-Date -Format 'MMdd-HHmm') + '.log')
        [System.IO.File]::WriteAllLines($lp, $Log, $utf8)
        Say ('  过程记录：' + $lp) 'DarkGray'
    }
} catch {}
Read-Host '按回车退出'
