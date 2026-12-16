$ErrorActionPreference = 'Continue'
$stamp = (Get-Date).ToString('MMdd-HHmmss', [System.Globalization.CultureInfo]::InvariantCulture)
$out = "\\192.168.202.11\设计素材交付专用\素材Agent\_监控\诊断\双开-$env:COMPUTERNAME-$stamp.txt"
$sb = New-Object System.Text.StringBuilder
function W($t) { [void]$sb.AppendLine([string]$t) }

W "==== 主机 $env:COMPUTERNAME   用户 $env:USERNAME   $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') ===="
W ""

W "==== 1. python 类进程（关键：数量应只有 1 个 worker） ===="
$procs = @(Get-CimInstance Win32_Process -Filter "Name like 'python%'" -ErrorAction SilentlyContinue)
$wp = @($procs | Where-Object { $_.CommandLine -match 'comfy_video_worker' })
W ("python 进程总数: " + $procs.Count + "   其中 worker 进程: " + $wp.Count)
W ""
foreach ($p in $procs) {
    $mb = [math]::Round($p.WorkingSetSize / 1MB)
    $ct = '?'
    if ($p.CreationDate) { $ct = $p.CreationDate.ToString('MM-dd HH:mm:ss') }
    $cmd = $p.CommandLine
    if (-not $cmd) { $cmd = '(读不到命令行，可能权限不足)' }
    W ("PID {0,-7} 启动 {1}  内存 {2,5} MB  |  {3}" -f $p.ProcessId, $ct, $mb, $cmd)
}
W ""

W "==== 2. 持锁文件 ===="
foreach ($d in @('C:\comfy-worker', 'D:\comfy-worker', 'E:\comfy-worker')) {
    if (-not (Test-Path $d)) { continue }
    $lk = Join-Path $d 'state\worker.lock'
    if (Test-Path $lk) {
        W ("---- " + $lk)
        W ("内容: " + ((Get-Content $lk -Raw -ErrorAction SilentlyContinue) -replace "`r?`n", ' '))
    }
}
W ""

W "==== 3. worker 目录与代码指纹 ===="
foreach ($d in @('C:\comfy-worker', 'D:\comfy-worker')) {
    if (Test-Path $d) {
        W ("---- " + $d)
        $py = Join-Path $d 'comfy_video_worker.py'
        if (Test-Path $py) {
            $h = (Get-FileHash $py -Algorithm MD5).Hash.ToLower().Substring(0, 8)
            $it = Get-Item $py
            W ("comfy_video_worker.py  md5=" + $h + "  " + $it.Length + " B  改于 " + $it.LastWriteTime.ToString('MM-dd HH:mm'))
        }
        Get-ChildItem $d -Filter '*.bat' -ErrorAction SilentlyContinue | ForEach-Object {
            W ("  bat: " + $_.Name + "  改于 " + $_.LastWriteTime.ToString('MM-dd HH:mm'))
        }
    }
}
W ""

W "==== 4. 计划任务（含 comfy / worker / python 关键字） ===="
try {
    $sch = schtasks /query /fo list /v 2>$null | Out-String
    $lines = $sch -split "`r?`n"
    for ($i = 0; $i -lt $lines.Count; $i++) {
        if ($lines[$i] -match 'comfy|worker|python') {
            $s = [Math]::Max(0, $i - 4); $e = [Math]::Min($lines.Count - 1, $i + 2)
            for ($j = $s; $j -le $e; $j++) { if ($lines[$j].Trim()) { W ("  " + $lines[$j].Trim()) } }
            W "  ---"
        }
    }
} catch {
    W "  (schtasks 读取失败: $_)"
}
W ""

W "==== 5. 开机自启项 ===="
$su = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Startup'
if (Test-Path $su) {
    Get-ChildItem $su -ErrorAction SilentlyContinue | ForEach-Object { W ("  Startup: " + $_.Name) }
}
foreach ($rk in @('HKCU:\Software\Microsoft\Windows\CurrentVersion\Run', 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Run')) {
    $kv = Get-ItemProperty $rk -ErrorAction SilentlyContinue
    if ($kv) {
        $kv.PSObject.Properties | Where-Object { $_.Name -notmatch '^PS' } | ForEach-Object {
            W ("  " + $rk.Split('\')[0] + " Run: " + $_.Name + " = " + $_.Value)
        }
    }
}
W ""

W "==== 6. worker 日志尾部（看是否有两个进程交替领单） ===="
foreach ($d in @('C:\comfy-worker', 'D:\comfy-worker')) {
    $lg = Join-Path $d 'logs\comfy_video_worker.log'
    if (Test-Path $lg) {
        W ("---- " + $lg + "  (" + [math]::Round((Get-Item $lg).Length / 1KB) + " KB)")
        $tail = Get-Content $lg -Tail 60 -Encoding UTF8 -ErrorAction SilentlyContinue
        foreach ($t in $tail) { W ("  " + $t) }
    }
}

try {
    [System.IO.File]::WriteAllText($out, $sb.ToString(), (New-Object System.Text.UTF8Encoding($true)))
    Write-Host ""
    Write-Host "报告已写入:"
    Write-Host $out
    Write-Host ""
    if ($wp.Count -le 2) {
        Write-Host "worker 进程数: $($wp.Count)  （正常：pythonw 启动器 + 实际进程，最多 2 个）"
    } else {
        Write-Host "worker 进程数: $($wp.Count)  （偏多！正常最多 2 个，超过就是双开，用「修双开」清理）"
    }
} catch {
    Write-Host "写报告失败: $_"
}
