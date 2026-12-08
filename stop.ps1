# 停止 AstrBot（只停新家，不碰旧家）
$pattern = 'D:\whale-astrbot\AstrBot'
$procs = Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
  Where-Object { $_.CommandLine -and $_.CommandLine.Contains($pattern) }
if (-not $procs) { Write-Host "没有在跑的新家 AstrBot 进程。"; return }
foreach ($p in $procs) {
  Write-Host "停止 PID $($p.ProcessId)…"
  try { Stop-Process -Id $p.ProcessId -Force -ErrorAction Stop } catch { Write-Host "  $($_.Exception.Message)" }
}
Write-Host "已停止。旧家 D:\whale-girl 未受影响。"
