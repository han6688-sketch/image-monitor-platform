param([string]$Dir = "", [switch]$Force, [switch]$DryRun)

$ErrorActionPreference = 'Continue'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$stamp = Get-Date -Format "yyMMdd-HHmmss"
$logPath = Join-Path $env:TEMP ("comfy-restart-" + $stamp + ".log")
$script:utf8 = New-Object System.Text.UTF8Encoding($false)
$script:logOk = $true
$HB_BASE = "\\192.168.202.11\设计素材交付专用\素材Agent\_监控\heartbeat"
$HB = Join-Path $HB_BASE ($env:COMPUTERNAME + ".json")

function Say($m = "") {
  Write-Host $m
  if ($script:logOk) {
    try { [System.IO.File]::AppendAllText($logPath, [string]$m + "`r`n", $script:utf8) } catch { $script:logOk = $false }
  }
}

function Save-Log {
  $base = "\\192.168.202.11\设计素材交付专用\素材Agent\_监控\诊断"
  $done = $false
  try {
    if (Test-Path $base) {
      Copy-Item -LiteralPath $logPath -Destination (Join-Path $base ("重启-" + $env:COMPUTERNAME + "-" + $stamp + ".log")) -Force -ErrorAction Stop
      $done = $true
    }
  } catch { }
  if ($done) { Write-Host ""; Write-Host "（过程日志已存到 NAS 诊断目录）" }
  else { Write-Host ""; Write-Host ("（NAS 写不进去，日志留在本机：" + $logPath + "）") }
}

function Test-WorkDir($p) {
  if (-not $p) { return $false }
  return ((Test-Path (Join-Path $p "comfy_video_worker.py")) -or (Test-Path (Join-Path $p "img_local_worker.py")))
}

function Read-HB {
  # 读本机心跳（容错：半截文件也能读出来）
  $o = $null
  try {
    if (-not (Test-Path $HB)) { return $null }
    $raw = Get-Content -LiteralPath $HB -Raw -Encoding UTF8 -ErrorAction Stop
    try { $o = $raw | ConvertFrom-Json } catch {
      $k = $raw.LastIndexOf("}")
      if ($k -gt 0) { try { $o = $raw.Substring(0, $k + 1) | ConvertFrom-Json } catch { } }
    }
  } catch { }
  return $o
}

Say "=============================================="
Say " 重启接单程序（这台机器：$env:COMPUTERNAME）"
Say " 时间：$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')"
Say "=============================================="
$isAdmin = $false
try {
  $id = [Security.Principal.WindowsIdentity]::GetCurrent()
  $isAdmin = [Security.Principal.WindowsPrincipal]::new($id).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
} catch { }
Say ("当前用户：{0}   管理员：{1}" -f $env:USERNAME, $isAdmin)
Say ""

# ---------------- 1. 找工作目录 ----------------
$cands = @()
if ($Dir) { $cands += $Dir }
$tgt = Join-Path $here 'target.txt'
if (Test-Path $tgt) { try { $cands += ((Get-Content -LiteralPath $tgt -Raw) -replace "`r|`n", "").Trim() } catch { } }
$cands += (Split-Path -Parent $here)
$cands += "D:\comfy-worker"
$cands += "C:\comfy-worker"
$cands += "E:\comfy-worker"
foreach ($d in (Get-PSDrive -PSProvider FileSystem -ErrorAction SilentlyContinue)) { $cands += (Join-Path $d.Root "comfy-worker") }

$work = $null
foreach ($c in $cands) {
  if (Test-WorkDir $c) { $work = (Resolve-Path $c).Path; break }
}
if (-not $work) {
  Say "[X] 没找到接单程序目录（找不到 comfy_video_worker.py / img_local_worker.py）"
  Say "    把本包放进 comfy-worker 目录再跑，或右键运行加 -Dir D:\comfy-worker"
  Save-Log
  Read-Host "按回车关闭"
  exit 2
}
Say "工作目录：$work"

