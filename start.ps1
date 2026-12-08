# 启动 AstrBot（新家，独立 venv，不碰旧家）
$ErrorActionPreference = 'Stop'
$root = 'D:\whale-astrbot'
$venv = Join-Path $root 'venv\Scripts\python.exe'
$app = Join-Path $root 'AstrBot'
if (-not (Test-Path $venv)) { throw "找不到 venv：$venv" }
if (-not (Test-Path $app)) { throw "找不到源码：$app" }
Set-Location $app
Write-Host "AstrBot 启动中… WebUI 默认 http://localhost:6185" -ForegroundColor Cyan
Write-Host "（Ctrl+C 停止）" -ForegroundColor DarkGray
& $venv main.py @args
