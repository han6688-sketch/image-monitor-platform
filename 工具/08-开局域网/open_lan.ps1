# -*- coding: utf-8 -*-
# open_lan.ps1  ——  一键开放 ComfyUI 的局域网访问
#
# 做四件事：
#   1. 找出本机的 ComfyUI（main.py）和它用的 python
#   2. 放行 Windows 防火墙入站 TCP 8188
#   3. 若 ComfyUI 只监听 127.0.0.1，按原命令行参数重启一次，改成 --listen 0.0.0.0
#   4. 自己验证 http://127.0.0.1:8188/system_stats，并把结论写到 NAS 诊断目录
#
# 参数：
#   -DryRun      只检查不动手（安全演练）
#   -Yes         需要重启时不询问，直接重启
#   -Port 8188   端口

param(
    [switch]$DryRun,
    [switch]$Yes,
    [int]$Port = 8188
)

$ErrorActionPreference = 'Continue'
$script:log = New-Object System.Collections.ArrayList

function Say {
    param([string]$text = '', [string]$color = 'Gray')
    Write-Host $text -ForegroundColor $color
    [void]$script:log.Add($text)
}
function Blank { Say '' }

Say '============================================================' 'Cyan'
Say ("  开放局域网访问  ·  端口 {0}" -f $Port) 'Cyan'
Say ("  计算机名 {0}    时间 {1}" -f $env:COMPUTERNAME, (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')) 'Cyan'
Say '============================================================' 'Cyan'
if ($DryRun) { Say '  [试运行模式] 只检查，不修改任何设置' 'Yellow' }
Blank

# ---------------------------------------------------------------- 1. 定位
function Find-ComfyMain {
    $hits = New-Object System.Collections.ArrayList
    $drives = @(Get-PSDrive -PSProvider FileSystem -ErrorAction SilentlyContinue |
                Where-Object { $_.Root -match '^[A-Za-z]:\\$' } | ForEach-Object { $_.Root })
    foreach ($d in $drives) {
        $dirs = @(Get-ChildItem -LiteralPath $d -Directory -ErrorAction SilentlyContinue |
                  Where-Object { $_.Name -match 'comfy|cmofy|aki|秋叶' })
        foreach ($dir in $dirs) {
            $c2 = Join-Path $dir.FullName 'ComfyUI\main.py'
            $c1 = Join-Path $dir.FullName 'main.py'
            if (Test-Path -LiteralPath $c2) { [void]$hits.Add($c2); continue }
            if (Test-Path -LiteralPath $c1) { [void]$hits.Add($c1); continue }
            $sub = @(Get-ChildItem -LiteralPath $dir.FullName -Directory -ErrorAction SilentlyContinue |
                     Where-Object { $_.Name -eq 'ComfyUI' })
            foreach ($s in $sub) {
                $c3 = Join-Path $s.FullName 'main.py'
                if (Test-Path -LiteralPath $c3) { [void]$hits.Add($c3) }
            }
            # 再往下探两层（秋叶整合包：<根>\ComfyUI-aki-v1.6\ComfyUI\main.py）
            $deep = @(Get-ChildItem -LiteralPath $dir.FullName -Directory -Recurse -Depth 2 -ErrorAction SilentlyContinue |
                      Where-Object { Test-Path -LiteralPath (Join-Path $_.FullName 'main.py') })
            foreach ($d2 in $deep) { [void]$hits.Add((Join-Path $d2.FullName 'main.py')) }
        }
    }
    return $hits
}

function Guess-Python([string]$mainPy) {
    $comfyDir = Split-Path -Parent $mainPy
    $base = Split-Path -Parent $comfyDir
    $cands = @(
        (Join-Path $base 'python\python.exe'),
        (Join-Path $base 'python_embeded\python.exe'),
        (Join-Path $comfyDir '..\python\python.exe'),
        (Join-Path $comfyDir '..\python_embeded\python.exe')
    )
    foreach ($c in $cands) {
        try { if (Test-Path -LiteralPath $c) { return (Resolve-Path -LiteralPath $c).Path } } catch {}
    }
    return $null
}

Say '[1/4] 查找 ComfyUI' 'White'

$procs = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
           Where-Object { $_.Name -match '^python' -and $_.CommandLine -and $_.CommandLine -match 'main\.py' })

$mainPy = $null
if ($procs.Count -gt 0) {
    Say ("  正在运行的 ComfyUI 进程 {0} 个：" -f $procs.Count)
    foreach ($p in $procs) {
        $short = $p.CommandLine
        if ($short.Length -gt 150) { $short = $short.Substring(0, 150) + '...' }
        Say ("    PID {0}  {1}" -f $p.ProcessId, $short)
    }
    # 多实例时优先挑真正监听目标端口的进程
    $early = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
    $ownerPid = 0
    if ($early.Count -gt 0) { $ownerPid = $early[0].OwningProcess }
    $primary = $procs | Where-Object { $_.ProcessId -eq $ownerPid } | Select-Object -First 1
    if (-not $primary) {
        $primary = $procs | Where-Object { $_.CommandLine -match '(?i)--listen\s+(?!--)\S' } | Select-Object -First 1
    }
    if (-not $primary) { $primary = $procs | Select-Object -First 1 }
    if ($primary -and $primary.ProcessId -ne $procs[0].ProcessId) {
        Say ("  采用 PID {0} 作为主实例（它占着 {1}）" -f $primary.ProcessId, $Port) 'DarkGray'
    }

    $cmd = $primary.CommandLine
    $q = [regex]::Match($cmd, '(?i)"([A-Za-z]:\\[^"]*main\.py)"')
    if ($q.Success) {
        $mainPy = $q.Groups[1].Value
    } else {
        $cands = @([regex]::Matches($cmd, '(?i)[A-Za-z]:\\[^"\s]*main\.py') | ForEach-Object { $_.Value })
        if ($cands.Count -gt 0) { $mainPy = $cands[$cands.Count - 1] }
        else {
            # 命令行里是相对路径（ComfyUI/main.py），按 python.exe 所在整合包根目录拼
            $r = [regex]::Match($cmd, '(?i)([\w\.\-\\/]*main\.py)')
            if ($r.Success -and $primary.ExecutablePath) {
                $base = Split-Path -Parent (Split-Path -Parent $primary.ExecutablePath)
                $cand = Join-Path $base ($r.Value -replace '/', '\')
                if (Test-Path -LiteralPath $cand) {
                    $mainPy = (Resolve-Path -LiteralPath $cand).Path
                    Say ("  命令行是相对路径，已按 python.exe 推出: {0}" -f $mainPy) 'DarkGray'
                }
            }
        }
    }
} else {
    Say '  没有检测到正在运行的 ComfyUI 进程'
}

if (-not $mainPy) {
    $hits = Find-ComfyMain
    if ($hits.Count -gt 0) {
        $mainPy = $hits[0]
        Say ("  在磁盘上找到 ComfyUI: {0}" -f $mainPy)
        if ($hits.Count -gt 1) {
            Say '  另外还找到：'
            for ($i = 1; $i -lt $hits.Count; $i++) { Say ("    {0}" -f $hits[$i]) 'DarkGray' }
            Say '  将使用第一个'
        }
    }
}

$pythonExe = $null
if ($procs.Count -gt 0 -and $primary) { $pythonExe = $primary.ExecutablePath }
if (-not $pythonExe -and $mainPy) { $pythonExe = Guess-Python $mainPy }

if ($mainPy)     { Say ("  ComfyUI : {0}" -f $mainPy) 'Green' } else { Say '  [ERR] 找不到 ComfyUI 的 main.py' 'Red' }
if ($pythonExe)  { Say ("  python  : {0}" -f $pythonExe) 'Green' } else { Say '  [ERR] 找不到 python.exe' 'Red' }
Blank

# ---------------------------------------------------------------- 2. 现状
Say '[2/4] 当前状态' 'White'

$listen = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
$bindsLan = $false
if ($listen.Count -eq 0) {
    Say ("  端口 {0} : 没有在监听（ComfyUI 未启动，或启动后崩溃）" -f $Port) 'Yellow'
} else {
    $addrs = ($listen | ForEach-Object { $_.LocalAddress }) | Sort-Object -Unique
    Say ("  端口 {0} : 监听中  地址 = {1}  PID = {2}" -f $Port, ($addrs -join ', '), $listen[0].OwningProcess)
    foreach ($a in $addrs) {
        if ($a -eq '0.0.0.0' -or $a -eq '::') { $bindsLan = $true }
    }
    if ($bindsLan) { Say '            已对局域网开放' 'Green' }
    else { Say '            只监听本机回环，外部连不进来' 'Yellow' }
}

$fwProfiles = @(Get-NetFirewallProfile -ErrorAction SilentlyContinue)
$fwOn = @($fwProfiles | Where-Object { $_.Enabled -eq $true })
if ($fwOn.Count -eq 0) { Say '  防火墙   : 三个配置文件全部关闭，不需要放行' 'Green' }
else { Say ("  防火墙   : 开启中（{0}）" -f (($fwOn | ForEach-Object { $_.Name }) -join '/')) }
Blank

# ---------------------------------------------------------------- 3. 防火墙
Say '[3/4] 放行防火墙入站端口' 'White'
$ruleName = "ComfyUI-$Port"
$old = @(Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue)
if ($old.Count -gt 0) {
    $enabled = @($old | Where-Object { $_.Enabled -eq 'True' })
    if ($enabled.Count -gt 0) { Say ("  规则 {0} 已存在且已启用" -f $ruleName) 'Green' }
    else { Say ("  规则 {0} 存在但被禁用" -f $ruleName) 'Yellow' }
} else {
    Say ("  还没有规则 {0}" -f $ruleName) 'Yellow'
}

if ($fwOn.Count -eq 0) {
    Say '  防火墙没开，跳过'
} elseif ($DryRun) {
    Say '  [试运行] 不实际修改'
} else {
    try {
        if ($old.Count -gt 0) { Remove-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue }
        New-NetFirewallRule -DisplayName $ruleName -Direction Inbound -Protocol TCP `
            -LocalPort $Port -Action Allow -Profile Any -Enabled True -ErrorAction Stop | Out-Null
        $chk = @(Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue)
        if ($chk.Count -gt 0) { Say ("  [OK] 已添加：入站 TCP {0} 允许（域/专用/公用 全部）" -f $Port) 'Green' }
        else { Say '  [ERR] 规则没建成，可能被安全软件拦截' 'Red' }
    } catch {
        Say ("  [ERR] 添加规则失败：{0}" -f $_.Exception.Message) 'Red'
        Say '        若装了 360 / 火绒，请在它的网络防护里手动放行该端口' 'Yellow'
    }
}
Blank

# ---------------------------------------------------------------- 4. 监听
Say '[4/4] 监听地址' 'White'

function New-ArgsWithLan([string]$cmdline, [string]$exe) {
    $a = $cmdline
    # 去掉最前面的 exe（路径带空格时必须按已知 exe 长度切，否则会被空格截断）
    if ($exe -and $a.StartsWith('"')) {
        $a = $a.Substring(1 + $exe.Length)
        if ($a.StartsWith('"')) { $a = $a.Substring(1) }
        $a = $a.TrimStart()
    } elseif ($exe -and $a.StartsWith($exe)) {
        $a = $a.Substring($exe.Length).TrimStart()
    } else {
        $a = ($a -replace '^\s*("[^"]+"|\S+)', '').TrimStart()
    }
    # 只有 --listen 后面跟的是取值才算“带值形式”；跟另一个开关时属于裸开关
    if ($a -match '(?i)--listen[=\s]+(?!--)(\S+)') {
        $a = $a -replace '(?i)--listen[=\s]+(?!--)\S+', '--listen 0.0.0.0'
    } elseif ($a -match '(?i)--listen\b') {
        $a = $a -replace '(?i)--listen\b', '--listen 0.0.0.0'
    } else {
        $a = $a.TrimEnd() + ' --listen 0.0.0.0'
    }
    if ($a -notmatch '(?i)--port[\s=]') { $a = $a.TrimEnd() + (" --port {0}" -f $Port) }
    return $a.Trim()
}

$consoleLog = 'C:\comfyui_console.log'
$needRestart = $true
if ($bindsLan) {
    Say '  已经是 0.0.0.0，无需重启'
    $needRestart = $false
} elseif ($procs.Count -gt 0) {
    Say '  需要重启 ComfyUI 才会生效'
    if ($DryRun) {
        Say ("  [试运行] 将用参数重启：{0}" -f (New-ArgsWithLan $primary.CommandLine $primary.ExecutablePath)) 'DarkGray'
        $needRestart = $false
    } else {
        $go = $Yes
        if (-not $go) {
            Say ''
            Say '  重启会中断正在生成的图片，约 1~2 分钟恢复。' 'Yellow'
            $ans = Read-Host '  现在重启吗？(输入 Y 回车确认，其它键跳过)'
            if ($ans -match '^(y|Y)') { $go = $true }
        }
        if ($go -and -not $mainPy) {
            Say '  [ERR] 没定位到 main.py，无法自动重启。请用启动器（秋叶/绘世）把监听地址改成 0.0.0.0 后手动启动' 'Red'
            $needRestart = $false
        } elseif ($go) {
            $pid0 = $primary.ProcessId
            $newArgs = New-ArgsWithLan $primary.CommandLine $primary.ExecutablePath
            $workDir = Split-Path -Parent $mainPy
            Say ("  结束旧进程 PID {0}" -f $pid0) 'Yellow'
            Stop-Process -Id $pid0 -Force -ErrorAction SilentlyContinue
            Start-Sleep -Seconds 3
            try {
                Start-Process -FilePath $pythonExe -ArgumentList $newArgs -WorkingDirectory $workDir `
                    -WindowStyle Hidden -RedirectStandardOutput $consoleLog -RedirectStandardError "$consoleLog.err"
                Say ("  已启动：{0} {1}" -f $pythonExe, $newArgs) 'Green'
            } catch {
                Say ("  [ERR] 启动失败：{0}" -f $_.Exception.Message) 'Red'
                Say '        请用启动器（秋叶/绘世）把「监听地址」改成 0.0.0.0 后手动启动' 'Yellow'
            }
        } else {
            Say '  已跳过重启。可以稍后再说，或自己用启动器把监听地址改成 0.0.0.0'
            $needRestart = $false
        }
    }
} else {
    Say '  ComfyUI 没有在运行，直接以局域网模式启动'
    if ($DryRun) {
        Say ("  [试运行] 将执行：{0} {1} --listen 0.0.0.0 --port {2}" -f $pythonExe, $mainPy, $Port) 'DarkGray'
    } elseif ($pythonExe -and $mainPy) {
        try {
            Start-Process -FilePath $pythonExe -ArgumentList ('"' + $mainPy + '" --listen 0.0.0.0 --port ' + $Port) `
                -WorkingDirectory (Split-Path -Parent $mainPy) -WindowStyle Hidden `
                -RedirectStandardOutput $consoleLog -RedirectStandardError "$consoleLog.err"
            Say '  已启动（隐藏窗口），日志写 C:\comfyui_console.log' 'Green'
        } catch {
            Say ("  [ERR] 启动失败：{0}" -f $_.Exception.Message) 'Red'
        }
    } else {
        Say '  [ERR] 缺 python 或 main.py，无法自动启动，请用启动器手动启动' 'Red'
    }
}
Blank

