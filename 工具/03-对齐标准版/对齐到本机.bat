@echo off
chcp 936 >nul
title Align to PC-2 reference build
pushd "%~dp0"

echo ==========================================================
echo  Align this machine to PC-2 (reference build)
echo   - checks fingerprints: worker / dashboard / workflow json
echo   - overwrites ONLY mismatched files from the reference copy
echo   - reports worker process count, never kills anything
echo   - config.json, state and logs are left untouched
echo ==========================================================
echo.

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0align_to_pc2.ps1"

echo.
popd
pause