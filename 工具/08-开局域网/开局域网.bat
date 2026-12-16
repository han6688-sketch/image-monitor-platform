@echo off
chcp 936 >nul
setlocal
title 开放局域网访问  %COMPUTERNAME%
pushd "%~dp0"

fltmc >nul 2>&1
if %errorlevel%==0 goto run

echo.
echo   修改防火墙需要管理员权限，马上会弹出 UAC 窗口，请点"是"。
echo.
powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process powershell.exe -Verb RunAs -ArgumentList '-NoProfile','-ExecutionPolicy','Bypass','-NoExit','-File','%~dp0open_lan.ps1'"
popd
exit /b

:run
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0open_lan.ps1"
echo.
pause
popd
endlocal
