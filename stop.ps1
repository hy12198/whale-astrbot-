# 停止 AstrBot（只停新家，不碰旧家）
# 注意：AstrBot 的进程命令行是 `"D:\whale-astrbot\venv\Scripts\python.exe" main.py`
# （相对脚本，工作目录是 AstrBot），命令行里**没有** `\AstrBot` 这一段；
# 以前按 `D:\whale-astrbot\AstrBot` 匹配会一个都找不到。改成和 watchdog.py
# 的 astrbot_pids() 同一口径：main.py + whale-astrbot，排除 monitor/relay/bridge。
$procs = Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
  Where-Object {
    $cmd = [string]$_.CommandLine
    $cmd -and $cmd -match 'main\.py' -and $cmd -match 'whale-astrbot' -and
    $cmd -notmatch 'monitor\.py|whale-relay\.py|-m\s+bridge|wechatauto_bridge'
  }
if (-not $procs) { Write-Host "没有在跑的新家 AstrBot 进程。"; return }
foreach ($p in $procs) {
  Write-Host "停止 PID $($p.ProcessId)…"
  try { Stop-Process -Id $p.ProcessId -Force -ErrorAction Stop } catch { Write-Host "  $($_.Exception.Message)" }
}
Write-Host "已停止。旧家 D:\whale-girl 未受影响。"
