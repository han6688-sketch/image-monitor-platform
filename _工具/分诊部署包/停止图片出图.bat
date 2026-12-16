@echo off
chcp 936 >nul
title 停止图片出图
powershell -NoProfile -ExecutionPolicy Bypass -Command "$n=0; Get-CimInstance Win32_Process | Where-Object { $_.Name -match '^(python|pythonw)\.exe$' -and $_.CommandLine -like '*img_local_worker.py*' } | ForEach-Object { Write-Host ('结束 PID ' + $_.ProcessId); Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue; $n++ }; if($n -eq 0){ Write-Host '没有在跑的图片出图进程' }"
timeout /t 4 >nul
exit /b 0
