# 回滚到旧家（演练过再信）
# 用途：新家出问题时，30 分钟内恢复旧家。
# 注意：这会停新家、起旧家，微信收发会切回旧家。

$ErrorActionPreference = 'Stop'
Write-Host "=== 1. 停新家 ===" -ForegroundColor Cyan
# relay
$relay = Get-NetTCPConnection -LocalPort 8787 -State Listen -ErrorAction SilentlyContinue
if ($relay) { Stop-Process -Id $relay.OwningProcess -Force -ErrorAction SilentlyContinue; Write-Host "  relay 已停" }
# AstrBot
$astr = Get-NetTCPConnection -LocalPort 6185 -State Listen -ErrorAction SilentlyContinue
if ($astr) { Stop-Process -Id $astr.OwningProcess -Force -ErrorAction SilentlyContinue; Write-Host "  AstrBot 已停" }
# 桥接
Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
  Where-Object { $_.CommandLine -match 'wechatauto_bridge' } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue; Write-Host "  桥接已停" }
# monitor
Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
  Where-Object { $_.CommandLine -match 'monitor\.py' } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue; Write-Host "  monitor 已停" }

Write-Host "=== 2. 恢复旧家计划任务与启动项 ===" -ForegroundColor Cyan
foreach ($t in 'WhaleGirl Patch Guard','WhaleGirl Autostart') {
  try { Enable-ScheduledTask -TaskName $t -ErrorAction Stop | Out-Null; Write-Host "  已启用 $t" } catch { Write-Host "  启用 $t 失败: $($_.Exception.Message)" }
}
$lnk = "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup\WhaleGirl Patch Guard.lnk.disabled"
if (Test-Path $lnk) {
  Rename-Item $lnk 'WhaleGirl Patch Guard.lnk'
  Write-Host "  已恢复启动目录快捷方式"
}

Write-Host "=== 3. 起旧家 ===" -ForegroundColor Cyan
if (Test-Path 'D:\whale-girl\WhaleLauncher.exe') {
  Start-Process 'D:\whale-girl\WhaleLauncher.exe'
  Write-Host "  启动器已拉起（等它把内核和桥接带起来）"
} else {
  Write-Host "  找不到 WhaleLauncher.exe" -ForegroundColor Red
}

Write-Host "=== 4. 验证（等 60 秒后看）===" -ForegroundColor Cyan
Start-Sleep -Seconds 60
$p8787 = Get-NetTCPConnection -LocalPort 8787 -State Listen -ErrorAction SilentlyContinue
Write-Host "  旧家 8787: $(if ($p8787) { '在跑' } else { '没起' })"
$bridge = Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
  Where-Object { $_.CommandLine -match 'wechatauto_bridge' }
Write-Host "  旧家桥接: $(if ($bridge) { '在跑' } else { '没起' })"
Write-Host "回滚流程结束。若 8787 没起，手动打开 D:\whale-girl\WhaleLauncher.exe 点「启动」。"
