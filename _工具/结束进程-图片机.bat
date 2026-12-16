@echo off
chcp 936 >nul
title 结束图片机接单进程（强制）
echo ==================================================
echo    强制结束图片机的接单进程
echo ==================================================
echo.

echo [1/3] 按 PID 204488 结束...
taskkill /F /PID 204488 >nul 2>&1
if errorlevel 1 (
    echo       该 PID 已不存在（可能已经停了）
) else (
    echo       已结束 PID 204488
)
echo.

echo [2/3] 按命令行兜底清理所有 runner...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$hit=0; Get-CimInstance Win32_Process | Where-Object { $_.Name -match '^(python|pythonw)\.exe$' -and $_.CommandLine -match 'image_pipeline|comfy_video_worker|comfy_watchdog|img_local_worker' } | ForEach-Object { $hit=1; Write-Host ('      结束 PID ' + $_.ProcessId); Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }; if($hit -eq 0){ Write-Host '      没有匹配的进程' }"
echo.

echo [3/3] 复查...
powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Sleep -Seconds 2; $l=@(Get-CimInstance Win32_Process | Where-Object { $_.Name -match '^(python|pythonw)\.exe$' -and $_.CommandLine -match 'image_pipeline|comfy_video_worker|comfy_watchdog' }); if($l.Count -gt 0){ Write-Host ('      还有 ' + $l.Count + ' 个，请用任务管理器结束') } else { Write-Host '      干净了' }"
echo.

echo [附] 关闭 ComfyUI...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$c = Get-NetTCPConnection -LocalPort 8188 -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1; if ($c) { Stop-Process -Id $c.OwningProcess -Force -ErrorAction SilentlyContinue; Write-Host ('      已关闭 ComfyUI PID ' + $c.OwningProcess) } else { Write-Host '      8188 上没进程' }"

echo.
echo ==================================================
echo   完成。请把上面几行结果截图或告诉我
echo ==================================================
echo.
pause
exit /b 0
