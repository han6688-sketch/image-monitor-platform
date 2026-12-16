@echo off
chcp 936 >nul
title ④ 安装图片接单程序
pushd "%~dp0"
echo ============================================================
echo   ④ 安装图片接单程序 + 注册开机自启
echo   装之前请先跑过 ① 检测，确认模型和插件都齐了
echo ============================================================
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0安装.ps1"
set RC=%ERRORLEVEL%
popd
if not "%RC%"=="0" (
  echo.
  echo [退出码 %RC%] 安装没完成，看上面的提示。
  pause
)
exit /b %RC%
