@echo off
setlocal enabledelayedexpansion
pushd "%~dp0"
title 视频中台工具台  %COMPUTERNAME%

:menu
cls
echo.
echo  ============================================================
echo    视频生成中台  ·  工具台                     2026-12-08
echo    本机: %COMPUTERNAME%
echo  ============================================================
echo.
echo    [1] 检查这台机器          只读，几秒出结果，报告存 NAS
echo    [2] 重启后一键恢复        ComfyUI / 接单 / 看板 缺什么补什么
echo.
echo    看门狗 ComfyWatchdog      每 2 分钟巡检，ComfyUI 掉了自动拉起

echo    [3] 更新看板              把这台机器的看板程序换成最新版
echo    [4] 对齐到本机标准版      比对并覆盖不一致的 worker / 看板 / 工作流
echo.
echo    [5] 查双开                只读，看这台有几个接单进程
echo    [6] 修双开                清掉多余的接单进程（需管理员）
echo.
echo    [7] 修取片路径            统一 worker 扫描的取片目录
echo    [8] 修输出路径            统一成片输出目录，避免三台互抢
echo    [L] 开局域网访问          放行 8188 + 改监听地址，供远程调试
echo.
echo    [9] 打开看板              [W] 校验工作流（改完工作流跑一遍）
echo    [0] 退出
echo.
choice /c 1234567890wl /n /m "   请选择: "
if errorlevel 12 goto pl
if errorlevel 11 goto pw
if errorlevel 10 goto end
if errorlevel 9 goto p9
if errorlevel 8 goto p8
if errorlevel 7 goto p7
if errorlevel 6 goto p6
if errorlevel 5 goto p5
if errorlevel 4 goto p4
if errorlevel 3 goto p3
if errorlevel 2 goto p2
if errorlevel 1 goto p1

:p1
call "%~dp001-自检恢复\自启检查.bat"
goto menu

:p2
call "%~dp001-自检恢复\重启后一键恢复.bat"
goto menu

:p3
call "%~dp002-更新看板\更新看板.bat"
goto menu

:p4
call "%~dp003-对齐标准版\对齐到本机.bat"
goto menu

:p5
call "%~dp005-查双开\查双开.bat"
goto menu

:p6
call "%~dp004-修双开\彻底修双开.bat"
goto menu

:p7
call "%~dp006-修路径\修取片路径\修取片路径.bat"
goto menu

:p8
call "%~dp006-修路径\修输出路径\修输出路径.bat"
goto menu

:p9
start "" "\\192.168.202.11\设计素材交付专用\素材Agent\_监控\看板.html"
goto menu

:pl
call "%~dp008-开局域网\开局域网.bat"
goto menu

:pw
call "%~dp007-校验工作流\校验工作流.bat"
goto menu

:end
popd
endlocal
