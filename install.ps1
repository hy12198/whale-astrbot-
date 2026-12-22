# 鲸鲸新家一键部署（换机器 / 重装系统时用）
#
# 前提：
#   - Windows + PowerShell 7（pwsh）
#   - 已安装 Git（默认找 E:\Git\Git\bin\git.exe，或 PATH 里的 git）
#   - 新机器上 D:\whale-girl（旧家桥接 + 表情包图库）必须存在
#
# 用法：
#   pwsh -NoProfile -File D:\whale-astrbot\install.ps1
#
# 它会：
#   1. 检查依赖（python / node / ffmpeg / 旧家）
#   2. 建 venv、装依赖
#   3. 建数据目录
#   4. 注册 5 个计划任务（自启、数据备份、git 备份、watchdog、微信记忆导出）
#   5. 打印下一步该做什么（填 API Key、登录微信）

$ErrorActionPreference = 'Stop'
$root = 'D:\whale-astrbot'

function Step($n, $msg) { Write-Host "`n[$n] $msg" -ForegroundColor Cyan }
function Ok($msg) { Write-Host "    OK  $msg" -ForegroundColor Green }
function Warn($msg) { Write-Host "    警告 $msg" -ForegroundColor Yellow }
function Fail($msg) { Write-Host "    失败 $msg" -ForegroundColor Red }

# ---------- 1. 依赖检查 ----------
Step 1 '检查依赖'

$py = Join-Path $root 'python\python.exe'
if (-not (Test-Path $py)) {
    Fail "找不到 $py"
    Write-Host '    请先安装 Python 3.12 到 D:\whale-astrbot\python（或改本脚本的 $py 路径）'
    exit 1
}
Ok "Python: $(& $py --version)"

$node = Join-Path $root 'runtime\node.exe'
if (Test-Path $node) { Ok "Node: $(& $node --version)" } else { Warn "缺 $node（浏览器工具会不可用）" }

$ffmpeg = Join-Path $root 'runtime\ffmpeg\bin\ffmpeg.exe'
if (Test-Path $ffmpeg) { Ok 'ffmpeg: 就绪' } else { Warn "缺 $ffmpeg（媒体处理会不可用）" }

$oldHome = 'D:\whale-girl'
if (Test-Path $oldHome) { Ok "旧家: $oldHome" } else {
    Fail "找不到旧家 $oldHome"
    Write-Host '    桥接和表情包图库都在旧家，必须存在'
    exit 1
}
$stickers = Join-Path $oldHome 'data\stickers'
if (Test-Path $stickers) { Ok '表情包图库: 就绪' } else { Warn "缺 $stickers" }

# ---------- 2. venv + 依赖 ----------
Step 2 '准备 venv'
$venv = Join-Path $root 'venv'
$venvPy = Join-Path $venv 'Scripts\python.exe'
if (-not (Test-Path $venvPy)) {
    & $py -m venv $venv
    if ($LASTEXITCODE -ne 0) { Fail "venv 创建失败（exit $LASTEXITCODE）"; exit 1 }
    Ok 'venv 已创建'
} else { Ok 'venv 已存在' }

# 2026-12-22 audit-ops（C-54）：仓库根没有 requirements.txt；AstrBot 的依赖在
# AstrBot\requirements.txt，运维/测试依赖在 requirements-ops.txt。少了就装空 venv。
$req = Join-Path $root 'AstrBot\requirements.txt'
if (-not (Test-Path $req)) {
    Fail "找不到 $req，不能装空 venv"
    exit 1
}
& $venvPy -m pip install -q -r $req
if ($LASTEXITCODE -ne 0) { Fail "AstrBot 依赖安装失败（exit $LASTEXITCODE）"; exit 1 }
$opsReq = Join-Path $root 'requirements-ops.txt'
if (-not (Test-Path $opsReq)) {
    Fail "找不到 $opsReq（monitor/verify/测试需要 requests/pytest）"
    exit 1
}
& $venvPy -m pip install -q -r $opsReq
if ($LASTEXITCODE -ne 0) { Fail "运维依赖安装失败（exit $LASTEXITCODE）"; exit 1 }
Ok '依赖已安装'