$targets = @()
foreach ($n in @("img_local_worker.py", "comfy_video_worker.py")) {
  if (Test-Path (Join-Path $work $n)) { $targets += $n }
}
Say ("接单程序文件：" + ($targets -join ", "))
Say ""

# 心跳里的 pid：本机心跳是谁写的，那个进程就是"当前真正在接单的"
$hb0 = Read-HB
$hbPid = 0
if ($hb0 -and $hb0.pid) { $hbPid = [int]$hb0.pid }
if ($hb0) {
  $hbAge = -1
  try { $hbAge = [int](([DateTimeOffset]::UtcNow.ToUnixTimeSeconds()) - [int64]$hb0.updated_at) } catch { }
  Say ("心跳：status={0}  pid={1}  uptime={2}s  最后更新 {3} 秒前" -f $hb0.status, $hbPid, $hb0.uptime, $hbAge)
  Say ""
}

# ---------------- 2. 找正在跑的进程 ----------------
function Get-WorkerProcs {
  $all = @()
  try { $all = @(Get-CimInstance Win32_Process -Filter "Name LIKE 'python%'" -ErrorAction SilentlyContinue) } catch { }
  $out = @()
  foreach ($p in $all) {
    $hit = $false
    if ($p.CommandLine) {
      foreach ($n in $targets) { if ($p.CommandLine -like ("*" + $n + "*")) { $hit = $true; break } }
    }
    # 命令行读不到（别的账户 / SYSTEM 启动）：用心跳里的 pid 认
    if (-not $hit -and $hbPid -gt 0 -and [int]$p.ProcessId -eq $hbPid) { $hit = $true }
    if ($hit) { $out += $p }
  }
  return $out
}

$procs = @(Get-WorkerProcs)
$invisible = @($procs | Where-Object { -not $_.CommandLine })

if ($procs.Count -eq 0) {
  Say "现在没有接单程序在跑"
} else {
  Say ("正在运行的接单程序：共 {0} 个" -f $procs.Count)
  foreach ($p in $procs) {
    $mark = ""
    if (-not $p.CommandLine) { $mark = "  （看不到命令行：不是本账户启动的）" }
    Say ("  PID {0}  {1}  启动于 {2}{3}" -f $p.ProcessId, $p.Name, $p.CreationDate.ToString("MM-dd HH:mm:ss"), $mark)
  }
  # 同一秒前后出现的一对是 venv 的启动壳 + 真正的进程，算"一个"；隔很久的才是真的跑了两个
  $groups = @()
  foreach ($p in $procs) {
    $same = $false
    foreach ($g in $groups) {
      if ([math]::Abs(($p.CreationDate - $g).TotalSeconds) -lt 120) { $same = $true; break }
    }
    if (-not $same) { $groups += $p.CreationDate }
  }
  if ($groups.Count -gt 1) {
    Say ""
    Say ("[!] 这台机器上有 {0} 个不同时间启动的接单程序在同时跑 —— 这是心跳文件一直损坏、数字忽大忽小的原因" -f $groups.Count)
    Say "    本工具会把它们全部结束，只重新拉起一个。"
  }
}
Say ""

if ($DryRun) {
  Say "[演练模式] 到此为止，没有结束也没有启动任何进程。"
  Save-Log
  exit 0
}

# 有看不到命令行的进程、又不是管理员 -> 直接停手，别做半截事
if ($invisible.Count -gt 0 -and -not $isAdmin) {
  Say "[X] 有接单程序是别的账户（或系统）启动的，当前权限结束不了它。"
  Say "    什么都没动，请按下面这样做："
  Say "    关掉本窗口 -> 右键「③ 重启接单程序.bat」->「以管理员身份运行」"
  Save-Log
  Read-Host "按回车关闭"
  exit 3
}

