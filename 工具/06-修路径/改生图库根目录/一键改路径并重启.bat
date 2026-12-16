@echo off
chcp 65001 >nul
title One-click: change path and restart
echo ============================================
echo   Change image NAS root + restart worker
echo   (PowerShell version, no Python needed)
echo ============================================
echo.
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0change_root.ps1"
echo.
echo If UAC popped up, click Yes and wait.
pause
