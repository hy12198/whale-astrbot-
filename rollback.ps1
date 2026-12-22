# 回滚到旧家（演练过再信）
# 用途：新家出问题时，30 分钟内恢复旧家。
# 注意：这会停新家、起旧家，微信收发会切回旧家。
#
# C-54（audit-ops P1-2）：
#   - 先禁用新家 Watchdog / Autostart，否则 watchdog 2 分钟内会把新家再拉起来；
#   - 停新桥接要认 `-m bridge` / `bridge\config.toml` / `whale-bridge`（旧脚本只认
#     `wechatauto_bridge`，新家桥接停不掉）；
#   - 停完等 8787/6185 真正释放、确认新桥接为 0 再起旧家；
#   - 末尾复核新家任务仍是 Disabled、新桥接仍是 0。

$ErrorActionPreference = 'Stop'

function Get-BridgeProcs {
    Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
        Where-Object {
            $c = [string]$_.CommandLine
            if (-not $c) { return $false }
            ($c -match '-m\s+bridge') -or ($c -match 'wechatauto_bridge') -or
            ($c -match 'whale-bridge') -or ($c -match 'whale-astrbot[\\/]bridge')
        }
}

function Get-NewBridgeProcs {
    Get-BridgeProcs | Where-Object {
        $c = [string]$_.CommandLine
        ($c -match '-m\s+bridge') -or ($c -match 'whale-bridge') -or
        ($c -match 'whale-astrbot[\\/]bridge')
    }
}

function Get-OldBridgeProcs {
    Get-BridgeProcs | Where-Object {
        $c = [string]$_.CommandLine
        ($c -match 'wechatauto_bridge') -and ($c -notmatch '-m\s+bridge') -and
        ($c -notmatch 'whale-astrbot[\\/]bridge')
    }
}

function Get-NewServiceProcs {
    Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
        Where-Object {
            $c = [string]$_.CommandLine
            if (-not $c -or $c -notmatch 'whale-astrbot') { return $false }
            if ($c -match '-m\s+bridge|wechatauto_bridge|whale-bridge') { return $false }
            $c -match 'main\.py|whale-relay\.py|monitor\.py'
        }
}

function Wait-PortsFree([int[]]$ports, [int]$seconds) {
    $deadline = (Get-Date).AddSeconds($seconds)
    while ($true) {
        $busy = @()
        foreach ($p in $ports) {
            if (Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue) {
                $busy += $p
            }
        }
        if ($busy.Count -eq 0) { return $true }
        if ((Get-Date) -ge $deadline) {
            Write-Host "  端口仍未释放：$($busy -join ', ')" -ForegroundColor Red
            return $false
        }
        Start-Sleep -Seconds 1
    }
}

Write-Host "=== 1. 先停新家计划任务（防止 watchdog 把新家拉回来） ===" -ForegroundColor Cyan
foreach ($t in 'WhaleAstrBot Watchdog', 'WhaleAstrBot Autostart') {
    try {
        Disable-ScheduledTask -TaskName $t -ErrorAction Stop | Out-Null
        Write-Host "  已禁用 $t"
    } catch {
        Write-Host "  禁用 $t 失败: $($_.Exception.Message)" -ForegroundColor Yellow
    }
}

Write-Host "=== 2. 停新家 ===" -ForegroundColor Cyan
# 监听端口上的 relay/AstrBot
foreach ($port in 8787, 6185) {
    $conn = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($conn) {
        Stop-Process -Id $conn.OwningProcess -Force -ErrorAction SilentlyContinue
        Write-Host "  端口 $port 已停 (PID $($conn.OwningProcess))"
    }
}
# 还没监听的启动中进程，按命令行兜底（只认新家路径）
foreach ($p in @(Get-NewServiceProcs)) {
    Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
    Write-Host "  新家进程已停 (PID $($p.ProcessId))"
}
# 桥接：新旧全停，避免两套桥接同时转发
foreach ($p in @(Get-BridgeProcs)) {
    Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
    Write-Host "  桥接已停 (PID $($p.ProcessId))"
}

if (-not (Wait-PortsFree 8787, 6185 30)) {
    Write-Host "回滚中止：端口未释放，不能起旧家（否则新旧两套会同时跑）。" -ForegroundColor Red
    exit 1
}
$leftBridge = @(Get-NewBridgeProcs)
if ($leftBridge.Count -gt 0) {
    Write-Host "回滚中止：新桥接仍在跑：$((($leftBridge | ForEach-Object { $_.ProcessId }) -join ', '))" -ForegroundColor Red
    exit 1
}

Write-Host "=== 3. 恢复旧家计划任务与启动项 ===" -ForegroundColor Cyan
foreach ($t in 'WhaleGirl Patch Guard', 'WhaleGirl Autostart') {
    try {
        Enable-ScheduledTask -TaskName $t -ErrorAction Stop | Out-Null
        Write-Host "  已启用 $t"
    } catch {
        Write-Host "  启用 $t 失败: $($_.Exception.Message)" -ForegroundColor Yellow
    }
}
$lnk = "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup\WhaleGirl Patch Guard.lnk.disabled"
if (Test-Path $lnk) {
    Rename-Item $lnk 'WhaleGirl Patch Guard.lnk'
    Write-Host "  已恢复启动目录快捷方式"
}

Write-Host "=== 4. 起旧家 ===" -ForegroundColor Cyan
if (Test-Path 'D:\whale-girl\WhaleLauncher.exe') {
    Start-Process 'D:\whale-girl\WhaleLauncher.exe'
    Write-Host "  启动器已拉起（等它把内核和桥接带起来）"
} else {
    Write-Host "  找不到 WhaleLauncher.exe" -ForegroundColor Red
}

Write-Host "=== 5. 验证（等 60 秒后看） ===" -ForegroundColor Cyan
Start-Sleep -Seconds 60
$p8787 = Get-NetTCPConnection -LocalPort 8787 -State Listen -ErrorAction SilentlyContinue
$p6185 = Get-NetTCPConnection -LocalPort 6185 -State Listen -ErrorAction SilentlyContinue
$oldBridge = @(Get-OldBridgeProcs)
$newBridge = @(Get-NewBridgeProcs)
Write-Host "  旧家 8787: $(if ($p8787) { '在跑' } else { '没起' })"
Write-Host "  旧家 6185: $(if ($p6185) { '在跑' } else { '没起' })"
Write-Host "  旧家桥接: $(if ($oldBridge.Count -gt 0) { '在跑' } else { '没起' })"
Write-Host "  新家桥接: $(if ($newBridge.Count -gt 0) { '仍在跑！' } else { '0 个' })"

$failed = $false
if (-not $p8787 -or -not $p6185) { $failed = $true }
if ($oldBridge.Count -eq 0) { $failed = $true }
if ($newBridge.Count -gt 0) { $failed = $true }
foreach ($t in 'WhaleAstrBot Watchdog', 'WhaleAstrBot Autostart') {
    $state = (Get-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue).State
    if ([string]$state -ne 'Disabled') {
        Write-Host "  新家任务 $t 不是 Disabled（当前：$state）" -ForegroundColor Red
        $failed = $true
    }
}
if ($failed) {
    Write-Host "回滚验证未通过：请检查上面标记，别急着放微信消息。" -ForegroundColor Red
    exit 1
}
Write-Host "回滚验证通过：旧家在跑、新桥接 0、新家任务仍 Disabled。"
Write-Host "回滚流程结束。若 8787 没起，手动打开 D:\whale-girl\WhaleLauncher.exe 点「启动」。"
