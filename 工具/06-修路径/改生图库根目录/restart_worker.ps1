$ErrorActionPreference = "Continue"
Write-Host "=== Restart image worker ===" -ForegroundColor Cyan

$task = "ComfyImageWorker"
$t = Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue
if (-not $t) { Write-Host "  Task $task not found, skip restart" -ForegroundColor Yellow; Start-Sleep 3; exit 0 }

Write-Host "  Stopping scheduled task..."
Stop-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue

$ps = @(Get-CimInstance Win32_Process | Where-Object { $_.Name -match "^pythonw?\.exe$" -and $_.CommandLine -like "*img_local_worker.py*" })
foreach ($x in $ps) { Stop-Process -Id $x.ProcessId -Force -ErrorAction SilentlyContinue; Write-Host ("  Killed PID " + $x.ProcessId) }
Start-Sleep -Seconds 2

Write-Host "  Starting scheduled task..."
Start-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue
Start-Sleep -Seconds 3

$t2 = Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue
Write-Host ("  Task state: " + $t2.State) -ForegroundColor Green
Write-Host "  Done. Please check heartbeat in ~30s." -ForegroundColor Green
Start-Sleep -Seconds 5
