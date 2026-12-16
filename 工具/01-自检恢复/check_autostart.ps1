# 自启检查（只读，不改任何东西）
# 双击「自启检查.bat」即可，报告写到 NAS 的 _监控\诊断\自启-<实例>-<时间>.txt

$ErrorActionPreference = 'SilentlyContinue'

$out = New-Object System.Collections.ArrayList
function L([string]$s) { [void]$out.Add($s); Write-Output $s }

# ---- 定位安装目录 ----
$base = $null
foreach ($c in @('D:\comfy-worker', 'C:\comfy-worker', 'E:\comfy-worker')) {
    if (Test-Path (Join-Path $c 'comfy_video_worker.py')) { $base = $c; break }
}

# ---- 实例名 ----
$inst = $env:COMPUTERNAME
if ($base) {
    try {
        $cfg = Get-Content (Join-Path $base 'config.json') -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($cfg.runtime -and $cfg.runtime.instance_name) { $inst = $cfg.runtime.instance_name }
    } catch { }
}

$isAdmin = $false
try {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    $isAdmin = (New-Object Security.Principal.WindowsPrincipal($id)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
} catch { }

L '=========================================='
L (' 自启检查   实例=' + $inst + '   计算机=' + $env:COMPUTERNAME)
L (' 采样时间   ' + (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'))
L (' 安装目录   ' + ($(if ($base) { $base } else { '未找到' })))
L (' 是否管理员 ' + $isAdmin)
L '=========================================='
L ''

# ---- 系统启动时间 ----
$bootLine = ''
try {
    $boot = (Get-CimInstance Win32_OperatingSystem).LastBootUpTime
    $mins = [int]((Get-Date) - $boot).TotalMinutes
    $bootLine = ('系统启动   ' + $boot.ToString('MM-dd HH:mm:ss') + '   已运行 ' + [int]($mins / 60) + ' 小时 ' + ($mins % 60) + ' 分')
    L $bootLine
} catch { L '系统启动   读取失败' }

# ---- worker 进程 ----
$procs = @(Get-CimInstance Win32_Process -Filter "Name like 'python%'" | Where-Object { $_.CommandLine -match 'comfy_video_worker' })
$dash = @(Get-CimInstance Win32_Process -Filter "Name like 'python%'" | Where-Object { $_.CommandLine -match 'dashboard\.py' })
$workerStart = $null
if ($procs.Count -gt 0) {
    $workerStart = ($procs | Sort-Object CreationDate | Select-Object -First 1).CreationDate
    L ('worker进程 ' + $procs.Count + ' 个，最早启动于 ' + $workerStart.ToString('MM-dd HH:mm:ss') + '   PID=' + (($procs | ForEach-Object { $_.ProcessId }) -join ','))
} else {
    L 'worker进程 0 个（没在跑）'
}
L ('看板进程   ' + $dash.Count + ' 个')

# ---- ComfyUI 端口 ----
$c = New-Object System.Net.Sockets.TcpClient
$port = $false
try {
    $iar = $c.BeginConnect('127.0.0.1', 8188, $null, $null)
    if ($iar.AsyncWaitHandle.WaitOne(800, $false)) { $c.EndConnect($iar); $port = $true }
} catch { } finally { $c.Close() }
L ('ComfyUI    8188 ' + $(if ($port) { '可连' } else { '连不上' }))
L ''

# ---- 三个计划任务 ----
L '---- 计划任务 ----'
$expect = @(
    @('ComfyUIServer', 'start_comfyui.py'),
    @('ComfyVideoWorker', 'comfy_video_worker.py'),
    @('ComfyDashboard', 'dashboard.py')
)
$bad = New-Object System.Collections.ArrayList
foreach ($e in $expect) {
    $name = $e[0]
    $t = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
    if (-not $t) {
        L ('[缺失] ' + $name + '   —— 这台没有这个自启任务')
        [void]$bad.Add($name)
        continue
    }
    $ti = Get-ScheduledTaskInfo -TaskName $name -ErrorAction SilentlyContinue
    $trig = ''
    try { $trig = $t.Triggers[0].CimClass.CimClassName } catch { $trig = '无触发器' }
    $trigCn = switch -Wildcard ($trig) {
        '*Logon*'    { '登录时' }
        '*Boot*'     { '开机时' }
        '*Time*'     { '定时' }
        default      { $trig }
    }
    $limit = $t.Settings.ExecutionTimeLimit
    $limitCn = if ($limit -eq 'PT0S') { '不限时' } else { $limit }
    L ('[存在] ' + $name)
    L ('       状态=' + $t.State + '   触发=' + $trigCn + '   运行上限=' + $limitCn)
    L ('       执行=' + $t.Actions[0].Execute)
    L ('       参数=' + $t.Actions[0].Arguments)
    if ($ti) {
        L ('       上次运行=' + $ti.LastRunTime + '   结果=0x' + ('{0:X}' -f $ti.LastTaskResult))
    }
    if ($t.State -eq 'Disabled') { [void]$bad.Add($name + '(被禁用)') }
    if ($trig -notmatch 'Logon|Boot') { [void]$bad.Add($name + '(触发器不是登录/开机)') }
    if ($limit -ne 'PT0S') { [void]$bad.Add($name + '(有' + $limit + '运行上限)') }
}
L ''

# ---- 因果判定 ----
L '---- 判定 ----'
$verdict = ''
if (-not $base) {
    $verdict = 'FAIL  找不到接单程序目录'
} elseif (-not $port) {
    $verdict = 'FAIL  ComfyUI 没在跑（8188 连不上）'
} elseif ($procs.Count -lt 1) {
    $verdict = 'FAIL  worker 没在跑'
} elseif ($bad.Count -gt 0) {
    $verdict = 'WARN  任务有问题：' + ($bad -join '、')
} else {
    $verdict = 'PASS  三个自启任务齐全，触发方式正确，无不限时以外的异常'
}

# 系统重启后 worker 是否由自启拉起
if ($workerStart -and $boot) {
    $gap = [int](($workerStart - $boot).TotalMinutes)
    if ($gap -ge 0 -and $gap -le 10) {
        L ('证据：系统启动于 ' + $boot.ToString('HH:mm') + '，worker 进程启动于 ' + $workerStart.ToString('HH:mm') + '，间隔 ' + $gap + ' 分钟 → 这次是重启后由自启任务自动拉起的')
    } elseif ($gap -gt 10) {
        if ($mins -gt 720) {
            L ('说明：系统已连续运行 ' + [int]($mins / 60) + ' 小时没重启，这次数据验证不了自启效果（任务配置本身正常）')
        } else {
            L ('说明：worker 比系统启动晚 ' + $gap + ' 分钟，本次不是紧随重启启动（可能是后来手动跑的）')
        }
    } else {
        L ('说明：worker 启动时间早于系统启动时间，数据异常')
    }
}
L $verdict
L ''

# ---- 写报告到 NAS ----
$diag = '\\192.168.202.11\设计素材交付专用\素材Agent\_监控\诊断'
$saved = ''
if (Test-Path $diag) {
    $fn = '自启-' + $inst + '-' + (Get-Date -Format 'MMdd-HHmmss') + '.txt'
    $saved = Join-Path $diag $fn
    try {
        Set-Content -Path $saved -Value ($out -join "`r`n") -Encoding UTF8
        L ('报告已写入：' + $saved)
    } catch {
        L ('报告写入失败：' + $_.Exception.Message)
        $saved = ''
    }
} else {
    L 'NAS 诊断目录不可达，报告没写出去（把上面的文字截图发我也行）'
}

if ($env:CB_NO_PAUSE -ne '1') {
    Write-Output ''
    Write-Output '按任意键关闭...'
    $null = $Host.UI.RawUI.ReadKey('NoEcho,IncludeKeyDown')
}
