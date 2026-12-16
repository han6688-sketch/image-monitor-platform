# 图片机：从「抢中台单」切到「只做图片队列」
# 编码：UTF-8 with BOM，换行 CRLF。不要用记事本另存为 ANSI。
$ErrorActionPreference = "Continue"

# ---------- 0. 管理员权限（不然杀不掉旧进程） ----------
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    Write-Host "需要管理员权限（否则结束不掉旧进程），正在申请..." -ForegroundColor Yellow
    Start-Process -FilePath "powershell.exe" -Verb RunAs -ArgumentList @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`"")
    exit
}

function Step($t) { Write-Host ("`n=== " + $t + " ===") -ForegroundColor Cyan }
function Ok($t)   { Write-Host ("  [OK]   " + $t) -ForegroundColor Green }
function Warn($t) { Write-Host ("  [注意] " + $t) -ForegroundColor Yellow }
function Err($t)  { Write-Host ("  [错]   " + $t) -ForegroundColor Red }
function Line($t = "") { Write-Host $t }

Write-Host ""
Write-Host "  图片机切换：把「抢中台单」换成「只画图片队列里的单」" -ForegroundColor White
Write-Host "  视频机一行都不改；这里只动这一台。" -ForegroundColor DarkGray

# ---------- 1. 定位工作目录 ----------
Step "1/8 定位工作目录"
$Src = Join-Path $PSScriptRoot "files"
if (-not (Test-Path $Src)) { Err "找不到 files 文件夹，请把整个压缩包解压后再运行"; Read-Host "回车退出" | Out-Null; exit 1 }

$Tgt = ""
foreach ($c in @("D:\comfy-worker", "E:\comfy-worker", "F:\comfy-worker", "C:\comfy-worker")) {
    if (Test-Path (Join-Path $c "comfy_video_worker.py")) { $Tgt = $c; break }
}
if (-not $Tgt) {
    Warn "常见位置没找到 comfy-worker 工作目录"
    $in = Read-Host "  请直接输入工作目录（例如 D:\comfy-worker，回车退出）"
    if (-not $in) { exit 1 }
    $Tgt = $in.Trim('"').TrimEnd('\')
}
if (-not (Test-Path $Tgt)) { Err "目录不存在：$Tgt"; Read-Host "回车退出" | Out-Null; exit 1 }
Ok "工作目录：$Tgt"

# ---------- 2. 先拍照：现在有哪些进程在跑 ----------
Step "2/8 看看现在谁在跑"
$all = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue)
$procs = @($all | Where-Object {
    $_.CommandLine -and (
        $_.CommandLine -like "*comfy_video_worker.py*" -or
        $_.CommandLine -like "*img_local_worker.py*" -or
        $_.CommandLine -like "*image_worker.py*" -or
        $_.CommandLine -like "*img_worker.py*" -or
        $_.CommandLine -like "*comfy-worker*"
    )
})
if ($procs.Count -eq 0) {
    Ok "没有残留的接单进程"
} else {
    foreach ($p in $procs) {
        $c = [string]$p.CommandLine
        if ($c.Length -gt 100) { $c = $c.Substring(0, 100) + "..." }
        $own = ""
        try { $own = (Invoke-CimMethod -InputObject $p -MethodName GetOwner -ErrorAction SilentlyContinue).User } catch {}
        Write-Host ("      PID " + $p.ProcessId + "  " + $p.Name + "  属主=" + $own)
        Write-Host ("         " + $c)
    }
}

# ---------- 3. 备份 ----------
Step "3/8 备份现有程序"
$stamp = Get-Date -Format "yyMMdd_HHmm"
$bak = Join-Path $Tgt ("_备份_切换前_" + $stamp)
New-Item -ItemType Directory -Force -Path $bak | Out-Null
$n = 0
foreach ($f in @("comfy_video_worker.py", "img_local_worker.py", "prompt_source.py",
                 "task_router.py", "image_pipeline.py", "img_config.json",
                 "img_config.local.json", "config.json")) {
    $s = Join-Path $Tgt $f
    if (Test-Path $s) { Copy-Item $s $bak -Force; $n++ }
}
Ok "已备份 $n 个文件 -> $bak"

# ---------- 4. 记住旧 python 路径（下面要禁用计划任务了） ----------
$oldPy = ""
foreach ($t in @(Get-ScheduledTask -ErrorAction SilentlyContinue)) {
    $hit = $false
    foreach ($a in @($t.Actions)) {
        $s = ([string]$a.Execute) + " " + ([string]$a.Arguments)
        if ($s -match "comfy_video_worker|img_local_worker|image_worker") { $hit = $true }
    }
    if ($hit) {
        foreach ($a in @($t.Actions)) {
            if ($a.Execute -match "pythonw?\.exe$" -and -not $oldPy) { $oldPy = [string]$a.Execute }
        }
    }
}

