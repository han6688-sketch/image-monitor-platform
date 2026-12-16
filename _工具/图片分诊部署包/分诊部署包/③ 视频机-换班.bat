@echo off
chcp 936 >nul
title 视频机 - 换班（等这一单做完再重启）
setlocal
pushd "%~dp0"

net session >nul 2>&1
if not "%errorlevel%"=="0" (
    echo.
    echo ==================================================
    echo    这个脚本要用管理员权限才能结束旧的接单程序
    echo ==================================================
    echo.
    echo   正在申请权限，请在弹出的窗口里点「是」...
    powershell -NoProfile -ExecutionPolicy Bypass -Command "try { Start-Process -FilePath '%~f0' -Verb RunAs -ErrorAction Stop } catch { Write-Host '' ; Write-Host '  提权失败或被拒绝' -ForegroundColor Red }"
    echo.
    echo   如果上面没有弹出新的窗口，说明权限申请被拒绝了。
    echo   请这样做：在这个 bat 上点右键 - 以管理员身份运行。
    echo.
    pause
    exit /b
)

echo ==================================================
echo    视频机换班
echo    只在这一单跑完之后的间隙重启，不会砍掉正在跑的活
echo ==================================================
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0视频机-换班.ps1"
set RC=%errorlevel%
echo.
echo --------------------------------------------------
if "%RC%"=="0" echo   [成功] 换班完成，等它领到图片单看日志里的 [分诊] 行
if "%RC%"=="1" echo   [失败] 找不到 D:\comfy-worker 工作目录
if "%RC%"=="2" echo   [失败] 找不到 python 解释器
if "%RC%"=="3" echo   [未执行] 等太久没等到空隙，什么都没动，过会儿再来一次
if "%RC%"=="4" echo   [失败] 有进程结束不掉，建议重启这台电脑后双击 4
if "%RC%"=="9" echo   [失败] 权限不足
echo   过程记录：D:\comfy-worker\logs\换班.log
echo --------------------------------------------------
echo.
pause
popd
