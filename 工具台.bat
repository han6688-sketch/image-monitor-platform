@echo off
chcp 936 >nul
title 视频生成中台 工具台
if not exist "%~dp0工具\工具台.bat" (
  echo.
  echo   找不到 %~dp0工具\工具台.bat
  echo   共享可能没连上，先打开 \\192.168.202.11\设计素材交付专用 再试。
  echo.
  pause
  exit /b 1
)
call "%~dp0工具\工具台.bat"
