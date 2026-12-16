param([string]$Dir = "")
$ErrorActionPreference = 'Continue'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$stamp = Get-Date -Format "yyMMdd-HHmmss"
$logPath = Join-Path $env:TEMP ("comfy-check-" + $stamp + ".log")
$script:utf8 = New-Object System.Text.UTF8Encoding($false)

function Say($m = "") {
  Write-Host $m
  try { [System.IO.File]::AppendAllText($logPath, [string]$m + "`r`n", $script:utf8) } catch { }
}

function Save-Log {
  $base = "\\192.168.202.11\设计素材交付专用\素材Agent\_监控\诊断"
  try {
    if (Test-Path $base) {
      $dst = Join-Path $base ("自检-" + $env:COMPUTERNAME + "-" + $stamp + ".log")
      Copy-Item -LiteralPath $logPath -Destination $dst -Force -ErrorAction Stop
      Write-Host ""
      Write-Host "（结果已存到：$dst）"
      return
    }
  } catch { }
  Write-Host ""
  Write-Host "（NAS 写不进去，结果留在本机：$logPath）"
}

Say "=============================================="
Say " 自检：这台机器的接单程序有没有更新到「带开关」版本"
Say " 只读检查，不改任何文件"
Say "=============================================="
$isAdmin = "?"
try {
  $id = [Security.Principal.WindowsIdentity]::GetCurrent()
  $isAdmin = [Security.Principal.WindowsPrincipal]::new($id).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
} catch { }
Say (" 机器：{0}   当前用户：{1}   管理员：{2}" -f $env:COMPUTERNAME, $env:USERNAME, $isAdmin)
Say (" 时间：" + (Get-Date -Format "yyyy-MM-dd HH:mm:ss"))
Say ""

# ---------------- 1. 找工作目录 ----------------
function Test-WorkDir($p) {
  if (-not $p) { return $false }
  try { return (Test-Path (Join-Path $p "comfy_video_worker.py")) } catch { return $false }
}

$cands = @()
if ($Dir) { $cands += $Dir }
if ($here -notlike "\\*") { $cands += (Split-Path -Parent $here) }
foreach ($d in (Get-PSDrive -PSProvider FileSystem -ErrorAction SilentlyContinue)) {
  if ($d.Root -match '^[A-Za-z]:\\$') { $cands += (Join-Path $d.Root "comfy-worker") }
}
$cands += (Join-Path $env:USERPROFILE "comfy-worker")

$work = $null
foreach ($c in $cands) {
  if (Test-WorkDir $c) { $work = (Resolve-Path $c).Path; break }
}
if (-not $work) {
  Say "[?] 没自动找到 comfy-worker 目录（找不到 comfy_video_worker.py）"
  Say "    它一般长这样：D:\comfy-worker  或  C:\comfy-worker"
  Say "    扫过的候选："
  foreach ($c in $cands) { Say ("      " + $c) }
}
if (-not $work) {
  Say "[X] 放弃检查，什么都没改"
  Save-Log
  exit 2
}
Say "工作目录：$work"
Say ""

# ---------------- 2. 文件版本 ----------------
$want = @()
foreach ($n in @("comfy_video_worker.py", "img_local_worker.py")) {
  $p = Join-Path $work $n
  if (Test-Path $p) { $want += $p }
}
if ($want.Count -eq 0) {
  Say "[X] 目录里既没有 comfy_video_worker.py 也没有 img_local_worker.py，目录选错了"
  Save-Log
  exit 2
}

$allNew = $true
$files = @()
foreach ($p in $want) {
  $raw = ""
  try { $raw = Get-Content -LiteralPath $p -Raw -Encoding UTF8 } catch { }
  $isNew = ($raw -match 'PAUSE_FILE') -and ($raw -match 'is_paused')
  if (-not $isNew) { $allNew = $false }
  $it = Get-Item $p
  $files += [pscustomobject]@{ Name = $it.Name; Path = $it.FullName; New = $isNew; MT = $it.LastWriteTime }
  $flag = if ($isNew) { "[OK] 新版（带开关）" } else { "[X] 旧版（不认开关）" }
  Say ("  {0,-24} {1}   改于 {2}" -f $it.Name, $flag, $it.LastWriteTime.ToString("MM-dd HH:mm:ss"))
}
Say ""

