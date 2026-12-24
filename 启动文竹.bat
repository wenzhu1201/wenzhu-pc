@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 文竹 PC · 一键启动

set "PY=%~dp0runtime\Scripts\python.exe"
set "SOVITS=D:\soft\AI_soft\t2vo_v2vo\t2vo\GPT-SoVITS-v2pro-20250604-nvidia50"
set "SOVPY=%SOVITS%\runtime\python.exe"

if not exist "%PY%" (
  echo 还没装环境，先跑： powershell -ExecutionPolicy Bypass -File install.ps1
  pause
  exit /b 1
)

rem ---------- 1. 音色服务（GPT-SoVITS） ----------
netstat -ano | findstr /c:"127.0.0.1:9880" | findstr /i "LISTENING" >nul
if errorlevel 1 (
  if exist "%SOVPY%" (
    echo [1/2] 正在拉起音色服务（你的声音）…
    start "" /min "%SOVPY%" "%SOVITS%\api_v2.py" -a 127.0.0.1 -p 9880
    echo      等它就绪，第一次大约 1 分钟，别关这个窗口。
    set /a n=0
    :wait_sov
    netstat -ano | findstr /c:"127.0.0.1:9880" | findstr /i "LISTENING" >nul
    if not errorlevel 1 goto sov_ok
    set /a n+=1
    if %n% geq 120 goto sov_timeout
    timeout /t 1 /nobreak >nul
    goto wait_sov
    :sov_timeout
    echo      [!] 音色服务没起来，这回先用系统默认声音。可以去看 %SOVITS%\api_v2.err.log
    goto sov_done
    :sov_ok
    echo      [OK] 音色服务已就绪（127.0.0.1:9880）
    :sov_done
  ) else (
    echo [1/2] 没找到 GPT-SoVITS，跳过音色服务，先用系统默认声音。
  )
) else (
  echo [1/2] 音色服务已经在跑了。
)

rem ---------- 2. 大脑 ----------
echo [2/2] 启动文竹的大脑…
set PYTHONUNBUFFERED=1
cd /d "%~dp0brain"
"%PY%" server.py
echo.
echo 大脑停了。按任意键关窗口。
pause >nul
