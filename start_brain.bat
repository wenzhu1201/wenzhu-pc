@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 局域网电脑管家 · 大脑

set "PY=%~dp0runtime\Scripts\python.exe"
if not exist "%PY%" (
  echo 还没装环境，先跑： powershell -ExecutionPolicy Bypass -File install.ps1
  pause
  exit /b 1
)

rem 关掉 Python 输出缓冲，日志才实时刷
set PYTHONUNBUFFERED=1
cd /d "%~dp0brain"
"%PY%" server.py
echo.
echo 大脑停了。按任意键关窗口。
pause >nul
