@echo off
chcp 936 >nul
title Í¼Æ¬»úµ±Ç°×´Ì¬
pushd "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0×´Ì¬.ps1"
popd
