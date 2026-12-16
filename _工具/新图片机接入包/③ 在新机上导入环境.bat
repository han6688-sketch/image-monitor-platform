@echo off
chcp 936 >nul
title ③ 在新机上导入环境
pushd "%~dp0"
echo ============================================================
echo   ③ 在【新图片机】上从 NAS 环境包导入模型与插件
echo   只往本机 ComfyUI 目录放文件；装完要重启一次 ComfyUI
echo ============================================================
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0导入环境.ps1"
set RC=%ERRORLEVEL%
popd
if not "%RC%"=="0" (
  echo.
  echo [退出码 %RC%] 导入没完成，看上面的提示。
  pause
)
exit /b %RC%
