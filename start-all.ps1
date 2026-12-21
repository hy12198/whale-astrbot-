# 开机/登录后启动鲸鲸新家三件套（按依赖顺序）
# AstrBot(6185) → relay(8787) → 桥接 → monitor
# 由计划任务 "WhaleAstrBot Autostart" 在用户登录时触发。

$ErrorActionPreference = 'Continue'
$log = 'D:\whale-astrbot\autostart.log'
function Log($msg) {
    $line = "[{0}] {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $msg
    $line | Out-File -FilePath $log -Append -Encoding utf8
}

function PortUp($port) {
    $c = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
    return [bool]$c
}

function WaitPort($port, $seconds) {
    for ($i = 0; $i -lt $seconds; $i++) {
        if (PortUp $port) { return $true }
        Start-Sleep -Seconds 1
    }
    return $false
}

Log '=== 鲸鲸新家启动开始 ==='

# 路径体检（缺失只记日志，不阻断）
& 'D:\whale-astrbot\venv\Scripts\python.exe' 'D:\whale-astrbot\check-paths.py' 2>&1 |
    ForEach-Object { Log "paths: $_" }

# 等网络和桌面就绪（登录后网络可能要几秒）
Start-Sleep -Seconds 10

# 1. AstrBot
if (PortUp 6185) {
    Log 'AstrBot 已在跑，跳过'
} else {
    Start-Process -FilePath 'D:\whale-astrbot\venv\Scripts\python.exe' `
        -ArgumentList 'main.py' -WorkingDirectory 'D:\whale-astrbot\AstrBot' -WindowStyle Hidden
    if (WaitPort 6185 90) { Log 'AstrBot 已启动' } else { Log 'AstrBot 启动失败/超时' }
}

# 2. relay
if (PortUp 8787) {
    Log 'relay 已在跑，跳过'
} else {
    Start-Process -FilePath 'D:\whale-astrbot\venv\Scripts\python.exe' `
        -ArgumentList 'whale-relay.py' -WorkingDirectory 'D:\whale-astrbot' -WindowStyle Hidden
    if (WaitPort 8787 30) { Log 'relay 已启动' } else { Log 'relay 启动失败/超时' }
}

# 3. 桥接（需要微信已登录；没登录会自己报错退出）
# 2026-12-18 C-11：桌面启动器与开机自启共用本脚本。以前这里只认旧家
# wechatauto_bridge，并拉起旧家桥接；watchdog 拉的是新家 -m bridge，于是
# 两套桥接同时在跑，同一条微信消息被转发两遍。统一只认新家桥接；
# 若发现旧家桥接残留，先停掉它，不能再多起一份。
# G-2（2026-12-21）：桥接代码已并入 D:\whale-astrbot\bridge 仓库；D:\whale-bridge 留作兼容 junction。
$bridge = Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -match '-m\s+bridge' -and $_.CommandLine -match 'D:\\whale-(astrbot\\bridge|bridge)' }
$oldBridge = Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -match 'wechatauto_bridge' }
if ($oldBridge) {
    foreach ($p in $oldBridge) {
        try { Stop-Process -Id $p.ProcessId -Force -ErrorAction Stop; Log "已停旧家桥接 PID $($p.ProcessId)" } catch { Log "停旧家桥接失败 PID $($p.ProcessId)：$($_.Exception.Message)" }
    }
}
if ($bridge) {
    Log '桥接已在跑，跳过'
} else {
    Start-Process -FilePath 'D:\whale-astrbot\python\python.exe' `
        -ArgumentList '-m', 'bridge', '--config', 'D:\whale-astrbot\bridge\config.toml', '--mode', 'full' `
        -WorkingDirectory 'D:\whale-astrbot\bridge' -WindowStyle Hidden
    Log '新家桥接已拉起（等它自己连微信）'
}

# 4. monitor（72h 压测）
$mon = Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -match 'monitor\.py' }
if ($mon) {
    Log 'monitor 已在跑，跳过'
} else {
    Start-Process -FilePath 'D:\whale-astrbot\venv\Scripts\python.exe' `
        -ArgumentList 'monitor.py' -WorkingDirectory 'D:\whale-astrbot' -WindowStyle Hidden
    Log 'monitor 已拉起'
}

Log '=== 鲸鲸新家启动结束 ==='
