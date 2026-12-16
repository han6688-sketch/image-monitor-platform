$Tgt = "D:\comfy-worker"
foreach ($c in @("D:\comfy-worker", "E:\comfy-worker", "F:\comfy-worker", "C:\comfy-worker")) {
    if (Test-Path (Join-Path $c "comfy_video_worker.py")) { $Tgt = $c; break }
}
Write-Host "`n=== 当前状态 ===" -ForegroundColor Cyan
Write-Host ("  工作目录：" + $Tgt)
$ps = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
    $_.CommandLine -and ($_.CommandLine -like "*img_local_worker.py*" -or $_.CommandLine -like "*comfy_video_worker.py*")
})
if ($ps.Count -eq 0) {
    Write-Host "  接单进程：没有在跑" -ForegroundColor Yellow
} else {
    foreach ($p in $ps) { Write-Host ("  进程 PID " + $p.ProcessId + "  " + [string]$p.CommandLine) -ForegroundColor Green }
}
$log = Join-Path $Tgt "logs\img_local_worker.log"
if (Test-Path $log) {
    Write-Host "`n  最近 15 行日志：" -ForegroundColor DarkGray
    Get-Content $log -Tail 15 -Encoding UTF8 | ForEach-Object { Write-Host ("    " + $_) }
} else {
    Write-Host "  还没有日志文件" -ForegroundColor Yellow
}
Write-Host ""
Read-Host "按回车退出" | Out-Null
