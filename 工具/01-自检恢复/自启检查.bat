@echo off
chcp 936 >nul
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0check_autostart.ps1"
if errorlevel 1 pause
