# 项目约定（D:\whale-astrbot）

## 文档目录

新文档**不要再堆到 `docs\` 根下**，按这四类放：

| 目录 | 放什么 |
|---|---|
| `docs\参考\` | **提示词**、架构设计、事实底稿、背景资料 |
| `docs\输入\` | 任务书、审计报告（需求源，留档不改） |
| `docs\交接\` | 给下一次被唤醒的 AI/人的接手说明 |
| `docs\历史\` | 过期方案、旧交接，不用天天看 |

- 状态表只有一份：`docs\工作计划.md`；已闭环且过冷却期的进 `docs\计划归档.md`。
- 校验：`.\venv\Scripts\python.exe scripts\plan_audit.py --check`

## 提示词

- 一律放 `docs\参考\提示词-<主题>-<YYYY-MM-DD>.md`。
- 不放进 `docs\` 根目录，也不放进插件目录。
- 写完在 `docs\工作计划.md` 的「5 · 文档地图」里加一行指针。

## 代码与运行

- 桥接（`D:\whale-bridge`）跑的是 `D:\whale-astrbot\python\python.exe`，**不是 venv**——装包别装错。
- 改 `plugins\` 后必须跑 `scripts\sync_plugins.py`，否则不生效。
- 不改 `AstrBot\astrbot\` 源码（升级即丢）；不改 `python\Lib\site-packages\wechatauto\`（重装即丢）。
- 用 powershell使用版本7，不要和命令行打架。