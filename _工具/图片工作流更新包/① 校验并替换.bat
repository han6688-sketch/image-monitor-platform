@echo off
chcp 936 >nul 2>&1
setlocal
title 图片工作流更新
cd /d "%~dp0"

echo.
echo   图片工作流更新（竖版 + 横版）
echo   校验不通过就一个文件都不动，可以放心双击。
echo.

if not exist "%~dp0更新.ps1" (
  echo   [失败] 找不到 更新.ps1
  echo   请把整个压缩包解压后再双击，不要在压缩包里直接运行。
  pause
  exit /b 2
)

del "%TEMP%\imgwf_started.flag" >nul 2>&1
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0更新.ps1" %*
set RC=%ERRORLEVEL%

if not exist "%TEMP%\imgwf_started.flag" (
  echo.
  echo   [失败] PowerShell 没能启动脚本，可能被安全软件或组策略拦了。
  echo   换个方式：右键 更新.ps1 - 使用 PowerShell 运行
  pause
)

exit /b %RC%