# ---------- 5. 结束旧进程 ----------
Step "5/8 结束旧的接单程序"
$fail = @()
foreach ($p in $procs) {
    try {
        Stop-Process -Id $p.ProcessId -Force -ErrorAction Stop
        Start-Sleep -Milliseconds 300
        if (Get-Process -Id $p.ProcessId -ErrorAction SilentlyContinue) {
            throw "进程还在"
        }
        Ok ("已结束 PID " + $p.ProcessId)
    } catch {
        Err ("结束 PID " + $p.ProcessId + " 失败：" + $_.Exception.Message)
        $fail += $p.ProcessId
    }
}
if ($fail.Count -gt 0) {
    Line ""
    Err "有 $($fail.Count) 个进程结束不掉：$($fail -join ', ')"
    Line "      多半是它以「管理员/系统」身份启动，或者被服务托管。"
    Line "      最省事的办法：把这台电脑重启一次，开机后直接双击本包，不要先打开别的。"
    Line ""
    $c = Read-Host "  仍然继续安装吗？(y=继续 / 回车退出)"
    if ($c -ne "y") { exit 1 }
}

# ---------- 6. 禁用会自动拉起旧程序的计划任务 ----------
Step "6/8 禁用自动拉起旧程序的计划任务"
$tk = 0
foreach ($t in @(Get-ScheduledTask -ErrorAction SilentlyContinue)) {
    $hit = $false
    foreach ($a in @($t.Actions)) {
        $s = ([string]$a.Execute) + " " + ([string]$a.Arguments)
        if ($s -match "comfy_video_worker|img_local_worker|image_worker") { $hit = $true }
    }
    if ($hit) {
        Stop-ScheduledTask -TaskName $t.TaskName -ErrorAction SilentlyContinue
        Disable-ScheduledTask -TaskName $t.TaskName -ErrorAction SilentlyContinue | Out-Null
        Ok ("已停止并禁用：" + $t.TaskName)
        $tk++
    }
}
if ($tk -eq 0) { Warn "没有找到相关计划任务（可能旧程序是手动/开机启动项拉起来的）" }

# ---------- 7. 复制新程序 ----------
Step "7/8 安装新程序"
$copied = 0
foreach ($f in @("task_router.py", "comfy_video_worker.py", "prompt_source.py",
                 "img_local_worker.py", "image_pipeline.py", "img_config.json",
                 "img_config.local.json")) {
    $s = Join-Path $Src $f
    if (Test-Path $s) { Copy-Item $s $Tgt -Force; Ok $f; $copied++ } else { Warn ("缺文件 " + $f) }
}
$wfd = Join-Path $Tgt "api_workflows"
New-Item -ItemType Directory -Force -Path $wfd | Out-Null
foreach ($f in @("moss_img_v_api.json", "moss_img_h_api.json")) {
    $s = Join-Path $Src ("api_workflows\" + $f)
    if (Test-Path $s) { Copy-Item $s $wfd -Force; Ok ("api_workflows\" + $f) } else { Warn ("缺 " + $f) }
}
if ($copied -lt 6) { Err "复制不完整，请检查 files 文件夹是否被杀毒软件删了"; Read-Host "回车退出" | Out-Null; exit 1 }

# ---------- 8. 找 python ----------
Step "8/8 找 python 并启动"
$pyw = ""
$cands = @()
if ($oldPy) { $cands += $oldPy }
$cands += (Join-Path $Tgt ".venv\Scripts\pythonw.exe")
foreach ($root in @("E:\", "D:\", "C:\")) {
    Get-ChildItem $root -Directory -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -like "*ComfyUI*" } |
        ForEach-Object { $cands += (Join-Path $_.FullName "python\pythonw.exe") }
}
foreach ($c in $cands) { if ($c -and (Test-Path $c)) { $pyw = $c; break } }
if (-not $pyw) {
    Err "找不到 pythonw.exe"
    Line "      请把 python 路径告诉管理员；或先在这台机器上把旧的 ComfyUI 环境跑起来。"
    Read-Host "回车退出" | Out-Null
    exit 2
}
$py = $pyw -replace "pythonw\.exe$", "python.exe"
if (-not (Test-Path $py)) { $py = $pyw }
Ok ("python: " + $pyw)

Line ""
Line "  ---- 体检（连 ComfyUI / 看队列里有几单）----"
Push-Location $Tgt
& $py "img_local_worker.py" --check 2>&1 | ForEach-Object { Write-Host ("      " + $_) }
Pop-Location

Line ""
$go = Read-Host "  体检完，现在启动吗？(y=启动 / 回车不启动)"
if ($go -ne "y") { Line "  已安装，未启动。以后双击「3-启动.bat」即可。"; Read-Host "回车退出" | Out-Null; exit 0 }

Start-Process -FilePath $pyw -ArgumentList "img_local_worker.py --limit 4 --interval 20" -WorkingDirectory $Tgt -WindowStyle Hidden
Start-Sleep -Seconds 4
$now = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
    $_.CommandLine -and $_.CommandLine -like "*img_local_worker.py*"
})
if ($now.Count -gt 0) {
    Ok ("已启动（" + $now.Count + " 个进程）")
    Line "      日志：" + (Join-Path $Tgt "logs\img_local_worker.log")
} else {
    Err "启动失败，请看日志：" + (Join-Path $Tgt "logs\img_local_worker.log")
}

Line ""
Line "  完成。接下来："
Line "   1) 打开图片看板，看这台机器状态变成「运行中」"
Line "   2) 视频机照常跑，不会再有图片单被做成视频"
Line "   3) 要停：双击「2-停止.bat」"
Read-Host "按回车退出" | Out-Null
