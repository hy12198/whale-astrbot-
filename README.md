# 鲸鲸新家 · AstrBot 部署（Phase 0）

> 独立目录，**不碰旧家 `D:\whale-girl`**。
> 旧家保留为回滚源，任何阶段验收不过就停这里、起旧家。

## 目录

```
D:\whale-astrbot\
├─ python\            独立 Python 3.12.10（不污染系统、不碰旧家 runtime）
├─ venv\              AstrBot 专用虚拟环境
├─ AstrBot\           源码 + data\（配置、插件、数据库都在这里）
│   └─ data\plugins\astrbot_plugin_phase0_probe\   探针插件
├─ probe.png          发图测试用
├─ start.ps1          启动
└─ stop.ps1           停止
```

## 启动

```powershell
pwsh -File D:\whale-astrbot\start.ps1
```

WebUI 默认 <http://localhost:6185>（首次启动会生成 `AstrBot\data\cmd_config.json`）。

## 停止

```powershell
pwsh -File D:\whale-astrbot\stop.ps1
```

## Phase 0 验收（三项全过才进 Phase 1）

| # | 实验 | 操作 | 通过标准 |
|---|---|---|---|
| 1 | system 注入 | 随便发一条消息 | 回复末尾出现 `[PHASE0-SYSTEM-OK]` |
| 2 | 发本地图片 | 发 `/phase0img` | 微信/WebChat 收到 `probe.png` |
| 3 | 定时主动消息 | 发 `/phase0cron` | 30 秒后收到 `[PHASE0-CRON-OK]` |

> 命令 `/phase0` 可确认插件是否加载。
> 日志在 `AstrBot\data\logs\`（或控制台输出）。

## 回滚

停掉本目录的进程即可，`D:\whale-girl` 不受任何影响。
