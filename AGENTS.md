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

## 验收探针

- 凡是要问她一句话的验收，默认走 `.\venv\Scripts\python.exe scripts\ask_her.py "……"`（独立 session，不经过微信；跑完自动删这几次问话的记忆）。
- 只有真机验证发送路径时才走真实微信；一条就够，别在真实聊天里留「XXX测试」这类探针句（C-29）。

## 上下文换窗（dsh-smart-compact）

- 本机 smart-compact 已换成本地 fork `@local/whale-smart-compact`（`dsh-plugins\whale-smart-compact`；上游 npm 行 `disabled: true`）：`thresholdRatio=0.9`，但受 256k 回答预留限制，实际强制换窗线 = `min(0.9×1,048,576, 792,576−8192)=784,384`（≈74.8% 窗口）；到线自动无损换窗，不做 LLM 摘要，旧内容用 `ctx_history` 回查。
- 提醒已修到 DSH 0.2.x：fork 的 `system-prompt/assemble` 监听把 BRIEFING / 25·50·75% / grace / wall 追加进 `PromptPresentation.sections`；静态 `@local/whale-compact-brief` 仍留作中文兜底（会与 fork 的英文简报重复一次）。
- 外来摘要保险：自上次换窗起累计 2 次非本插件（摘要无 `[smart-compact rollover]` 标记）的 `compaction/summary` → 下一次 pre-step 强制一次无损换窗，trigger 记 `foreign-insurance`。
- 自己仍要执行：
  - 每个任务收尾、每有结论、以及换窗前，写 `ctx_notes`（目标、已定决策、下一步、细节在哪）。
  - 新窗口开工前先 `ctx_notes list/read`；看到锚点带 ⚠️ STALE 时先 `ctx_history` 核对，不要把旧笔记当现状。
  - 长任务开始前、话题切换时，先写笔记再调 `new_context`（零模型调用换窗）。
  - 长任务前看一眼 `get_context_remaining`。
- 锚点的 `Task:` / `Last action:` 是机械推导（本会话取到了会话标题和工具输出首行），别当任务说明用。

## DSH 插件操作

- 不要在回合进行中禁用/启用或重载 `@xmanrui/dsh-im` / `@local/whale-dsh-im`（以及其它 IM 通道插件）：疑似会把在飞回合的最终答案弄丢（C-33，2026-12-22 19:15 装演练行时重载，19:18 最终答案没进 journal）。这类操作放到回合结束后做；改完等下次 DSH 重启再验证。
- 改 DSH profile 的插件/配置优先走 `plugin_manager`；直接改 `cordis.patch.yml` 的内容要留 `.bak-*` 备份并做 YAML 解析校验。

## 代码与运行

- 桥接代码已并入本仓库 `bridge\`（旧路径 `D:\whale-bridge` 是 junction，兼容保留）；桥接进程跑的是 `D:\whale-astrbot\python\python.exe`，**不是 venv**——装包别装错。
- 测试：根目录 `.\venv\Scripts\python.exe -m pytest` 一条命令跑全量（`tests` + `bridge/tests`；当前 827 例，会随修复增加）；根 `pytest.ini` + `conftest.py` 防止误收 `python/`、解决 `bridge` 包名冲突。单跑 `pytest tests` / `pytest bridge/tests` 也可。
- 改 `plugins\` 后必须跑 `scripts\sync_plugins.py`，否则不生效。
- 不改 `AstrBot\astrbot\` 源码（升级即丢）；不改 `python\Lib\site-packages\wechatauto\`（重装即丢）。
- 用 powershell使用版本7，不要和命令行打架。