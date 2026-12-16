@echo off
chcp 936 >nul
title 视频机 - 启动
pushd "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0启动.ps1"
popd
