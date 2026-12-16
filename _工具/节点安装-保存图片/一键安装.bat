@echo off
chcp 65001 >nul
pushd "%~dp0"

echo.
echo 正在以管理员以外的普通权限安装，若报权限错误请右键本文件选"以管理员身份运行"
echo.

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install_node.ps1"

popd
echo.
pause
