@echo off
chcp 65001 >nul
schtasks /End /TN "LanAgentNode" >nul 2>&1
schtasks /Delete /TN "LanAgentNode" /F >nul 2>&1
echo 已停止并删除开机自启任务 LanAgentNode。
echo （代码和依赖没删，直接再跑 install_node.bat 就能装回来）
pause
