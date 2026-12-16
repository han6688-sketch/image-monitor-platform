@echo off
chcp 936 >nul
title 视频机 - 切到队列模式 v3
setlocal EnableExtensions

set "SELF=%~f0"
set "HERE=%~dp0"
set "NAS=\\192.168.202.11\设计素材交付专用\素材Agent\_监控"
set "TRACE=%NAS%\诊断\%COMPUTERNAME%-06切换追踪.log"
set "BOOT=%LOCALAPPDATA%\comfy-queue-boot.log"

if not exist "%NAS%\诊断" md "%NAS%\诊断" >nul 2>&1
>>"%TRACE%" echo. 2>nul
>>"%TRACE%" echo ==== %date% %time%  启动  源=%~f0  参数=%* 2>nul
>>"%BOOT%" echo ==== %date% %time%  启动 %SELF% 2>nul

rem ============================================================
rem  A. 无论从哪儿打开，先整包复制到本机
rem     UNC 不能提权；映射盘提权后消失；压缩包里预览会缺文件
rem     这三种闪退都用「先复制到本机」一次性规避
rem ============================================================
if "%COMFY_LOCAL%"=="1" goto :aftercopy

set "DST=%LOCALAPPDATA%\comfy-queue-pkg"
if not exist "%LOCALAPPDATA%" set "DST=%TEMP%\comfy-queue-pkg"
if /i "%~dp0"=="%DST%\" goto :aftercopy

echo.
echo   正在把整个包复制到本机（%DST%）...
if exist "%DST%" rd /s /q "%DST%" >nul 2>&1
robocopy "%HERE%." "%DST%" /E /NFL /NDL /NJH /NJS /NP >nul 2>&1
if not exist "%DST%\切队列模式.ps1" goto :copyfail
if not exist "%DST%\files\comfy_video_worker.py" goto :copyfail
>>"%TRACE%" echo [追踪] 已复制到 %DST%，转本机运行 2>nul
echo   复制完成，从本机继续。
set "COMFY_LOCAL=1"
call "%DST%\⑥ 视频机-切到队列模式.bat"
exit /b %errorlevel%

:copyfail
echo.
echo   [错] 复制失败，包不完整或这个路径读不了。
echo        请把「队列模式切换包.zip」解压到桌面，再双击里面的 6。
>>"%TRACE%" echo [追踪] 复制失败，源路径=%HERE% 2>nul
echo.
pause
exit /b 1

rem ============================================================
rem  B. 本机路径下：包完整性 -> 权限 -> 干活
rem ============================================================
:aftercopy
if not exist "%~dp0切队列模式.ps1" goto :nops1
if not exist "%~dp0files\comfy_video_worker.py" goto :nofiles

fltmc >nul 2>&1
if errorlevel 1 goto :elevate

:main
echo ==================================================
echo    视频机 切到队列模式  v3   [%COMPUTERNAME%]
echo.
echo    做完这次，这台机器只从 NAS 视频队列领活，
echo    不再和中台抢单；图片单不会再被它碰到。
echo.
echo    它手上那单会跑完再换，不会砍活。
echo ==================================================
echo.
>>"%TRACE%" echo [追踪] 权限=管理员，开始执行 切队列模式.ps1 2>nul
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0切队列模式.ps1"
set "RC=%errorlevel%"
echo.
echo --------------------------------------------------
set "KNOWN="
if "%RC%"=="0" set "KNOWN=1"
if "%RC%"=="1" set "KNOWN=1"
if "%RC%"=="2" set "KNOWN=1"
if "%RC%"=="3" set "KNOWN=1"
if "%RC%"=="4" set "KNOWN=1"
if "%RC%"=="5" set "KNOWN=1"
if "%RC%"=="9" set "KNOWN=1"
if not defined KNOWN echo   [失败] 未知退出码 %RC% —— 说明 ps1 根本没跑起来（PowerShell 被组策略或杀软拦了），把这句和追踪日志发我
if "%RC%"=="0" echo   [成功] 已切到队列模式，正在从 NAS 视频队列领活
if "%RC%"=="1" echo   [失败] 这台机器上没找到 comfy-worker 工作目录（已查 C:/D:/E:/F: 和运行中进程）
if "%RC%"=="2" echo   [失败] 找不到 python 解释器
if "%RC%"=="3" echo   [未执行] 等太久没等到空闲，什么都没动，过会儿再来
if "%RC%"=="4" echo   [失败] 有进程结束不掉 / 起不来，建议重启这台电脑后再双击 6
if "%RC%"=="5" echo   [失败] 配置没改成 NAS 模式（已自动回滚）
if "%RC%"=="9" echo   [失败] 权限不足
echo   过程记录：工作目录下 logs\队列模式.log
echo   追踪记录：%TRACE%
echo --------------------------------------------------
>>"%TRACE%" echo [追踪] ps1 返回 RC=%RC% 2>nul
>>"%BOOT%" echo ==== 结束 RC=%RC% 2>nul
echo.
echo   窗口会一直留在这里，看完再按任意键关闭。
pause
exit /b %RC%

rem ------------------------------------------------------------
rem  C. 申请管理员权限（-Wait，父窗口不关，退出码能传回来）
rem ------------------------------------------------------------
:elevate
echo.
echo   需要管理员权限。若弹出授权窗口请点「是」...
>>"%TRACE%" echo [追踪] 不是管理员，申请提权，目标=%SELF% 2>nul
powershell -NoProfile -ExecutionPolicy Bypass -Command "try { $p = Start-Process -FilePath '%SELF%' -Verb RunAs -Wait -PassThru -ErrorAction Stop; exit $p.ExitCode } catch { exit 90 }"
set "RC=%errorlevel%"
>>"%TRACE%" echo [追踪] 提权子进程返回 RC=%RC% 2>nul
if "%RC%"=="90" goto :noadmin
exit /b %RC%

:noadmin
echo.
echo --------------------------------------------------
echo   管理员权限没拿到（可能点了「否」，或系统没弹授权框）。
echo.
echo   手动办法：
echo     1. 开始菜单搜索 powershell
echo     2. 右键「Windows PowerShell」-「以管理员身份运行」
echo     3. 复制下面这一行进去，回车：
echo.
echo        powershell -ExecutionPolicy Bypass -File "%~dp0切队列模式.ps1"
echo.
echo --------------------------------------------------
>>"%TRACE%" echo [追踪] 提权被拒 2>nul
echo.
pause
exit /b 9

rem ------------------------------------------------------------
rem  D. 包不完整
rem ------------------------------------------------------------
:nops1
echo.
echo   [错] 这个文件夹里没有 切队列模式.ps1，包不完整。
echo        请把「队列模式切换包.zip」整个解压成文件夹后再双击。
>>"%TRACE%" echo [追踪] 缺 切队列模式.ps1 2>nul
echo.
pause
exit /b 1

:nofiles
echo.
echo   [错] 缺少 files\comfy_video_worker.py，包不完整。
echo.
echo        常见原因：直接在压缩包里双击了，或者只把 bat 单独拖了出来。
echo        正确做法：右键「队列模式切换包.zip」-「全部解压」，
echo                  再进解压出来的文件夹双击本文件。
>>"%TRACE%" echo [追踪] 缺 files\comfy_video_worker.py 2>nul
echo.
pause
exit /b 1
