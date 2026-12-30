@echo off
title SkyGuard
cd /d "%~dp0"
set PYTHONUTF8=1
chcp 65001 >nul
py server.py --open
if errorlevel 1 pause
