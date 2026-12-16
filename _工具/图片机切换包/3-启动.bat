@echo off
chcp 936 >nul
title Æô¶¯Í¼Æ¬³öÍ¼
pushd "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0Æô¶¯.ps1"
popd
