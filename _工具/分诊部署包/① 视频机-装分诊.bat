@echo off
chcp 936 >nul
title 更新视频机 - 任务分诊
setlocal
set TGT=D:\comfy-worker

echo ==================================================
echo    给这台视频机装「任务分诊」
echo    （图片单会被转给图片机，本机不再跑成视频/jpg）
echo ==================================================
echo.

if not exist "%TGT%\comfy_video_worker.py" (
  echo [错] 找不到 %TGT%\comfy_video_worker.py
  echo      如果这台机器的程序不在 D 盘，请把下面两行改成实际路径后重跑：
  echo      set TGT=实际目录
  pause
  exit /b 1
)

echo [1/4] 备份原文件...
if not exist "%TGT%\_备份_分诊前" mkdir "%TGT%\_备份_分诊前"
copy /y "%TGT%\comfy_video_worker.py" "%TGT%\_备份_分诊前\comfy_video_worker.py" >nul
echo       已备份到 %TGT%\_备份_分诊前\

echo [2/4] 复制新文件...
copy /y "%~dp0files\task_router.py" "%TGT%\task_router.py" >nul && echo       task_router.py
copy /y "%~dp0files\comfy_video_worker.py" "%TGT%\comfy_video_worker.py" >nul && echo       comfy_video_worker.py

echo [3/4] 停止接单程序...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$n=0; Get-CimInstance Win32_Process | Where-Object { $_.Name -match '^(python|pythonw)\.exe$' -and $_.CommandLine -like '*comfy_video_worker.py*' } | ForEach-Object { Write-Host ('      结束 PID ' + $_.ProcessId); Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue; $n++ }; if($n -eq 0){ Write-Host '      没找到常驻进程（可能由计划任务托管）' }"
schtasks /end /tn ComfyVideoWorker >nul 2>&1
schtasks /end /tn ComfyWorker >nul 2>&1
timeout /t 3 >nul

echo [4/4] 重新启动...
schtasks /run /tn ComfyVideoWorker >nul 2>&1
if errorlevel 1 schtasks /run /tn ComfyWorker >nul 2>&1
if errorlevel 1 (
  echo      计划任务启动失败，请手动双击「启动服务.bat」
) else (
  echo      已提交启动
)

echo.
echo ==================================================
echo   完成。10 秒后看日志确认：
echo   %TGT%\logs\comfy_video_worker.log
echo   出现「[分诊] ... 已转图片队列」说明生效
echo ==================================================
echo.
pause
exit /b 0
