@echo off
chcp 936 >nul
title 重启接单程序
set "SRC=%~dp0"

echo ==============================================
echo  重启接单程序 - %COMPUTERNAME%
echo ==============================================
echo.
echo 说明：结束旧的接单程序，再按原样重新拉起。
echo       不需要管理员权限；如果提示进程结束不掉，
echo       就关掉本窗口，右键本文件选「以管理员身份运行」。
echo.

if not exist "%SRC%restart.ps1" goto :nofile

powershell -NoProfile -ExecutionPolicy Bypass -File "%SRC%restart.ps1"
set "RC=%errorlevel%"
echo.
echo [退出码] %RC%
goto :end

:nofile
echo [X] 找不到 restart.ps1，本包不完整，请重新复制整个文件夹

:end
echo.
pause
exit /b 0
