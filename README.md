# 鲸鲸 · 微信 AI 伴侣（D:\whale-astrbot）

「鲸鲸」= AstrBot 插件 + 微信桥接 + 转述/提醒服务，外加本机 DSH 桌面里的维护会话与自研 DSH 插件。
本目录是**新家**；`D:\whale-girl` 是旧家，只作回滚参考，不要改它。

## 架构（一句话）

微信 ⇄ `bridge\`（读微信库、UIA 发送、表情包/媒体/提醒/主动搭话）⇄ `whale-relay.py`（8787：转述、幂等、提醒、主动搭话、表情包排程）⇄ AstrBot（6185：人设 + 插件注入 + 工具）。
维护会话在 DSH 桌面里跑；DSH 侧的自研插件在 `dsh-plugins\`。

## 目录

| 路径 | 用途 |
|---|---|
| `plugins\` | AstrBot 插件源码（改这里，再同步到 `AstrBot\data\plugins\`） |
| `AstrBot\` | AstrBot 源码 + data（不直接改 `AstrBot\astrbot\` 源码） |
| `bridge\` | 微信桥接（原 `D:\whale-bridge`，旧路径是 junction，兼容用） |
| `whale-relay.py` | 转述 / 提醒 / 主动搭话 / 表情包 / vision 服务（8787） |
| `scripts\` | 维护脚本：`ask_her.py`（验收探针）、`plan_audit.py`、`sync_plugins.py`、`chat_review_*`、`memory_acceptance.py` … |
| `tests\` · `bridge\tests\` | pytest 全量（当前 824 例，随修复增加；根目录一条命令跑齐） |
| `dsh-plugins\` | DSH 插件：`dsh-im-reply-journal`（`@local/whale-dsh-im`，最终答案持久补发）、`whale-compact-brief`（`@local/whale-compact-brief`，换窗简报注入）、`whale-smart-compact`（`@local/whale-smart-compact`，smart-compact 本地 fork：阈值 0.9 / 提醒修复 / 2 次外来摘要保险） |
| `docs\` | 状态表 `工作计划.md`；`参考\` / `输入\` / `交接\` / `历史\` |
| `state\` · `logs\` · `data\` | 运行数据 / 日志（进 .gitignore） |
| `python\` · `venv\` · `runtime\` · `backup\` | 运行时与备份（进 .gitignore） |

## 运行与重启

- 全量开机自启：`start-all.ps1`（登录计划任务；AstrBot 6185 → relay 8787 → 桥接 → monitor）；`watchdog.py` 每 2 分钟兜底。
- 单独启停 AstrBot：`start.ps1` / `stop.ps1`。
- 桥接跑的是 `D:\whale-astrbot\python\python.exe`，**不是 venv**；改 `bridge\` 后重启桥接。
- 改 `plugins\` 后必须跑 `scripts\sync_plugins.py`，再重启 AstrBot（或热重载）。
- 每天 03:00 计划任务自动 git 备份到 GitHub（`git_backup.py`）。
- 不改 `AstrBot\astrbot\` 源码；不改 `python\Lib\site-packages\wechatauto\`（升级/重装即丢）。

## 测试与校验

```powershell
.\venv\Scripts\python.exe -m pytest                        # 全量（tests + bridge/tests；当前 824 例）
.\venv\Scripts\python.exe scripts\plan_audit.py --check    # 计划表校验
.\venv\Scripts\python.exe scripts\ask_her.py "……"          # 验收探针（独立 session，不经过微信）
```

DSH 插件测试：`dsh-plugins\dsh-im-reply-journal` 用 DSH 自带 node 跑 `node --test test/*.test.mjs`（当前 16 passed）；smart-compact fork 由 `pytest tests\test_smart_compact_fork.py -q` 驱动 11 例 Node 单测（无 Node 时 skip），也可直接 `node --test dsh-plugins\whale-smart-compact\test\*.test.mjs`。

## 文档从哪看起

- `AGENTS.md`：项目约定（文档目录、验收探针、换窗纪律、代码与运行）。
- `docs\工作计划.md`：唯一状态表（待做 / 进行中 / 待验收 / 已闭环）；规则与校验见文件头。
- `docs\参考\`：设计、方案、事实底稿；`docs\输入\`：需求源 / 审计（留档）；`docs\交接\`：接手说明；`docs\历史\`：过期资料。
- 验收探针优先 `scripts\ask_her.py`；只有验证发送路径时才用真实微信（一条，且不留「XXX测试」句）。
