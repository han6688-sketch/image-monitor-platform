$Tgt = ""
foreach ($c in @("D:\comfy-worker", "E:\comfy-worker", "F:\comfy-worker", "C:\comfy-worker")) {
    if (Test-Path (Join-Path $c "comfy_video_worker.py")) { $Tgt = $c; break }
}
if (-not $Tgt) { Write-Host "找不到工作目录" -ForegroundColor Red; Read-Host "回车退出" | Out-Null; exit 1 }
$flag = Join-Path $Tgt "state\STOP_AFTER_TASK"
if (Test-Path $flag) { Remove-Item $flag -Force; Write-Host "  已清掉残留的下班标记" -ForegroundColor Yellow }
$t = Get-ScheduledTask -TaskName "ComfyVideoWorker" -ErrorAction SilentlyContinue
if ($t) { Start-ScheduledTask -TaskName "ComfyVideoWorker"; Write-Host "  已启动计划任务 ComfyVideoWorker" -ForegroundColor Green }
else {
    $pyw = Join-Path $Tgt ".venv\Scripts\pythonw.exe"
    Start-Process -FilePath $pyw -ArgumentList "comfy_video_worker.py" -WorkingDirectory $Tgt -WindowStyle Hidden
    Write-Host "  已直接启动" -ForegroundColor Green
}
Start-Sleep -Seconds 6
$n = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -like "*comfy_video_worker.py*" }).Count
Write-Host ("  当前 worker 进程数：" + $n)
Read-Host "回车退出" | Out-Null
