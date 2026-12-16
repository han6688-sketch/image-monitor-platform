@echo off
chcp 936 >nul
title 修取片路径
echo ==========================================================
echo   把 comfy.watch_dirs 收敛成本机 output
echo   去掉 NAS 共享项；改完重启 worker 才生效
echo ==========================================================
echo.
set "PY="
for %%P in ("C:\cmofyui\ComfyUI-aki-v1.6\python\python.exe") do if exist %%P set "PY=%%~P"
if not defined PY for %%P in ("D:\comfy-worker\.venv\Scripts\python.exe") do if exist %%P set "PY=%%~P"
if not defined PY for %%P in ("C:\comfy-worker\.venv\Scripts\python.exe") do if exist %%P set "PY=%%~P"
if not defined PY (
    echo [错误] 没找到 python.exe
    pause
    exit /b 1
)
echo 使用 Python: %PY%
"%PY%" "%~dp0fix_watch_dirs.py"
echo.
pause
