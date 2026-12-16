@echo off
chcp 936 >nul
title 视频机 - 强行换班（立即重启加载分诊）
setlocal EnableExtensions

set "SELF=%~f0"
set "HERE=%~dp0"
set "BOOT=%LOCALAPPDATA%\comfy-shift-boot.log"
if not exist "%LOCALAPPDATA%" set "BOOT=%TEMP%\comfy-shift-boot.log"
>>"%BOOT%" echo.
>>"%BOOT%" echo ==== %date% %time%  启动 %SELF%

rem ------------------------------------------------------------
rem  0. 从网络路径 \\服务器\共享 运行时，先整体复制到本机再跑
rem     （Windows 不允许对 \\ 路径申请管理员权限，这是闪退的根源之一）
rem ------------------------------------------------------------
if not "%SELF:~0,2%"=="\\" goto :local

echo.
echo   检测到从网络路径运行，先把整个包复制到本机...
set "DST=%LOCALAPPDATA%\comfy-shift-pkg"
if not exist "%LOCALAPPDATA%" set "DST=%TEMP%\comfy-shift-pkg"
if exist "%DST%" rd /s /q "%DST%" >nul 2>&1
robocopy "%HERE%." "%DST%" /E /NFL /NDL /NJH /NJS /NP >nul 2>&1
if not exist "%DST%\强行换班.ps1" goto :copyfail
>>"%BOOT%" echo [boot] 网络路径，已复制到 %DST%
echo   已复制到 %DST% ，从本机继续。
start "" "%DST%\⑤ 视频机-强行换班.bat"
exit /b

:copyfail
echo   [错] 复制失败，没法从网络路径启动。
echo        请把「图片分诊部署包.zip」解压到本机（比如桌面），再双击里面的 ⑤。
>>"%BOOT%" echo [boot] 网络路径复制失败
echo.
pause
exit /b 1

rem ------------------------------------------------------------
rem  1. 包是否完整（直接在压缩包里双击时，这里就会拦住）
rem ------------------------------------------------------------
:local
if not exist "%HERE%强行换班.ps1" goto :nops1
if not exist "%HERE%files\task_router.py" goto :nofiles

rem ------------------------------------------------------------
rem  2. 管理员检查：fltmc 比 net session 可靠（不依赖 Server 服务）
rem ------------------------------------------------------------
fltmc >nul 2>&1
if errorlevel 1 goto :elevate

:main
echo ==================================================
echo    视频机 强行换班   [%COMPUTERNAME%]
echo    会把分诊代码放到位，然后重启 worker 让新代码生效
echo    手上还有活会先问你一句，不会闷着头砍
echo ==================================================
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%HERE%强行换班.ps1"
set "RC=%errorlevel%"
echo.
echo --------------------------------------------------
if "%RC%"=="0" echo   [成功] 已换班，等它领到图片单看日志里的 [分诊] 行
if "%RC%"=="1" echo   [失败] 找不到 comfy-worker 工作目录（D:\comfy-worker 之类）
if "%RC%"=="2" echo   [失败] 找不到 python 解释器
if "%RC%"=="3" echo   [未执行] 你选了放弃，或机器还在忙，什么都没动
if "%RC%"=="4" echo   [失败] 有进程结束不掉，建议重启这台电脑后双击 ④
if "%RC%"=="9" echo   [失败] 权限不足
echo   过程记录：D:\comfy-worker\logs\换班.log
echo --------------------------------------------------
>>"%BOOT%" echo [boot] 结束 RC=%RC%
echo.
pause
exit /b %RC%

rem ------------------------------------------------------------
rem  3. 申请管理员权限（关键：用 -ErrorAction Stop + 显式退出码）
rem ------------------------------------------------------------
:elevate
echo.
echo   需要管理员权限，正在请求授权，请在弹出的窗口点「是」...
>>"%BOOT%" echo [boot] 申请提权
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; try { $null = Start-Process -FilePath '%~f0' -Verb RunAs -PassThru -ErrorAction Stop; exit 0 } catch { Write-Host ''; Write-Host ('  提权失败：' + $_.Exception.Message); exit 1 }"
if errorlevel 1 goto :noadmin
>>"%BOOT%" echo [boot] 已交给管理员窗口
exit /b

:noadmin
echo.
echo --------------------------------------------------
echo   管理员权限没拿到（可能点了「否」，或系统没弹窗）。
echo.
echo   手动办法：
echo     1. 开始菜单搜索 powershell
echo     2. 右键「Windows PowerShell」，选「以管理员身份运行」
echo     3. 把下面这一行复制进去，回车：
echo.
echo        powershell -ExecutionPolicy Bypass -File "%~dp0强行换班.ps1"
echo.
echo     窗口里它会自己判断忙不忙；要你确认时输入 GO 回车。
echo --------------------------------------------------
>>"%BOOT%" echo [boot] 提权被拒
echo.
pause
exit /b 9

rem ------------------------------------------------------------
rem  4. 包不完整
rem ------------------------------------------------------------
:nops1
echo.
echo   [错] 这个文件夹里没有 强行换班.ps1，包不完整。
echo        请把「图片分诊部署包.zip」整个解压成文件夹后再双击。
>>"%BOOT%" echo [boot] 缺 强行换班.ps1
echo.
pause
exit /b 1

:nofiles
echo.
echo   [错] 缺少 files\task_router.py，包不完整。
echo.
echo        常见原因：直接在压缩包里双击了，或者只把 bat 单独拖了出来。
echo        正确做法：右键「图片分诊部署包.zip」-「全部解压」，
echo                  再进解压出来的文件夹双击本文件。
>>"%BOOT%" echo [boot] 缺 files\task_router.py
echo.
pause
exit /b 1
