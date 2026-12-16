$ErrorActionPreference = "Continue"
$Tgt = "D:\comfy-worker"
foreach ($c in @("D:\comfy-worker", "E:\comfy-worker", "F:\comfy-worker", "C:\comfy-worker")) {
    if (Test-Path (Join-Path $c "comfy_video_worker.py")) { $Tgt = $c; break }
}
$pyw = ""
$cands = @()
$cands += (Join-Path $Tgt ".venv\Scripts\pythonw.exe")
foreach ($root in @("E:\", "D:\", "C:\")) {
    Get-ChildItem $root -Directory -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -like "*ComfyUI*" } |
        ForEach-Object { $cands += (Join-Path $_.FullName "python\pythonw.exe") }
}
foreach ($c in $cands) { if ($c -and (Test-Path $c)) { $pyw = $c; break } }
if (-not $pyw) { Write-Host "  找不到 pythonw.exe" -ForegroundColor Red; Read-Host "回车退出" | Out-Null; exit 2 }
$now = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -and $_.CommandLine -like "*img_local_worker.py*" })
if ($now.Count -gt 0) { Write-Host ("  已经在跑（PID " + $now[0].ProcessId + "），不重复启动") -ForegroundColor Yellow; Read-Host "回车退出" | Out-Null; exit 0 }
Start-Process -FilePath $pyw -ArgumentList "img_local_worker.py --limit 4 --interval 20" -WorkingDirectory $Tgt -WindowStyle Hidden
Start-Sleep -Seconds 4
$n = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -and $_.CommandLine -like "*img_local_worker.py*" })
if ($n.Count -gt 0) { Write-Host ("  已启动（" + $n.Count + " 个进程）") -ForegroundColor Green } else { Write-Host "  启动失败，看 logs\img_local_worker.log" -ForegroundColor Red }
Read-Host "按回车退出" | Out-Null
