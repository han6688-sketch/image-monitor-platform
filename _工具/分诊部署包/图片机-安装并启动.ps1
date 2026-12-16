# 图片机：装图片出图程序并启动（不碰视频队列）
$ErrorActionPreference = "Continue"
$Tgt = "D:\comfy-worker"
$Src = Join-Path $PSScriptRoot "files"

function Line($t = "") { Write-Host $t }
function Step($t) { Write-Host ("`n=== " + $t + " ===") -ForegroundColor Cyan }
function Ok($t) { Write-Host ("  [OK]   " + $t) -ForegroundColor Green }
function Warn($t) { Write-Host ("  [注意] " + $t) -ForegroundColor Yellow }
function Err($t) { Write-Host ("  [错]   " + $t) -ForegroundColor Red }

if (-not (Test-Path (Join-Path $Tgt "comfy_video_worker.py"))) {
    Err "找不到 $Tgt\comfy_video_worker.py"
    Line "      请确认这台机器的工作目录是 $Tgt"
    Read-Host "按回车退出" | Out-Null
    exit 1
}

Step "1/5 备份并复制程序"
$bak = Join-Path $Tgt "_备份_分诊前"
New-Item -ItemType Directory -Force -Path $bak | Out-Null
Copy-Item (Join-Path $Tgt "comfy_video_worker.py") $bak -Force
foreach ($f in @("task_router.py", "comfy_video_worker.py", "prompt_source.py",
                 "img_local_worker.py", "image_pipeline.py", "img_config.json",
                 "img_config.local.json")) {
    $s = Join-Path $Src $f
    if (Test-Path $s) { Copy-Item $s $Tgt -Force; Ok $f } else { Warn "缺文件 $f" }
}
$wfd = Join-Path $Tgt "api_workflows"
New-Item -ItemType Directory -Force -Path $wfd | Out-Null
foreach ($f in @("moss_img_v_api.json", "moss_img_h_api.json")) {
    $s = Join-Path $Src "api_workflows\$f"
    if (Test-Path $s) { Copy-Item $s $wfd -Force; Ok "api_workflows\$f" } else { Warn "缺 $f" }
}

Step "2/5 结束旧的接单程序（它会抢视频队列）"
$killed = 0
Get-CimInstance Win32_Process | Where-Object {
    $_.Name -match "^(python|pythonw)\.exe$" -and
    ($_.CommandLine -like "*comfy_video_worker.py*" -or $_.CommandLine -like "*img_local_worker.py*")
} | ForEach-Object {
    $c = $_.CommandLine
    if ($c.Length -gt 80) { $c = $c.Substring(0, 80) }
    Write-Host ("      结束 PID " + $_.ProcessId + "  " + $c)
    Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
    $killed++
}
if ($killed -eq 0) { Warn "没找到常驻进程" }
foreach ($tn in @("ComfyImageWorker", "ComfyVideoWorker", "ComfyWorker")) {
    $t = Get-ScheduledTask -TaskName $tn -ErrorAction SilentlyContinue
    if ($t) {
        Stop-ScheduledTask -TaskName $tn -ErrorAction SilentlyContinue
        Disable-ScheduledTask -TaskName $tn -ErrorAction SilentlyContinue | Out-Null
        Ok "已停止并禁用计划任务 $tn（防止它再抢视频队列）"
    }
}
Start-Sleep -Seconds 2

Step "3/5 找 python 解释器"
$py = ""
$v = Join-Path $Tgt ".venv\Scripts\pythonw.exe"
if (Test-Path $v) { $py = $v }
if (-not $py) {
    $t = Get-ScheduledTask -TaskName "ComfyImageWorker" -ErrorAction SilentlyContinue
    if (-not $t) { $t = Get-ScheduledTask -TaskName "ComfyVideoWorker" -ErrorAction SilentlyContinue }
    if ($t) {
        $exe = $t.Actions[0].Execute
        if ($exe -match "pythonw?\.exe$") { $py = $exe }
    }
}
if (-not $py) {
    foreach ($root in @("E:\", "D:\", "C:\")) {
        $hit = Get-ChildItem $root -Directory -ErrorAction SilentlyContinue |
               Where-Object { $_.Name -like "*ComfyUI*" } | Select-Object -First 1
        if ($hit) {
            $c = Join-Path $hit.FullName "python\pythonw.exe"
            if (Test-Path $c) { $py = $c; break }
        }
    }
}
if (-not $py) { Err "找不到 pythonw.exe，请手动把 pythonw 路径告诉管理员"; Read-Host "回车退出" | Out-Null; exit 2 }
Ok "python: $py"

Step "4/5 体检（连 ComfyUI、看工作流、看队列里有几单）"
Push-Location $Tgt
& $py "img_local_worker.py" --check 2>&1 | ForEach-Object { Write-Host ("      " + $_) }
Pop-Location

Step "5/5 启动图片出图程序"
$argl = "img_local_worker.py --limit 2 --interval 15"
Start-Process -FilePath $py -ArgumentList $argl -WorkingDirectory $Tgt -WindowStyle Hidden
Start-Sleep -Seconds 3
$n = @(Get-CimInstance Win32_Process | Where-Object {
    $_.Name -match "^(python|pythonw)\.exe$" -and $_.CommandLine -like "*img_local_worker.py*"
}).Count
if ($n -gt 0) {
    Ok "已启动($n 个进程)，日志：$Tgt\logs\img_local_worker.log"
} else {
    Err "启动失败，请看日志：$Tgt\logs\img_local_worker.log"
}
Line ""
Line "之后要停：双击「停止图片出图.bat」"
Read-Host "按回车退出" | Out-Null
