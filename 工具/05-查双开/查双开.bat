@echo off
chcp 936 >nul
title 查双开（只读）
echo ============================================
echo   检查这台有几个接单进程
echo   只读，不动任何东西；报告存 NAS 的 _监控\诊断
echo ============================================
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0check_dup.ps1"
echo.
echo 完成，按任意键关闭...
pause >nul
