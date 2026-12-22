# whale-smart-compact（本地 fork）

上游：`dsh-smart-compact@0.6.3`（`C:\Users\Administrator\.dsh\profiles\desktop\node_modules\dsh-smart-compact`）。
本地包名：`@local/whale-smart-compact`；profile row id：`whale-smart-compact`。
上游 `dsh-smart-compact` 行由 profile patch 置 `disabled: true`，同一时间只允许一个
compaction 引擎占据单槽。

## 与上游的差异（2026-12-22，C-55）

1. **提醒注入适配 DSH 0.2.x**（`lib/reminder.js::appendTo`）
   - 上游把简报 / 25·50·75% / grace / wall 文本追加到 `assembled.system` / `assembled.developer`；
     DSH 0.2.2 的 `system-prompt/assemble` waterfall 传的是 `PromptPresentation`
     （`{ sections, contexts, variables }`），两者都不存在，提醒全部静默丢失。
   - fork 改为向 `assembled.sections` 追加 `{ name: 'dsh-smart-compact:reminder', text, interpolate: false }`，
     原 section 顺序不变、不修改输入对象；旧字段路径保留为 fallback。
2. **外来压缩兜底**（`lib/foreign-insurance.js` + `lib/rollover.js`）
   - 统计本插件未署名的 `compaction/summary`（即官方 / 宿主 LLM 摘要压缩）。
   - 自上次换窗以来累计 **2 次** → 下一次 `agent/pre-step` 强制走 pending 换窗路径，
     零模型调用、整窗归档；`lastRolloverTrigger` 记为 `foreign-insurance`。
   - 每次成功换窗清零计数（`noteRollover()`）；会话恢复时的历史摘要作为基线，不算新账。
   - 仍保留 `functioning.foreignCompactions` 观测；命中保险时条目带 `insuranceArmed: true`。
3. **元数据 / 依赖解析**：包名 / row id 改为本地 fork；`cordis.patch.yml` 默认配置
   `thresholdRatio: 0.9`、`minAddedTokens: 100000`（profile patch 也会显式写一遍）。
   `@deepseek-ai/schemastery` 从 `dependencies` 挪到 `peerDependencies`：profile 里用
   pnpm `link:` 安装的包不会把 dependencies 装进 link 源目录，而 DSH 0.2 的 linked 路由
   只按 peer 名去 host/profile 解析；host 自带 schemastery 3.19.0（上游要求 ^3.18.1）。
4. 未改上游的引擎算法、摘要模板、notes/history/工具、client 资源；只删除了 `.map` 文件。

## 配置

profile 的 `cordis.patch.yml`：

```yaml
- id: dsh-smart-compact
  name: dsh-smart-compact
  disabled: true
- id: whale-smart-compact
  name: '@local/whale-smart-compact'
  config:
    enabled: true
    auto: true
    thresholdRatio: 0.9
    minAddedTokens: 100000
```

`thresholdRatio=0.9` 只是上限；本机 deepseek-account/deepseek-flash 的
`completionReserve=256000`，usable wall = 792,576，实际强制换窗线 =
`min(0.9×1,048,576, 792,576−8192) = 784,384`（约 74.8% 窗口）。

## 升级上游时

1. 把新版 `node_modules/dsh-smart-compact` 的 `lib/`（去掉 `.map`）拷进来。
2. 按上面的差异重新打补丁（提醒 `appendTo`、`foreign-insurance` 接入、package.json peer 调整）；
   `test/` 与 `docs/FORK.md` 保留。
3. 跑 `tests/test_smart_compact_fork.py`；重启 DSH 后在 `engine-state.json` 看
   `version` 与 `thresholdRatio`，并确认日志无 `reminder could not find a system/developer field`
   且新 `system/message` 含 `[dsh-smart-compact]` 文本。

## 测试

- Node 单测：`dsh-plugins/whale-smart-compact/test/reminder.test.mjs`（简报/分级/grace/wall
  以 `PromptPresentation` 形态到达）、`test/foreign-insurance.test.mjs`（2 次才触发）。
- Python 入口：`.\venv\Scripts\python.exe -m pytest tests\test_smart_compact_fork.py -q`
  （优先用 `DSH_NODE_EXECUTABLE` 的 Electron Node 模式；无 Node 时 skip）。