# ---------------- 3. 备份痕迹（脚本跑过就会留） ----------------
$stateDir = Join-Path $work "state"
$baks = @()
if (Test-Path $stateDir) {
  $baks = @(Get-ChildItem -LiteralPath $stateDir -Directory -Filter "worker-bak-*" -ErrorAction SilentlyContinue |
            Sort-Object LastWriteTime -Descending | Select-Object -First 3)
}
if ($baks.Count -gt 0) {
  Say "找到更新包的备份记录："
  foreach ($b in $baks) { Say ("  " + $b.Name + "   " + $b.LastWriteTime.ToString("MM-dd HH:mm:ss")) }
} else {
  Say "没有任何 worker-bak-* 备份 → 这个更新包还没在这台机器上跑过"
}
Say ""

# ---------------- 4. 进程：跑的是不是新版 ----------------
$script:staleProcess = $false
$script:unknownProc = $false
$allPy = @()
try {
  $allPy = @(Get-CimInstance Win32_Process -Filter "Name LIKE 'python%'" -ErrorAction SilentlyContinue)
} catch {
  Say "[!] 查不到进程信息（权限不够）"
}
$procs = @($allPy | Where-Object {
  $_.CommandLine -and ($_.CommandLine -like "*comfy_video_worker.py*" -or $_.CommandLine -like "*img_local_worker.py*")
})

if ($procs.Count -gt 0) {
  Say "正在运行的接单程序："
  foreach ($pr in $procs) {
    $mt = $null
    foreach ($f in $files) { if ($pr.CommandLine -like ("*" + $f.Name + "*")) { $mt = $f.MT } }
    $ct = $pr.CreationDate
    Say ("  PID {0}  {1}  启动于 {2}" -f $pr.ProcessId, $pr.Name, $ct.ToString("MM-dd HH:mm:ss"))
    if (-not $mt) {
      Say "     [?] 命令行里没匹配到这两个文件，判断不了新旧"
    } elseif ($ct -lt $mt) {
      Say "     [!] 进程比文件旧：文件换了但还在跑旧代码，重启后才生效"
      $script:staleProcess = $true
    } else {
      Say "     [OK] 进程不早于文件，跑的就是当前文件"
    }
  }
} elseif ($allPy.Count -gt 0) {
  Say ("[?] 有 {0} 个 pythonw 进程，但当前权限看不到它们的命令行（普通账户下正常）" -f $allPy.Count)
  Say "    没法确认跑的是哪份代码；更新完保险起见重启一次接单程序"
  foreach ($pr in $allPy) { Say ("    PID {0}  启动于 {1}" -f $pr.ProcessId, $pr.CreationDate.ToString("MM-dd HH:mm:ss")) }
  $script:unknownProc = $true
} else {
  Say "接单程序当前没在运行（下次启动就是文件里的版本）"
}
Say ""

# ---------------- 5. 结论 ----------------
Say "=============================================="
if ($allNew) {
  if ($script:staleProcess) {
    Say "结论：文件已经是新版，但进程还在跑旧代码 —— 重启接单程序后开关才生效"
    Say "      （再跑一次「① 更新这台机器.bat」会自动优雅重启）"
  } elseif ($script:unknownProc) {
    Say "结论：文件已是新版；进程信息看不到，保险起见重启一次接单程序"
  } elseif ($procs.Count -gt 0) {
    Say "结论：已更新，开关可用。回看板点「暂停接单」试试，最多 20 秒生效"
  } else {
    Say "结论：文件是新版，接单程序没在跑；启动后开关就可用"
  }
} else {
  Say "结论：还没更新（文件仍是旧版）"
  Say "      如果 ① 报过「语法检查没过」但没给出具体行号，那是本机没装 Python"
  Say "      导致的误判（旧版脚本的 bug），换新版 ① 再跑一次即可"
}
Say "=============================================="
Save-Log
exit 0
