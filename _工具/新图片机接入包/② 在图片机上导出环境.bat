@echo off
chcp 936 >nul
title ② 在图片机上导出环境
pushd "%~dp0"
echo ============================================================
echo   ② 在【现有图片机】上导出环境到 NAS
echo   把 3 个模型 + 4 个插件复制到：
echo   \\192.168.202.11\...\_监控\_工具\图片机环境包
echo   不改本机任何配置，正在出图也能跑
echo ============================================================
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0导出环境.ps1"
set RC=%ERRORLEVEL%
popd
if not "%RC%"=="0" (
  echo.
  echo [退出码 %RC%] 导出没完成，看上面的提示。
  pause
)
exit /b %RC%
