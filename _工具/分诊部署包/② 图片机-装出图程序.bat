@echo off
chcp 936 >nul
title 图片机 - 装出图程序
pushd "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0图片机-安装并启动.ps1"
popd
