@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Restarting ComfyUI to load imported plugin nodes...
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0restart_comfyui.ps1"
echo.
pause