# ---------------- 3. 记下启动方式（照原样拉起来） ----------------
$launch = $null
$first = $null
foreach ($p in $procs) { if ($p.CommandLine) { $first = $p; break } }
if ($first) {
  $exe = $first.ExecutablePath
  if (-not $exe) { $exe = Join-Path $work "pythonw.exe" }
  $cmd = [string]$first.CommandLine
  $argPart = ""
  if ($cmd) {
    if ($cmd.StartsWith('"')) {
      $i = $cmd.IndexOf('"', 1)
      if ($i -gt 0) { $argPart = $cmd.Substring($i + 1).Trim() }
    } else {
      $j = $cmd.IndexOf(' ')
      if ($j -gt 0) { $argPart = $cmd.Substring($j + 1).Trim() }
    }
  }
  if ($argPart) { $launch = @{ exe = $exe; args = $argPart } }
  Say ("原启动方式：" + $exe + " " + $argPart)
  Say ""
} elseif ($procs.Count -gt 0) {
  Say "原启动方式读不到（别的账户启动的），结束后按计划任务/默认方式拉起"
  Say ""
}

# ---------------- 4. 判断是否在出图 ----------------
$busy = $false
if ($hb0) {
  $st = [string]$hb0.status
  $tid = [string]$hb0.task_id
  Say ("心跳状态：{0}   当前任务：{1}" -f $st, $(if ($tid) { $tid } else { "无" }))
  if ($st -eq "working" -and $tid) { $busy = $true }
}

if ($busy -and -not $Force) {
  Say ""
  Say "[!] 这台机器手上有单在跑，强行重启会让那单卡在「处理中」"
  $ans = Read-Host "    确实要现在重启吗？输入 y 继续，直接回车放弃"
  if ($ans -ne "y" -and $ans -ne "Y") { Say "已放弃，什么都没改。"; Save-Log; Read-Host "按回车关闭"; exit 0 }
}

# ---------------- 5. 结束旧进程 ----------------
if ($procs.Count -gt 0) {
  foreach ($p in $procs) {
    try {
      Stop-Process -Id $p.ProcessId -Force -ErrorAction Stop
      Say ("已结束 PID " + $p.ProcessId)
    } catch {
      Say ("[X] 结束 PID {0} 失败：{1}" -f $p.ProcessId, $_.Exception.Message)
    }
  }
  Start-Sleep -Seconds 3
  $still = @(Get-WorkerProcs)
  if ($still.Count -gt 0) {
    Say ""
    Say "[X] 还有进程没结束："
    foreach ($p in $still) { Say ("    PID {0}  {1}" -f $p.ProcessId, $p.Name) }
    Say "    请右键「③ 重启接单程序.bat」->「以管理员身份运行」再试一次"
    Save-Log
    Read-Host "按回车关闭"
    exit 4
  }
  Say "旧进程已全部退出"
  Say ""
}

# ---------------- 6. 重新启动（只起一个） ----------------
# 先清掉「干完这单就下班」标记：上一轮 ① 被中断时它会留在盘上，
# 新进程一起来看到这个标记就会自己退出，看起来像"启动失败"
$stateDirs = @()
try {
  $cfgPath = Join-Path $work "config.json"
  if (Test-Path $cfgPath) {
    $cfgJson = Get-Content -LiteralPath $cfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $sd = [string]$cfgJson.runtime.state_dir
    if ($sd) {
      if (-not [System.IO.Path]::IsPathRooted($sd)) { $sd = Join-Path $work $sd }
      $stateDirs += $sd
    }
  }
} catch { }
$stateDirs += (Join-Path $work "state")
foreach ($sd in ($stateDirs | Select-Object -Unique)) {
  $flag = Join-Path $sd "STOP_AFTER_TASK"
  if (Test-Path $flag) {
    try {
      Remove-Item -LiteralPath $flag -Force -ErrorAction Stop
      Say ("已清掉遗留的下班标记：" + $flag)
    } catch {
      Say ("[注意] 下班标记删不掉（" + $flag + "），新进程可能一起来就退出")
    }
  }
}

