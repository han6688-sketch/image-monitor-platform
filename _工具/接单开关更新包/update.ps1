param([string]$Dir = "", [switch]$DryRun)

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$stamp = Get-Date -Format "yyMMdd-HHmmss"
$logPath = Join-Path $here ("update-" + $stamp + ".log")
$script:logOk = $true
$script:utf8 = New-Object System.Text.UTF8Encoding($false)

function Say($m = "") {
  Write-Host $m
  if ($script:logOk) {
    try {
      [System.IO.File]::AppendAllText($logPath, [string]$m + "`r`n", $script:utf8)
    } catch {
      $script:logOk = $false
    }
  }
}

function Save-Log {
  if (-not $script:logOk) { return }
  $base = "\\192.168.202.11\设计素材交付专用\素材Agent\_监控\诊断"
  $done = $false
  try {
    if (Test-Path $base) {
      $dst = Join-Path $base ("更新-" + $env:COMPUTERNAME + "-" + $stamp + ".log")
      Copy-Item -LiteralPath $logPath -Destination $dst -Force -ErrorAction Stop
      Write-Host ""
      Write-Host "（过程日志已存到：$dst）"
      $done = $true
    }
  } catch { }
  if (-not $done) {
    Write-Host ""
    Write-Host "（NAS 这会儿写不进去，日志留在本机：$logPath）"
  }
}

function Fail($code, $msg) {
  Say ""
  Say "[X] $msg"
  Save-Log
  exit $code
}

trap {
  Say ""
  Say ("[X] 脚本异常中止：" + $_.Exception.Message)
  Say ("    位置：" + $_.InvocationInfo.PositionMessage)
  Save-Log
  Read-Host "按回车关闭"
  exit 9
}

Say "=============================================="
Say " 接单开关更新（这台机器：$env:COMPUTERNAME）"
Say " 时间：$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')"
Say "=============================================="
$isAdmin = "?"
try {
  $id = [Security.Principal.WindowsIdentity]::GetCurrent()
  $isAdmin = [Security.Principal.WindowsPrincipal]::new($id).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
} catch { }
Say "运行身份：$env:USERNAME   是否管理员：$isAdmin"
Say ""

# ---------------- 1. 找工作目录 ----------------
function Test-WorkDir($p) {
  if (-not $p) { return $false }
  try { return (Test-Path (Join-Path $p "comfy_video_worker.py")) } catch { return $false }
}

$cands = @()
$tf = Join-Path $here "target.txt"
if (Test-Path $tf) {
  $tv = (Get-Content $tf -Raw -ErrorAction SilentlyContinue)
  if ($tv) { $cands += $tv.Trim(); Say "包上级目录（target.txt）：$($tv.Trim())" }
}
if ($Dir) { $cands += $Dir }
if ($here -notlike "\\*") { $cands += (Split-Path -Parent $here) }
foreach ($d in (Get-PSDrive -PSProvider FileSystem -ErrorAction SilentlyContinue)) {
  if ($d.Root -match '^[A-Za-z]:\\$') { $cands += (Join-Path $d.Root "comfy-worker") }
}
$cands += (Join-Path $env:USERPROFILE "comfy-worker")

$hits = @()
foreach ($c in $cands) { if (Test-WorkDir $c) { $r = (Resolve-Path $c).Path; if ($hits -notcontains $r) { $hits += $r } } }
if ($hits.Count -gt 0) { Say ("命中的 comfy-worker 目录：" + ($hits -join " ; ")) }

$work = $null
if ($hits.Count -gt 0) { $work = $hits[0] }
if (-not $work) {
  Say "[X] 没自动找到 comfy-worker 目录（要找的是 comfy_video_worker.py）"
  Say "    扫过的候选："
  foreach ($c in $cands) { Say ("      " + $c) }
  Say "    如果接单程序不在这些位置，请把本包复制到 comfy-worker 目录里再运行，"
  Say "    或右键用 PowerShell 运行：update.ps1 -Dir D:\comfy-worker"
  Fail 2 "没找到接单程序目录，什么都没改"
}
Say "工作目录：$work"
Say ""

