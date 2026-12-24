param(
    [string]$PythonExe = "",
    [switch]$SkipFirewall
)
# 主控机一键部署：建 venv、装依赖、开防火墙端口。
# 用法：  powershell -ExecutionPolicy Bypass -File install.ps1

$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
Set-Location $root

Write-Host "`n=== 1/4 找 Python ===" -ForegroundColor Cyan
if (-not $PythonExe) {
    $cand = @()
    foreach ($v in @('3.12', '3.11', '3.10', '3')) {
        try {
            $p = & py "-$v" -c "import sys;print(sys.executable)" 2>$null
            if ($LASTEXITCODE -eq 0 -and $p -and (Test-Path $p)) { $cand += $p; break }
        } catch {}
    }
    if (-not $cand) {
        $c = Get-Command python -ErrorAction SilentlyContinue
        if ($c) { $cand += $c.Source }
    }
    if (-not $cand) { throw "没找到 Python 3.10+，先装一个再来。" }
    $PythonExe = $cand[0]
}
Write-Host "  用 $PythonExe"

$venv = Join-Path $root 'runtime'
if (-not (Test-Path (Join-Path $venv 'Scripts\python.exe'))) {
    Write-Host "`n=== 2/4 建虚拟环境 runtime\ ===" -ForegroundColor Cyan
    & $PythonExe -m venv $venv
} else {
    Write-Host "`n=== 2/4 虚拟环境已存在，跳过 ===" -ForegroundColor Cyan
}

$py = Join-Path $venv 'Scripts\python.exe'
Write-Host "`n=== 3/4 装依赖（第一次要下几百 MB） ===" -ForegroundColor Cyan
& $py -m pip install --upgrade pip -q
& $py -m pip install -r (Join-Path $root 'requirements-brain.txt') --disable-pip-version-check
& $py -m pip install -r (Join-Path $root 'requirements-node.txt') --disable-pip-version-check
if ($LASTEXITCODE -ne 0) {
    Write-Host "  pip 失败，换清华源重试：" -ForegroundColor Yellow
    & $py -m pip install -r (Join-Path $root 'requirements-brain.txt') `
        -i https://pypi.tuna.tsinghua.edu.cn/simple
    & $py -m pip install -r (Join-Path $root 'requirements-node.txt') `
        -i https://pypi.tuna.tsinghua.edu.cn/simple
}

Write-Host "`n=== 4/4 防火墙 ===" -ForegroundColor Cyan
if ($SkipFirewall) {
    Write-Host "  已跳过（局域网其它机器连不上时，用管理员跑 allow_firewall.bat）"
} else {
    $isAdmin = ([Security.Principal.WindowsPrincipal] `
        [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)
    if (-not $isAdmin) {
        Write-Host "  当前不是管理员，加不了规则。需要时用管理员跑 allow_firewall.bat" -ForegroundColor Yellow
    } else {
        & (Join-Path $root 'allow_firewall.bat')
    }
}

$token = 'wenzhu-lan-token'
$cfgPath = Join-Path $root 'brain\config.json'
if (Test-Path $cfgPath) {
    try { $token = (Get-Content $cfgPath -Raw | ConvertFrom-Json).server.token } catch {}
}

Write-Host "`n装好了。" -ForegroundColor Green
Write-Host "  1) 启动大脑：   start_brain.bat"
Write-Host "  2) 浏览器打开： http://<本机IP>:8770"
Write-Host "  3) 别的电脑上： 复制 node\ 整个目录过去，跑 install_node.bat"
Write-Host "  4) token 三处要一致：brain\config.json、node\config.json、头显 App 里填的"
Write-Host "     当前 token = $token`n"
