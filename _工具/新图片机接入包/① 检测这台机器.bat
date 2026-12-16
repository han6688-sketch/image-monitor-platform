@echo off
chcp 936 >nul
title ① 检测这台机器 - 图片机
pushd "%~dp0"
echo ============================================================
echo   ① 检测这台机器能不能跑 MOSS 出图
echo   只读检查：ComfyUI / 节点 / 模型 / NAS，不改任何东西
echo ============================================================
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0检测.ps1"
set RC=%ERRORLEVEL%
popd
if not "%RC%"=="0" (
  echo.
  echo [退出码 %RC%] 上面有失败项，按提示处理后再跑一次。
  pause
)
exit /b %RC%