# ---------------- 2. 备份 ----------------
$files = @()
foreach ($n in @("comfy_video_worker.py", "img_local_worker.py")) {
  $src = Join-Path $here ("files\" + $n)
  if (-not (Test-Path $src)) { Say "包里没有 $n（跳过）"; continue }
  $dst = Join-Path $work $n
  if (-not (Test-Path $dst)) { Say "本机没有 $n（跳过）"; continue }
  $files += $n
}
if ($files.Count -eq 0) { Fail 2 "没找到可更新的文件（包里 files 缺文件，或目录不对）" }
Say ("要更新的文件：" + ($files -join ", "))

if ($DryRun) {
  Say ""
  Say "[演练] 到此为止，什么都没改"
  Save-Log
  exit 0
}

$bakDir = Join-Path $work ("state\worker-bak-" + $stamp)
try {
  New-Item -ItemType Directory -Path $bakDir -Force -ErrorAction Stop | Out-Null
  foreach ($n in $files) { Copy-Item (Join-Path $work $n) (Join-Path $bakDir $n) -Force -ErrorAction Stop }
} catch {
  Fail 6 ("备份失败（多半是没管理员权限写 $work）：" + $_.Exception.Message)
}
Say "已备份到：$bakDir"

# ---------------- 3. 替换 ----------------
try {
  foreach ($n in $files) {
    Copy-Item (Join-Path $here ("files\" + $n)) (Join-Path $work $n) -Force -ErrorAction Stop
    $dstFile = Join-Path $work $n
    try { (Get-Item $dstFile).LastWriteTime = Get-Date } catch { }
    $it = Get-Item $dstFile
    Say ("已替换 {0}  ({1} KB, 改于 {2})" -f $n, [int]($it.Length / 1KB), $it.LastWriteTime.ToString("MM-dd HH:mm:ss"))
  }
} catch {
  Say "替换失败，尝试回滚…"
  foreach ($n in $files) {
    try { Copy-Item (Join-Path $bakDir $n) (Join-Path $work $n) -Force -ErrorAction Stop } catch { }
  }
  Fail 6 ("替换失败（多半是权限）：" + $_.Exception.Message)
}

# ---------------- 4. 校验 ----------------
# 注意：校验工具找不到，不等于新代码有问题。绝不能因为「本机没 python」就回滚。
function Find-PythonExe($w) {
  # 1) 正在跑的接单程序用的那个解释器（最准，还带它自己的依赖环境）
  try {
    $procs = Get-CimInstance Win32_Process -Filter "Name LIKE 'python%'" -ErrorAction SilentlyContinue |
             Where-Object { $_.CommandLine -like "*comfy_video_worker.py*" -or $_.CommandLine -like "*img_local_worker.py*" }
    foreach ($pr in $procs) {
      $cmd = $pr.CommandLine
      if (-not $cmd) { continue }
      if ($cmd -match '^"([^"]+\.exe)"') { if (Test-Path $matches[1]) { return $matches[1] } }
      if ($cmd -match '^(\S+\.exe)') { if (Test-Path $matches[1]) { return $matches[1] } }
    }
  } catch { }
  # 2) 常见虚拟环境目录
  foreach ($v in @(".venv", "venv", "env", "python-embed", "python")) {
    foreach ($sub in @("Scripts\python.exe", "python.exe")) {
      $p = Join-Path $w (Join-Path $v $sub)
      if (Test-Path $p) { return $p }
    }
  }
  # 3) py 启动器 / 系统 python（排除应用商店的假 python）
  foreach ($cand in @("py.exe", "python.exe")) {
    $c = Get-Command $cand -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($c -and $c.Source -and $c.Source -notlike "*WindowsApps*") { return $c.Source }
  }
  return $null
}

$py = Find-PythonExe $work
# 拿到 pythonw.exe 是不行的（它没有控制台，跑了也不出结果），换成同目录的 python.exe
if ($py -and ((Split-Path -Leaf $py) -ieq "pythonw.exe")) {
  $alt = Join-Path (Split-Path -Parent $py) "python.exe"
  if (Test-Path $alt) { $py = $alt }
}
$pyOk = $false
if ($py) {
  $ver = & $py -c "import sys;print(sys.version.split()[0])" 2>&1
  if ($LASTEXITCODE -eq 0) {
    $pyOk = $true
    Say ("校验用解释器：{0}（Python {1}）" -f $py, (($ver | Out-String).Trim()))
  } else {
    Say ("[注意] 这个解释器跑不起来，跳过语法校验：{0}" -f $py)
  }
}
if (-not $pyOk) { Say "[注意] 本机找不到可用的 Python，改为静态检查（不阻止替换）" }

$bad = $false
foreach ($n in $files) {
  $fp = Join-Path $work $n
  if ($pyOk) {
    $out = & $py -m py_compile $fp 2>&1
    if ($LASTEXITCODE -ne 0) {
      Say "[X] $n 语法检查没过："
      Say ($out | Out-String)
      $bad = $true
    }
  } else {
    $it = Get-Item $fp
    $txt = ""
    try { $txt = Get-Content -LiteralPath $fp -Raw -Encoding UTF8 } catch { }
    if ($it.Length -lt 5000 -or $txt -notmatch "PAUSE_FILE" -or $txt -notmatch "is_paused") {
      Say ("[X] {0} 内容不完整（{1} 字节，或缺关键函数）" -f $n, $it.Length)
      $bad = $true
    } else {
      Say ("[OK] {0} 静态检查通过（{1} KB，含开关逻辑）" -f $n, [int]($it.Length / 1KB))
    }
  }
}
if ($bad) {
  Say "回滚到备份…"
  foreach ($n in $files) { Copy-Item (Join-Path $bakDir $n) (Join-Path $work $n) -Force -ErrorAction SilentlyContinue }
  Fail 3 "语法检查没过，已回滚（这台机器还是旧版，不影响出片）"
}
Say "校验通过"
Say ""

# ---------------- 5. 找计划任务 ----------------
$tasks = @()
try {
  $allTasks = @(Get-ScheduledTask -ErrorAction SilentlyContinue)
} catch { $allTasks = @() }
if ($allTasks.Count -eq 0) { Say "[注意] 读不到计划任务列表（权限或服务异常），稍后会尝试直接启动进程" }
foreach ($t in $allTasks) {
  foreach ($a in @($t.Actions)) {
    if ($a.Arguments -like "*comfy_video_worker.py*" -or $a.Arguments -like "*img_local_worker.py*") {
      $tasks += $t.TaskName
      break
    }
  }
}
Say ("相关计划任务：" + $(if ($tasks.Count) { $tasks -join ", " } else { "（没找到）" }))

$needRestart = @()
foreach ($n in $files) {
  $proc = Get-CimInstance Win32_Process -Filter "Name LIKE 'python%'" -ErrorAction SilentlyContinue |
          Where-Object { $_.CommandLine -like ("*" + $n + "*") }
  if ($proc) { $needRestart += $n }
}
if ($needRestart.Count -eq 0) {
  Say ""
  Say "[OK] 接单程序现在没在跑，下次启动就是新版，收工。"
  Save-Log
  exit 0
}
Say ("正在运行的旧进程：" + ($needRestart -join ", "))

# ---------------- 6. 优雅重启 ----------------
$stateDir = Join-Path $work "state"
if (-not (Test-Path $stateDir)) { New-Item -ItemType Directory -Path $stateDir -Force -ErrorAction SilentlyContinue | Out-Null }
$drain = Join-Path $stateDir "STOP_AFTER_TASK"
try { Set-Content -Path $drain -Value ("update " + (Get-Date -Format "yyyy-MM-dd HH:mm:ss")) -Encoding UTF8 -ErrorAction Stop }
catch { Fail 6 ("写下班标记失败：" + $_.Exception.Message) }

Say "已下「干完这单就下班」标记，等接单程序收尾…（最多 20 分钟，别关这个窗口）"
$deadline = (Get-Date).AddMinutes(20)
$waited = 0
while ((Get-Date) -lt $deadline) {
  $still = @()
  foreach ($n in $needRestart) {
    $p = Get-CimInstance Win32_Process -Filter "Name LIKE 'python%'" -ErrorAction SilentlyContinue |
         Where-Object { $_.CommandLine -like ("*" + $n + "*") }
    if ($p) { $still += $n }
  }
  if ($still.Count -eq 0) { break }
  Start-Sleep -Seconds 10
  $waited += 10
  if ($waited % 60 -eq 0) { Say ("  还在等（已 " + [int]($waited / 60) + " 分钟）…") }
}

$left = @()
foreach ($n in $needRestart) {
  $p = Get-CimInstance Win32_Process -Filter "Name LIKE 'python%'" -ErrorAction SilentlyContinue |
       Where-Object { $_.CommandLine -like ("*" + $n + "*") }
  if ($p) { $left += $n }
}
if ($left.Count -gt 0) {
  Remove-Item $drain -Force -ErrorAction SilentlyContinue
  Say ""
  Say "[注意] 20 分钟还没退出（可能一直在接单）。文件已经换好了，"
  Say "    下次重启接单程序就是新版；也可以等它空闲时手动重启。"
  Save-Log
  exit 4
}
Say "旧进程已退出"
Say ""

# ---------------- 7. 起新进程 ----------------
Remove-Item $drain -Force -ErrorAction SilentlyContinue
$started = @()
foreach ($tn in $tasks) {
  try {
    Start-ScheduledTask -TaskName $tn -ErrorAction Stop
    $started += $tn
    Say "已启动计划任务：$tn"
  } catch {
    Say ("[注意] 启动任务 {0} 失败：{1}" -f $tn, $_.Exception.Message)
  }
}
if ($started.Count -eq 0) {
  Say ""
  Say "[注意] 没找到/没能启动计划任务，需要手动启动接单程序："
  Say "    双击原来的启动脚本（例如「启动接单.bat」）即可"
  Save-Log
  exit 5
}

Start-Sleep -Seconds 8
$back = @()
foreach ($n in $needRestart) {
  $p = Get-CimInstance Win32_Process -Filter "Name LIKE 'python%'" -ErrorAction SilentlyContinue |
       Where-Object { $_.CommandLine -like ("*" + $n + "*") }
  if ($p) { $back += $n }
}
Say ""
if ($back.Count -gt 0) {
  Say "[OK] 新版已跑起来：$($back -join ', ')"
} else {
  Say "[注意] 任务启动了但没看到进程，请打开任务的「上次运行结果」看一下"
}
Say "收工。回看板点一下开关试试（最多 20 秒生效）"
Save-Log
exit 0
