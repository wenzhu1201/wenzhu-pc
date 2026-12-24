@echo off
chcp 65001 >nul
rem 只开这一个端口，别的都不动。要用管理员身份运行。
net session >nul 2>&1
if errorlevel 1 (
  echo [x] 请右键「以管理员身份运行」
  pause
  exit /b 1
)
netsh advfirewall firewall delete rule name="LanAgent-Brain" >nul 2>&1
netsh advfirewall firewall add rule name="LanAgent-Brain" dir=in action=allow protocol=TCP localport=8770 profile=any
netsh advfirewall firewall add rule name="LanAgent-Beacon" dir=in action=allow protocol=UDP localport=8771 profile=any
echo.
echo [OK] 已放行 TCP 8770（大脑）和 UDP 8771（自动发现广播）
pause
