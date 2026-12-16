@echo off
chcp 936 >nul
title 工作流校验
pushd "%~dp0"
set "PY="
for %%D in (D C E) do (
  if exist "%%D:/comfy-worker/.venv/Scripts/python.exe" if not defined PY set "PY=%%D:/comfy-worker/.venv/Scripts/python.exe"
)
if not defined PY (
  echo.
  echo   找不到 comfy-worker\.venv\Scripts\python.exe
  echo   这台机器可能还没装接单程序。
  echo.
  pause
  exit /b 1
)
"%PY%" "%~dp0wf_check.py" %*
echo.
popd
pause
