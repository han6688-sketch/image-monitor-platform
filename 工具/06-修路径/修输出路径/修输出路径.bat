@echo off
chcp 936 >nul
title 修输出路径
echo ============================================
echo   把成片输出改回本机 ComfyUI\output
echo   不用重启，下一单生效
echo ============================================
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
echo.
"%PY%" "%~dp0fix_save_dir.py"
echo.
pause
