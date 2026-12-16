@echo off
chcp 936 >nul
title 视频机 - 装任务分诊（只装代码，不重启）
setlocal
set TGT=D:\comfy-worker

echo ==================================================
echo    给这台视频机装「任务分诊」
echo    装完不会打断正在跑的任务，重启交给「③ 视频机-换班.bat」
echo ==================================================
echo.

if not exist "%TGT%\comfy_video_worker.py" (
  echo [错] 找不到 %TGT%\comfy_video_worker.py
  echo      如果这台机器的程序不在 D 盘，请把上面的 set TGT= 改成实际目录后重跑
  pause
  exit /b 1
)

echo [1/3] 备份原文件...
if not exist "%TGT%\_备份_分诊前" mkdir "%TGT%\_备份_分诊前"
copy /y "%TGT%\comfy_video_worker.py" "%TGT%\_备份_分诊前\comfy_video_worker.py" >nul
echo       已备份到 %TGT%\_备份_分诊前\

echo [2/3] 复制新文件...
copy /y "%~dp0files\task_router.py" "%TGT%\task_router.py" >nul && echo       task_router.py
copy /y "%~dp0files\comfy_video_worker.py" "%TGT%\comfy_video_worker.py" >nul && echo       comfy_video_worker.py

echo [3/3] 完成（还没生效，需要换班）
echo.
echo ==================================================
echo   下一步：双击「③ 视频机-换班.bat」
echo   它会等这台机器当前任务跑完，自动重启加载分诊，
echo   不会打断正在跑的活。跑完日志里出现：
echo     [分诊] 任务 id=xxxx 判定=image ... 已转图片队列
echo   就说明生效了。
echo ==================================================
echo.
pause
exit /b 0
