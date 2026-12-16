@echo off
setlocal
title Fix duplicate workers (needs admin)
pushd "%~dp0"
fltmc >nul 2>&1
if %errorlevel%==0 goto run
echo.
echo   Need Administrator. A UAC prompt will appear, please click Yes.
echo.
powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process powershell.exe -Verb RunAs -ArgumentList '-NoProfile','-ExecutionPolicy','Bypass','-File','%~dp0fix_dup_all.ps1'"
popd
exit /b
:run
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0fix_dup_all.ps1"
popd
endlocal
