@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 安装受控端

echo === 1/3 找 Python ===
set "PY=%~dp0..\runtime\Scripts\python.exe"
if exist "%PY%" goto :haspy
set "PY="
where py >nul 2>&1
if not errorlevel 1 set "PY=py -3"
if not defined PY (
  where python >nul 2>&1
  if not errorlevel 1 set "PY=python"
)
if not defined PY (
  echo [x] 没找到 Python。请先装 Python 3.10+（勾 Add to PATH）再跑这个。
  pause
  exit /b 1
)

:haspy
echo === 2/3 装依赖 ===
%PY% -m pip install -r requirements-node.txt --disable-pip-version-check
if errorlevel 1 (
  echo [x] 依赖装失败，检查网络或换 pip 源：
  echo     pip install -r requirements-node.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
  pause
  exit /b 1
)

echo === 3/3 注册开机自启 ===
for /f "delims=" %%i in ('%PY% -c "import sys;print(sys.executable)"') do set "PYEXE=%%i"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0register_task.ps1" -Python "%PYEXE%"

echo.
echo 装完了。现在应该已经在后台跑起来了，回主控机看网页控制台有没有这台机器。
pause
