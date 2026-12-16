@echo off
chcp 936 >nul
title 图片机 - 切换到新版（只做图片队列）
pushd "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0切换.ps1"
popd
