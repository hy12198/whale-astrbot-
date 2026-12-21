# 作息归鲸鲸（C-14 · `set_rhythm`）— 2026-12-19

> 六段：立项 ✅ → 计划 ✅ → 执行 ✅ → 监控 ✅ → 验收进行中 → 总结待
>
> 结论：主人 2026-12-19 17:47 问「系统深醒节奏难道不能由鲸鲸控制吗」，18:16 拍板：把「系统叫你醒」的
> 窗口 / 间隔 / 每天次数 / 兜底 / 今天多醒几次交给她自己改，硬边界写死在代码里，支持单日弹性扩展。
> 窗口上下限按建议做成 **07:00–23:30**（默认值不变，仍是 09:00–22:30）。
> 代码已实现、单测全过、真机 `set_rhythm` 调通；**还差真实深醒里的一次调用 + 下一次系统触发间隔核对**。

## 1 · 立项（为什么）

- 2026-12-18 主人定：①不做主动睡眠 / 关灯开关；②`rest` 除主人消息、她自己的闹钟外彻底静默；
  ③系统 3h / 3 次 / 09:00–22:30 是否可调**待主人确认**（C-14 第③点）。
- 2026-12-19 17:47 主人问「系统深醒节奏难道不能由鲸鲸控制」，第③点变成需求。
- 设计原则：**属于她的节奏参数交给她；防失控的边界留在代码里**。能改的写进 `wake.json.rhythm`，
  不给工具参数、也不进 `rhythm` 的东西就是硬边界。

## 2 · 计划（三层）

| 层 | 内容 | 放哪 |
|---|---|---|
| 她能改 | 窗口起止（最宽 07:00–23:30、至少 6 小时）、两次系统叫醒间隔 1–6h、每天系统叫醒 1–6 次、兜底 6–24h、今天额外 1–3 次（只当天有效，0 取消） | `wake.json.rhythm` |
| 硬边界（代码写死） | 每天总深醒 ≤7（`MAX_DEEP_WAKES_PER_DAY` / `wake.HARD_TOTAL_DEEP_WAKES`）、两次深醒 ≥30 分钟、主人消息永远叫醒、自己的闹钟规则（+6/天、rest 下仍可醒、`set_wake` 会清 rest）、rest 期间系统 / 兜底 / 保底静默 | `wake.py` + `main._pick_wake_trigger` |
| 不动的东西 | 改作息不解除 rest、不动已排队的闹钟；默认值保持原常量（09:00–22:30 / ≥3h / ≤3 次 / 12h 兜底） | — |

`set_rhythm` 参数：`why`、`active_from`、`active_to`、`gap_hours`、`max_per_day`、`fallback_hours`、
`extra_today`（空着 = 不改）。越界数值夹取后回执说明；看不懂的输入直接拒绝、不写盘；什么都没改返回 `empty`。

## 3 · 执行（改了什么）

- `plugins\astrbot_plugin_whale_alive\wake.py`
  - 常量：`RHYTHM_WINDOW_EARLIEST/LATEST`（07:00/23:30）、`RHYTHM_MIN_WINDOW_MIN=360`、
    `RHYTHM_GAP_HOURS=(1,6)`、`RHYTHM_MAX_PER_DAY=(1,6)`、`RHYTHM_FALLBACK_HOURS=(6,24)`、
    `RHYTHM_MAX_EXTRA_TODAY=3`、`HARD_TOTAL_DEEP_WAKES=7`、`DEFAULT_RHYTHM`。
  - `rhythm_of()`：读 `wake.json.rhythm`，缺失/损坏退回默认；窗口夹在 07:00–23:30；起点 ≥ 终点整体退回默认。
  - `today_extra()`：`rhythm.today` 只认当天，过期自动失效，最多 3。
  - `rhythm_summary()`：生成「你现在的作息：…（默认 / MM-DD HH:MM 改过；理由：…）」一行；
    今天有额外次数时写明「今天额外多给 N 次（今天系统叫醒最多 M 次）」。
  - `set_rhythm()`：校验/夹取 → 写 `rhythm`（`activeFrom/activeTo/gapHours/maxPerDay/fallbackHours/updatedAt/madeBy/why`
    + 可选 `today`）→ `items` 追加一条 `kind=rhythm`（`changes`/`clamped`，只留最近 50 条）→ 回执。
- `plugins\astrbot_plugin_whale_alive\main.py`
  - `_pick_wake_trigger()` 顺序：硬上限 7 → 30 分钟间隔 → 自己的闹钟（rest 下也允许）→ rest 静默 →
    `rhythm.fallbackHours` 兜底 → `rhythm` 窗口/间隔/每天次数（+ `today_extra`）。硬边界先判，改参数绕不过去。
  - 新工具 `set_rhythm`（`@filter.llm_tool`），文案写清能改什么、改不了什么；调用写 AstrBot 日志。
  - 三处 prompt 顶部加「你现在的作息」块（深醒决策 918 附近、对话工具循环 1278 附近、对话主 prompt 1473 附近），
    让她每轮都知道当前窗口/间隔/次数/兜底，以及今天有没有额外次数。