# ---------- 3. 数据目录 ----------
Step 3 '准备数据目录'
foreach ($d in @('state', 'memory', 'backup\daily', 'runtime\cli-anything')) {
    $p = Join-Path $root $d
    if (-not (Test-Path $p)) { New-Item -ItemType Directory -Path $p -Force | Out-Null }
}
Ok '数据目录就绪'

# ---------- 4. API Key ----------
Step 4 '检查 API Key'
$keyFile = Join-Path $root '.api-key'
if (Test-Path $keyFile) { Ok 'API Key 已存在' } else {
    Warn '缺 .api-key —— 需要在 AstrBot 后台创建 API Key 并写入这个文件'
}

# ---------- 5. 计划任务 ----------
Step 5 '注册计划任务'
$pwshPath = (Get-Command pwsh).Source
$tasks = @(
    @{
        Name = 'WhaleAstrBot Autostart'
        Action = New-ScheduledTaskAction -Execute $pwshPath -Argument '-NoProfile -WindowStyle Hidden -File "D:\whale-astrbot\start-all.ps1"'
        Trigger = New-ScheduledTaskTrigger -AtLogOn
    },
    @{
        Name = 'WhaleAstrBot Backup'
        Action = New-ScheduledTaskAction -Execute $venvPy -Argument 'D:\whale-astrbot\backup.py' -WorkingDirectory $root
        Trigger = New-ScheduledTaskTrigger -Daily -At '22:45'
    },
    @{
        # C-54：全新安装以前只注册上面两个任务，缺 Watchdog / Git Backup / 记忆导出。
        Name = 'WhaleAstrBot Git Backup'
        Action = New-ScheduledTaskAction -Execute $venvPy -Argument 'D:\whale-astrbot\scripts\git_backup.py' -WorkingDirectory $root
        Trigger = New-ScheduledTaskTrigger -Daily -At '03:00'
    },
    @{
        Name = 'WhaleAstrBot Watchdog'
        Action = New-ScheduledTaskAction -Execute 'C:\Windows\System32\wscript.exe' -Argument '//B //Nologo "D:\whale-astrbot\watchdog-hidden.vbs"'
        Trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 2) -RepetitionDuration (New-TimeSpan -Days 365)
    },
    @{
        Name = 'Whale WeChat Memory Export'
        Action = New-ScheduledTaskAction -Execute (Join-Path $venv 'Scripts\pythonw.exe') -Argument 'D:\whale-astrbot\scripts\export_wechat_memory.py' -WorkingDirectory $root
        Trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(2) -RepetitionInterval (New-TimeSpan -Minutes 10)
    }
)
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Highest
$failedTasks = @()
foreach ($t in $tasks) {
    try {
        Register-ScheduledTask -TaskName $t.Name -Action $t.Action -Trigger $t.Trigger -Settings $settings -Principal $principal -Force | Out-Null
        Ok "已注册 $($t.Name)"
    } catch {
        Fail "注册 $($t.Name) 失败: $($_.Exception.Message)"
        $failedTasks += $t.Name
    }
}
if ($failedTasks.Count -gt 0) {
    Fail "计划任务未全部注册：$($failedTasks -join ', ')"
    exit 1
}

# ---------- 6. 下一步 ----------
Step 6 '下一步'
Write-Host @'
    1. 打开 AstrBot 后台（http://localhost:6185）确认模型和人格配置
    2. 在后台创建 API Key，写进 D:\whale-astrbot\.api-key
    3. 登录微信（桥接需要）
    4. 跑一次 pwsh -File D:\whale-astrbot\start-all.ps1
    5. 看 autostart.log 确认四件套都起来了
'@
Ok '安装脚本结束'
