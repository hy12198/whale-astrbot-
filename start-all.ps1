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
$bridge = Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -match 'wechatauto_bridge' }
if ($bridge) {
    Log '桥接已在跑，跳过'
} else {
    Start-Process -FilePath 'D:\whale-girl\runtime\python\python.exe' `
        -ArgumentList '-u', 'examples\wechatauto_bridge.py' -WorkingDirectory 'D:\whale-girl' -WindowStyle Hidden
    Log '桥接已拉起（等它自己连微信）'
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