- `tests\test_timeline_wake.py`：新增 `RhythmTest` 10 例。

## 4 · 监控（单测 + 真机）

**单测**（2026-12-19 18:28）

- `.\venv\Scripts\python.exe -m pytest tests\test_timeline_wake.py -q` → **40 passed**
- `.\venv\Scripts\python.exe -m pytest tests -q` → **414 passed**
- `RhythmTest` 覆盖：默认值等于原常量；越界夹取并回执；起点 ≥ 终点拒绝；窗口不足 6h 自动扩到 6h；
  只改传进来字段；调度器读新 rhythm（窗口/间隔/次数/今天额外）；`extra_today` 只影响当天且可取消；
  硬边界（总 7 / 30 分钟 / 自定闹钟）改 rhythm 后仍生效；改 rhythm 不解除 rest；深醒与对话 prompt 都显示当前作息。
- 部署：`scripts\sync_plugins.py` 后重启 AstrBot（**18:25:08**，6185 监听 PID **38244**，启动器 PID 46892）。

**真机**（2026-12-19 18:26–18:27，微信）

1. 问她「你现在的深醒作息是什么样的」→ 她按默认答出「9 点到 22:30、约 3 小时一次、一天最多 3 次、12 小时兜底」，
   并能说出当天自己的闹钟；说明注入的「你现在的作息」块她看得到（`state\c14-rhythm-prompt-check.txt`）。
2. 让她把作息改成「窗口 07:00–23:30、间隔 2 小时、每天系统 4 次、今天额外 +1 次」→ 她**真调** `set_rhythm`：
   - AstrBot 日志 `18:27:03.774` 工具参数 `{'why': '…', 'active_from': '07:00', 'active_to': '23:30', 'gap_hours': '2', 'max_per_day': '4', 'extra_today': '1'}`；
   - 回执：「窗口 07:00–23:30，两次系统叫醒至少隔 2 小时，每天系统叫醒最多 4 次，最长 12 小时没醒就兜底叫一次；
     今天额外多给 1 次（今天系统叫醒最多 5 次）。总深醒每天最多 7 次、两次深醒至少隔 30 分钟、主人消息随时叫醒」；
   - `wake.json.rhythm` 落盘（`activeFrom=07:00`、`activeTo=23:30`、`gapHours=2.0`、`maxPerDay=4`、
     `fallbackHours=12.0`、`today={day:2026-12-19, extra:1}`），`items` 追加 `kind=rhythm`；她随后用微信回复了改动结果
     （`state\c14-rhythm-tool-real.txt`、`state\c14-rhythm-log.txt`）。
3. 演练完从 `state\c14-wake-before-tooltest.json` 整份恢复 `wake.json`（rhythm 与那次 `kind=rhythm` 一并消失）；
   再问她作息 → 回到默认（`state\c14-rhythm-after-restore.txt`）。今天 `deepWakes=7` 已满，不再多触发。

## 5 · 验收（进行中）

- ✅ 硬边界未被放开：总深醒 7、30 分钟、主人消息必醒、自定闹钟、rest 都还在原处（单测 `test_hard_boundaries_survive_rhythm_changes` 等）；
- ✅ 她能改：真机一次 `set_rhythm` 写盘 + 回执正确 + `items` 留痕；改完再问能答出新作息；
- ✅ 不新增主动睡眠开关；`rest` 语义没动；
- ✅ `pytest tests` **414 passed**；`plan_audit` 无 ERROR；
- ⏳ **真实深醒里她调一次 `set_rhythm`**（今天 7 次已满，最早明天窗口内触发）；
- ✅ 下一次 **system 触发** 的间隔、窗口、每天次数与 rhythm 对得上：2026-12-21 19:57:22 真实 system 深醒，距上一次深醒（16:57:22，alarm）正好 3h（默认 gapHours=3），在 09:00–22:30 窗口内，`lives` 今日 0→1（<3）、`deepWakes` 3→4（≤7）；本轮工具无 `set_rhythm`；证据 `state\c14-system-wake-20261221.txt`。（仍待：真实深醒里她主动调一次 `set_rhythm`。）

## 6 · 总结（待验收后补）

暂定结论：作息从「系统常量」变成「她写在 `wake.json.rhythm` 的偏好 + 代码里的硬边界」两层；
为什么这样切：主人要的是节奏归她，而不是把上限交出去。证据与待验收项见 `state\c14-acceptance-20261219.json`。