# ---------------------------------------------------------------- 验收
Say '验收' 'White'
$ok = $false
$deadline = (Get-Date).AddSeconds(240)
while ((Get-Date) -lt $deadline) {
    try {
        $r = Invoke-WebRequest -Uri ("http://127.0.0.1:{0}/system_stats" -f $Port) -TimeoutSec 4 -UseBasicParsing
        if ($r.StatusCode -eq 200) { $ok = $true; break }
    } catch {}
    Start-Sleep -Seconds 3
}

if ($ok) {
    $ver = ''
    try {
        $j = Invoke-RestMethod -Uri ("http://127.0.0.1:{0}/system_stats" -f $Port) -TimeoutSec 5
        $ver = [string]$j.system.comfyui_version
    } catch {}
    Say ("  [OK] ComfyUI 已就绪  {0}" -f $ver) 'Green'
    $lan = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
             Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' })
    foreach ($ip in $lan) { Say ("  局域网地址: http://{0}:{1}" -f $ip.IPAddress, $Port) 'Green' }
    Say '  让另一台机器打开上面的地址，能出界面就彻底通了'
} else {
    Say '  [ERR] 240 秒内 http://127.0.0.1:8188 仍未响应' 'Red'
    if (Test-Path -LiteralPath $consoleLog) {
        Say '  启动日志最后 15 行：' 'Yellow'
        Get-Content -LiteralPath $consoleLog -Tail 15 -Encoding UTF8 | ForEach-Object { Say ("    " + $_) 'DarkGray' }
    }
}
Blank

# ---------------------------------------------------------------- 报告
$nasDir = '\\192.168.202.11\设计素材交付专用\素材Agent\_监控\诊断'
$fname = "开局域网-$env:COMPUTERNAME-$(Get-Date -Format 'MMdd-HHmmss').txt"
$written = $null
try {
    if (-not (Test-Path -LiteralPath $nasDir)) { throw 'NAS 目录不可达' }
    $target = Join-Path $nasDir $fname
    $script:log | Set-Content -LiteralPath $target -Encoding UTF8
    $written = $target
} catch {
    $target = Join-Path $env:TEMP $fname
    try { $script:log | Set-Content -LiteralPath $target -Encoding UTF8; $written = $target } catch {}
}
if ($written) { Say ("报告已保存: {0}" -f $written) 'Cyan' }

if ($DryRun) { Say '（试运行结束，未做任何修改）' 'Yellow' }