$started = $false
if ($launch) {
  try {
    Start-Process -FilePath $launch.exe -ArgumentList $launch.args -WorkingDirectory $work -WindowStyle Hidden -ErrorAction Stop
    Say ("已按原方式启动：" + $launch.exe)
    $started = $true
  } catch {
    Say ("[注意] 直接启动失败：" + $_.Exception.Message)
  }
}

if (-not $started) {
  $allTasks = @()
  try { $allTasks = @(Get-ScheduledTask -ErrorAction SilentlyContinue) } catch { }
  foreach ($t in $allTasks) {
    foreach ($a in @($t.Actions)) {
      $hit = $false
      foreach ($n in $targets) { if ($a.Arguments -and $a.Arguments -like ("*" + $n + "*")) { $hit = $true } }
      if ($hit) {
        try { Start-ScheduledTask -TaskName $t.TaskName -ErrorAction Stop; Say ("已启动计划任务：" + $t.TaskName); $started = $true }
        catch { Say ("[注意] 启动任务 {0} 失败：{1}" -f $t.TaskName, $_.Exception.Message) }
      }
    }
  }
}

if (-not $started) {
  $pyw = $null
  $venv = Join-Path $work ".venv\Scripts\pythonw.exe"
  if (Test-Path $venv) { $pyw = $venv }
  if (-not $pyw) {
    foreach ($root in @("C:\", "D:\", "E:\")) {
      foreach ($d in @(Get-ChildItem $root -Directory -ErrorAction SilentlyContinue | Where-Object { $_.Name -like "*ComfyUI*" })) {
        $c = Join-Path $d.FullName "python\pythonw.exe"
        if (Test-Path $c) { $pyw = $c; break }
      }
      if ($pyw) { break }
    }
  }
  if (-not $pyw) {
    Say ""
    Say "[X] 找不到 pythonw.exe，也没找到计划任务。请手动双击原来的「启动接单.bat」"
    Save-Log
    Read-Host "按回车关闭"
    exit 5
  }
  $mainPy = "img_local_worker.py"
  if (-not (Test-Path (Join-Path $work $mainPy))) { $mainPy = "comfy_video_worker.py" }
  Start-Process -FilePath $pyw -ArgumentList ('"' + (Join-Path $work $mainPy) + '"') -WorkingDirectory $work -WindowStyle Hidden
  Say ("已直接启动：" + $pyw + " " + $mainPy)
}

Start-Sleep -Seconds 12
$new = @(Get-WorkerProcs)
Say ""
if ($new.Count -gt 0) {
  foreach ($p in $new) {
    Say ("[OK] 新进程 PID {0}  启动于 {1}" -f $p.ProcessId, $p.CreationDate.ToString("MM-dd HH:mm:ss"))
  }
} else {
  Say "[!] 没看到新进程，去看 logs\img_local_worker.log 或 logs\comfy_video_worker.log"
}

# ---------------- 7. 用心跳复核 ----------------
$hb1 = Read-HB
Say ""
if ($hb1) {
  $age = -1
  try { $age = [int](([DateTimeOffset]::UtcNow.ToUnixTimeSeconds()) - [int64]$hb1.updated_at) } catch { }
  Say ("心跳现在：pid={0}  uptime={1}s  status={2}  最后更新 {3} 秒前" -f $hb1.pid, $hb1.uptime, $hb1.status, $age)
  if ($hbPid -gt 0 -and [int]$hb1.pid -eq $hbPid) {
    Say "[!] 心跳里还是旧 PID，可能刚重启还没写进来；等 20 秒再双击 ② 看看"
  } elseif ([int]$hb1.uptime -lt 300) {
    Say "[OK] 心跳已经被新进程接管（uptime 从 0 开始重新计）"
  }
} else {
  Say "（没读到心跳文件，稍后双击 ② 自检复核）"
}

Say ""
Say "收工。回看板点一下「暂停接单」试试，最多 20 秒生效。"
Save-Log
Read-Host "按回车关闭"
