@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 局域网电脑管家 · 受控端

rem 优先用主控机上那个 venv（同一台机器的场景）
set "PY=%~dp0..\runtime\Scripts\python.exe"
if exist "%PY%" goto :run

rem 否则找系统 Python
set "PY="
where py >nul 2>&1
if not errorlevel 1 set "PY=py -3"
if not defined PY (
  where python >nul 2>&1
  if not errorlevel 1 set "PY=python"
)
if not defined PY (
  echo [x] 没找到 Python。装一个 3.10^+ 的 Python，安装时勾上 Add python.exe to PATH。
  pause
  exit /b 1
)

:run
echo 受控端启动中（Ctrl+C 退出）…
%PY% agent.py %*
if errorlevel 1 pause
