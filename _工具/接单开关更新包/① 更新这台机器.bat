@echo off
chcp 936 >nul
title 接单开关更新
set "SRC=%~dp0"
set "STAMP=%DATE:~0,4%%DATE:~5,2%%DATE:~8,2%-%TIME:~0,2%%TIME:~3,2%%TIME:~6,2%"
set "STAMP=%STAMP: =0%"
set "BLOG=%TEMP%\comfy-update-bat-%STAMP%.log"
del "%BLOG%" >nul 2>nul

call :L "=============================================="
call :L " 接单开关更新 - %COMPUTERNAME% - %DATE% %TIME%"
call :L "=============================================="
call :L ""

if not exist "%SRC%update.ps1" goto :nops
if not exist "%SRC%launch.ps1" goto :nolaunch

rem 包放在 comfy-worker 里时，上级目录就是工作目录
for %%i in ("%~dp0..") do set "GUESS=%%~fi"

rem 提权后网络盘可能消失，先整包复制到本机公共目录
set "TMPD=%ProgramData%\ComfySwitchUpdate"
if exist "%TMPD%" rd /s /q "%TMPD%" >nul 2>nul
mkdir "%TMPD%" >nul 2>nul
if not exist "%TMPD%" set "TMPD=%TEMP%\comfy-switch-update"
if not exist "%TMPD%" mkdir "%TMPD%" >nul 2>nul
if not exist "%TMPD%" goto :notmp

call :L "复制到本机：%TMPD%"
robocopy "%SRC%." "%TMPD%" /E /NFL /NDL /NJH /NJS /NP >nul
if errorlevel 8 goto :copyfail
> "%TMPD%\target.txt" echo %GUESS%

if exist "%TMPD%\update.ps1" goto :run
call :L "[X] 复制后找不到 update.ps1"
goto :end

:run
echo  %TMPD% | find " " >nul
if not errorlevel 1 call :L "[注意] 安装目录带空格，若脚本报路径错，请把本包复制到 D 盘再运行"
call :L "接着会弹 UAC，请点「是」；之后会开一个管理员窗口跑更新"
call :L "本窗口会在它结束后一次性显示结果，别急着关"
call :L ""
powershell -NoProfile -ExecutionPolicy Bypass -File "%TMPD%\launch.ps1" -Target "%TMPD%\update.ps1" > "%TMPD%\runas.out" 2>&1
set "RC=%errorlevel%"
type "%TMPD%\runas.out"
call :L ""
call :L "提权进程退出码：%RC%"
goto :end

:nops
call :L "[X] 找不到 update.ps1，本包不完整（请重新复制整个文件夹）"
goto :end

:nolaunch
call :L "[X] 找不到 launch.ps1，本包不完整（请重新复制整个文件夹）"
goto :end

:notmp
call :L "[X] 无法创建本机临时目录，检查 C 盘权限"
goto :end

:copyfail
call :L "[X] 复制到本机临时目录失败，多半是网络盘断开了"
call :L "    重新连一下 NAS 再双击"
goto :end

:end
call :L ""
call :L "本机日志：%BLOG%"
if exist "\\192.168.202.11\设计素材交付专用\素材Agent\_监控\诊断" goto :pushlog
call :L "[注意] NAS 诊断目录连不上，日志只存在本机"
goto :fin

:pushlog
copy /y "%BLOG%" "\\192.168.202.11\设计素材交付专用\素材Agent\_监控\诊断\更新-bat-%COMPUTERNAME%-%STAMP%.log" >nul 2>nul
for %%f in ("%TMPD%\update-*.log") do copy /y "%%~ff" "\\192.168.202.11\设计素材交付专用\素材Agent\_监控\诊断\更新-%COMPUTERNAME%-%STAMP%.log" >nul 2>nul
if exist "%TMPD%\runas.out" copy /y "%TMPD%\runas.out" "\\192.168.202.11\设计素材交付专用\素材Agent\_监控\诊断\更新-管理员窗口-%COMPUTERNAME%-%STAMP%.log" >nul 2>nul
call :L "日志已复制到 NAS 诊断目录"

:fin
call :L "上面的管理员窗口关掉后，这个窗口也可以关了"
pause
exit /b 0

:L
echo %~1
>>"%BLOG%" echo [%TIME:~0,8%] %~1
exit /b 0
