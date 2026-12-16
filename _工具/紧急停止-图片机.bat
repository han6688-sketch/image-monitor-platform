@echo off
chcp 936 >nul
title 紧急停止-图片机接单
pushd "%~dp0"

echo ==================================================
echo    紧急停止：让这台机器立刻不再领队列任务
echo ==================================================
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0紧急停止.ps1"
echo.
choice /c YN /n /m "是否同时关闭 ComfyUI（关了就绝不会再出图）？[Y=关闭 / N=保留]"
if errorlevel 2 goto :keep
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0紧急停止.ps1" -KillComfy
goto :done
:keep
echo 保留 ComfyUI 运行。
:done
echo.
echo 想恢复使用，找管理员重新启用计划任务。
echo.
pause
popd
exit /b 0
