@echo off
chcp 936 >nul
setlocal
title 更新看板程序
echo.
echo   更新「视频生成中台」看板程序（带日期筛选）
echo   只替换 dashboard.py 并重启看板生成器
echo   不影响接单 worker、不打断正在生成的视频
echo.
set "PS=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
if not exist "%PS%" set "PS=powershell"
"%PS%" -NoProfile -ExecutionPolicy Bypass -File "%~dp0update_dashboard.ps1"
