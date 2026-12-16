@echo off
chcp 936 >nul
title ֹͣͼƬ��ͼ
pushd "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0ֹͣ.ps1"
popd
