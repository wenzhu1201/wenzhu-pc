param(
    [Parameter(Mandatory = $true)][string]$Python
)

# 把受控端注册成「登录时自动启动」，用 pythonw 跑，不留黑窗口。
$ErrorActionPreference = 'Stop'

$pyw = Join-Path (Split-Path $Python -Parent) 'pythonw.exe'
if (-not (Test-Path $pyw)) { $pyw = $Python }

$script = Join-Path $PSScriptRoot 'agent.py'
if (-not (Test-Path $script)) { throw "找不到 $script" }

$taskName = 'LanAgentNode'

$action = New-ScheduledTaskAction -Execute $pyw -Argument "`"$script`"" -WorkingDirectory $PSScriptRoot
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger `
    -Settings $settings -Principal $principal -Force | Out-Null

Start-ScheduledTask -TaskName $taskName

Write-Host ""
Write-Host "  [OK] 已注册计划任务 $taskName（登录后自动启动）"
Write-Host "       解释器: $pyw"
Write-Host "       脚本  : $script"
Write-Host "       现在已启动。要停掉： Stop-ScheduledTask -TaskName $taskName"
Write-Host "       要卸载：     node\uninstall_node.bat"
Write-Host ""
