@echo off
chcp 936 >nul
title 自检-接单开关是否已更新
set "SRC=%~dp0"

echo ==============================================
echo  检查这台机器的接单程序版本（只读，不改文件）
echo ==============================================
echo.

if not exist "%SRC%check.ps1" goto :nofile

powershell -NoProfile -ExecutionPolicy Bypass -File "%SRC%check.ps1"
set "RC=%errorlevel%"
echo.
if not "%RC%"=="0" echo [提示] 退出码 %RC%
pause
exit /b %RC%

:nofile
echo [X] 同目录下没找到 check.ps1，包不完整
pause
exit /b 2
