# whale_alive / whale_diary 只读审计与修复 — 2026-12-23

> 来源：两个只读子代理审计（2026-12-23 00:0x）：
> `audit-alive`（whale_alive，5 条）、`audit-diary`（whale_diary，4 条）。
> 审计全程只读，未改文件/未发消息/未动运行态；下列修复由本会话落地。
> 计划表：C-56（alive 5 条）、C-57（diary 4 条）。

## 1. whale_alive（C-56，5 条，全部已修）

| # | 问题 | 修法 | 测试 |
|---|---|---|---|
| 1 | `set_wake` / `set_rhythm` 两个 LLM 工具不校验发送者，陌生人能让她 rest 或改作息 | 新增 `_is_owner_event(event)`，工具入口按 `get_sender_id() == MASTER_WXID` 拒绝；自主深醒的 `AgentWakeupEvent` 会拷贝主人 sender（`source_event`），仍可调用 | `test_alive_llm_tools_require_master` |
| 2 | rest 只阻断深醒调度，relay 主动搭话（care）仍会发；与「不想醒时彻底静默」不符 | relay 新增 `_is_resting()` 读 `AstrBot\data\plugins\astrbot_plugin_whale_alive\data\wake.json` 的 `rest`，`_care_due()` 在 enabled 后返回 `{"due": false, "reason": "rest"}`；`wake.set_wake("不想醒")` 的说明补「主动搭话也会停」 | `test_rest_silences_care`；活体探针见 §4 |
| 3 | 手动 `/alive` 不写 `lastLiveAt`，30 分钟硬间隔只对主循环生效，可能紧接再触发一次深醒 | 深醒成功完成 `_live_inner` 后由 `_live()` 统一写 `lastLiveAt`，`/alive` 与主循环都走同一条 | `test_live_skips_alarm_while_busy_and_marks_last_live` |
| 4 | 到点闹钟在 `_live` 前就被 `consume_alarm` 取走；`_running` 为真或 `_live_inner` 抛异常时这只钟永久丢失 | `_loop` 不再提前 consume；`_live()` 先过 `_running` / 每日上限 / 30 分钟硬间隔，真正开始时才 consume；`_live_inner` 抛异常或被取消时用新增的 `wake.restore_alarm()` 写回 pending；`consume_alarm` 现在把 `madeAt` 一并返回 | `test_live_restores_alarm_when_inner_fails`、`test_restore_alarm_puts_consumed_item_back` |
| 5 | `_is_repeat` 按单字集合重叠 ≥2，两个不同任务共享「今天/的」就被判重复，白白消耗一次深醒 | 改为关键词二元组集合，至少 3 个重叠（≈4 个连续字）；完全相同前缀仍判重复 | `test_common_two_chars_are_not_repeat`、原有 RepeatTopicTest 全过 |

说明：闹钟仍受 `_pick_wake_trigger` 本身的每日 / 30 分钟硬边界约束；本次修的是「已经通过触发选择、但因并发/异常没跑成却被消费」的丢失窗口。live 的 `/alive` 未真跑（会消耗一次深醒额度），以单测为准。

## 2. whale_diary（C-57，4 条，全部已修）

| # | 问题 | 状态 / 修法 | 测试 |
|---|---|---|---|
| 1 | 日记只在 21:30–23:30 生成，错过窗口永不回填；12-19 有素材但无日记 | **已修并 live**：`_write_diary(day=None)` 支持历史日期；仅 `is_today` 才 `_save_mood`，并传入 `_note_wake_wish(record=is_today)`（历史只剥离不写 inbox）；新增 `_backfill_missing_diaries()`（启动补最近 7 天、仅最早已有日记之后、无记录且有素材的日；12-20 无素材跳过）；`/diary YYYY-MM-DD` 支持指定日期；`DIARY_ARCHIVE` 常量。00:58:50 活体补出 2026-12-19（364 字，素材 1967） | `test_write_historical_day_skips_mood_and_wake_wish`、`test_write_today_still_records_wake_wish_and_mood`、`test_backfill_recent_missing_days_only`、`test_backfill_skips_new_install`、`test_diary_command_accepts_explicit_date` |
| 2 | C-52 过滤口径不统一：`LIKE '%wxid%'` 把 care/ask/probe/测试会话当主人；`record_turn` 只挡 sender、`build_timeline` 的「有人来找你」完全不过滤 | **已修**：新增 `_is_owner_session()` 与 `OWNER_SESSION_COND`（只认精确 `wechat:private:<主人wxid>` 与 `migrated:<主人wxid>`）。`record_turn` 只记主人的私聊会话；`inject_diary` 的高分记忆、`build_timeline` 的 came、`_companion_gap`、`_latest_source_ms`、`_recent_words`、`/diary list` 全部改用同一精确判定。12-22 的 3 条 care 内部提示现在不再进「你心里记着的事」 | `test_owner_session_predicate_is_precise`、`test_record_turn_ignores_care_and_group_sessions`、`test_diary_injection_filters_internal_sessions`、`test_care_session_is_not_someone_came`、`test_care_session_is_not_owner_came`、`test_care_row_does_not_trigger_diary_rewrite` |
| 3 | 日记重写只看 `memory_units` + 草稿 mtime，忽略 B 站、心愿、共享、情绪；无对话/无草稿日不会写 | **大半已修**：`_latest_source_ms` 纳入 `BILI_STATE` / `WANTS_FILE` / `SHARE_STATE` / `EMOTION_FILE` 的 mtime，因此仅 B 站或晚到情绪也能触发重写；`TIMELINE_DIR` 故意未计入（每 30 分钟都会变，会反复触发日记重写） | `test_bili_state_mtime_counts_on_no_chat_day`、`test_care_row_does_not_trigger_diary_rewrite` |
| 4 | 主人门禁只验 sender 不验私聊；主人在群里发言仍会注入整块私人日记 / 群消息写入 memory | **已修**：`_is_group_event()` 检查 `unified_msg_origin` 的 `GroupMessage`；`inject_diary` 与 `/diary` 在群聊直接返回/不注入；`record_turn` 的精确 owner-session 检查也同时挡掉群聊记录 | `test_inject_diary_skips_group_chat`、`test_diary_command_rejected_in_group`、`test_record_turn_ignores_care_and_group_sessions` |

边界（诚实记录）：
- 历史 `memory_units` 里的 care/ask/测试行 **没有删除**；本次只保证它们不再被当作主人会话读取/注入。旧日记（如 12-13）已经写下的探针内容也没有回改。是否清理历史数据需主人另行拍板。
- 9 条旧 `weixin_personal_kpem` 平台的 owner 对话不在「精确主人私聊」判定内（12-10 的旧平台消息）；当前主通道是 webchat，旧平台消息不会被新规则计入。这是有意从严。
- 无对话/无草稿、只有 timeline 更新的日子仍不会触发重写（见 #3 注释）。
- 12-19 已在 00:58 启动回填；只有最早已有日记之后 7 天内的缺失日会自动补，更早的缺失日不会自动补（可用 `/diary YYYY-MM-DD` 手动指定）。

## 3. 测试与变更

- 新增/修改测试 20 例（`test_audit3.py`、`test_whale_alive.py`、`test_timeline_wake.py`、`test_relay.py`、`test_whale_diary_h1.py`）。
- 全量 `.\venv\Scripts\python.exe -m pytest -q`：**794 passed**（原 774，新增 20；35.40s）。
- 计划表 `plan_audit.py --check`：0 ERROR，1 WARN（主表已闭环 61 > 未闭环 32）；PLAN 207 行（正文 164）/ 100 条 / 冷却 7。
- 改动的运行文件：
  - `plugins\astrbot_plugin_whale_alive\main.py`
  - `plugins\astrbot_plugin_whale_alive\wake.py`
  - `whale-relay.py`
  - `plugins\astrbot_plugin_whale_diary\main.py`
- 插件同步：`sync_plugins.py` 四次（`state\sync-backups\20261223-003233`、`20261223-003708`、`20261223-004325`、`20261223-005838`）；前三次中前两次含功能代码并已重启加载，第三次只修正 diary 文件里的 C-57 注释标号，第四次含回填功能代码并已重启加载。
- 服务重启：relay + AstrBot（00:32:54）；AstrBot 00:37:08 补 `_latest_source_ms` 源文件 mtime 再重启；AstrBot 00:58:38 为回填功能再重启（00:58:44 加载插件）；relay 未再动，PID 27792；当前 AstrBot 父/子 PID 28460/24852，监听 6185。

## 4. 活体验证

- **relay rest 分支**：把 `wake.json` 的 `rest` 临时改为 `true`，`GET http://127.0.0.1:8787/api/care/due?last=0&sentToday=0` 返回
  `{"due": false, "reason": "rest"}`；随后按原始字节还原，`rest` 回到 `false`。测试用的临时改动已完成还原。
- **AstrBot 加载**：`astrbot.log` 00:37:14 显示 `Loading plugin astrbot_plugin_whale_alive ...` 与 `Loading plugin astrbot_plugin_whale_diary ...`，两者都完成加载；00:32–00:39 段无 ERROR/Traceback。00:58:44 再次加载两插件，回填与启动过程无 ERROR/Traceback。
- **diary 过滤**：对运行中 `memory.db` 只读查询（12-22）：owner 精确条件命中的 top5 只有 3 条真实主人对话，3 条 care 内部提示不再命中；care 行仍存在但被过滤。
- **启动回填**：AstrBot 00:58:44 加载后，`astrbot.log` 00:58:50 记录
  `2026-12-19 日记 364 字（素材 1967 字）`、`2026-12-20 没有任何素材，不硬写`、
  `启动回填缺失日记：2026-12-19`；`diary_entries` 已有 2026-12-19 行，
  `D:\DeepSeekHarness\memory\日记\2026-12-19.md` 已生成（1084B）。
- **全量验收复跑**：`verify-all.py` 11/11 PASS（2026-12-23 01:10）；4 次探测问话从长期记忆清理 **0 条**（C-57 的 owner-session 过滤使 `v_*` 探测会话不再写入 `memory_units`），人物卡/时间/星汐问题仍正常回答；输出 `state\c57-verify-all-20261223.txt`。
- **批次回归（C-59..C-61 之后）**：2026-12-23 01:47 复跑 `verify-all.py`，11/11 PASS；4 次探测问话清理 **0 条**；`sync_plugins.py --check` 26 个插件全部一致；输出 `state\c59-c61-verify-all-20261223.txt`。
- 仍未 live 验证：陌生人调用 set_wake/set_rhythm（需非主人真机对话，单测覆盖）、闹钟异常写回（单测覆盖）、群聊注入（当前无群会话）、`/diary YYYY-MM-DD` 真机命令（单测覆盖）。

## 5. 回滚 / 维护

- 回滚代码：从 git 取回改动前的四个文件；用 `sync_plugins.py` 同步回运行目录并重启 AstrBot，重启 relay。
- 同步备份：`state\sync-backups\20261223-003233\`（alive 2 文件 + diary 1 文件）、`20261223-003708\`（diary 1 文件）、`20261223-004325\`（diary 注释）、`20261223-005838\`（diary 回填）。这些备份保留运行时 `data/` 不覆盖。
- 历史 diary/memory 数据未清理；如需清理，另开一项，先备份 `memory.db` 与已生成日记。

## 6. 附：whale_evolve 同源过滤（C-58）

`whale_evolve` 的 `_recent_lines()` 是 `/evolve weekly|monthly` 和 `_conflicts` 的唯一对话素材来源。C-57 审计后复查同源查询发现它只按 `at` 读 `memory_units`，care/ask/probe/测试会话也会被标成「主人：」。2026-12-23 01:xx 加与 C-57 相同的精确 owner 私聊条件（`wechat:private:<主人wxid>` 或 `migrated:<主人wxid>`），owner 行不变，内部会话被排除。

- 活体只读：最近 7 天 226 行中 owner 203、非 owner 23；`_recent_lines(7,40)` 取的最近 40 条里 33 条 owner、7 条内部会话（6 care + 1 ask）会被旧版误当主人。
- 测试：`tests\test_evolve_schedule.py::test_recent_lines_only_counts_owner_private_sessions`；全量 `pytest -q` **795 passed**（原 794，新增 1）。
- 部署：sync 备份 `state\sync-backups\20261223-012318`；AstrBot 01:23 重启，`astrbot.log` 01:23:24 加载 whale_evolve，无 ERROR。
- 边界：历史周记/月记文件不重写；只有下一次生成会用新过滤。live 未手工触发 `/evolve weekly|monthly`。

## 7. 附：其余 memory_units 读者同源过滤（C-59）

C-57/C-58 之后继续扫所有 `memory_units` 读取点，还剩 4 处：

- `whale_alive._memory_hits()`：深醒工具「翻记忆」；旧 SQL 只按 `user_msg LIKE ... OR reply LIKE ...`，care/ask/probe/测试行会被搜出来。
- `whale_alive._owner_spoke_within()`：主动分享前查「主人最近 30 分钟说过话没有」；内部行会让它误判主人刚说过话，从而压下主动分享。
- `whale_self._material()`：自省素材里的「今天的高分记忆」；内部行会进入自我反思。
- `whale_dashboard._build()`：面板「记忆单元：N 条」；内部行会抬高计数。

均加上与 C-57 相同的精确 owner 私聊条件。活体只读：7 天 226 行 owner 203/非 owner 23；`total>=6` 的 7 天行 102/84（18 条内部）；当日暂无新行。测试 `test_alive_memory_queries_filter_owner_sessions`、`test_whale_self_material_filters_internal_sessions`、`test_dashboard_memory_count_filters_internal_sessions`；全量 `pytest -q` **798 passed**（原 795，新增 3）。sync 备份 `state\sync-backups\20261223-013112`；AstrBot 01:31 重启加载 whale_alive/whale_self/whale_dashboard，无 ERROR/Traceback。边界：历史内部行未删除；`scripts\build_entities.py` 建的实体表仍从全量 `memory_units` 构建，未在本轮改（另开后续）。

## 8. 附：实体表构建源过滤与重建（C-60）

C-59 继续搜 `memory_units` 的离线读取点，发现 `scripts\build_entities.py` 的 `build()` 扫全量 705 行（owner 462/非 owner 243）来建 `entities`/`relations`；care/ask/probe/测试行会抬高 known 实体 mentions/最近日期，甚至成为关系证据。旧实体表还停在 12-13，增量重跑不会清掉旧关系。

- 修复：加与 C-57 相同的精确 owner 私聊条件；新增 `--rebuild`（清空 entities/relations 后重算）；`--dry-run` 也只数 owner 行。
- 测试：`tests\test_build_entities.py::test_build_entities_owner_only_and_rebuild`；全量 `pytest -q` **799 passed**（原 798，新增 1）。
- live 重建：备份 `backup\pre-entities-20261223-013424`；重建前 entities 02/鲸鲸/deepseek = 237/243/4（last_seen 12-13），重建后 185/287/3（last_seen 12-22），relations 3 条且证据单元 0 条非 owner；`find_entities("大肥鱼")` → ['鲸鲸']；`memory.db` `pragma integrity_check` = ok。
- 未重启 AstrBot（脚本离线；星汐每次检索读库，新表立即生效）。raw `memory_units` 历史内部行仍未删除，本次只清派生表。

## 9. 附：日记检索与向量表过滤（C-61）

C-60 之后继续扫 `memory_vectors`/`build_embeddings.py`，发现：

- `whale_diary._search_keyword` 只按 `at` 扫全量 `memory_units`；
- `_vector_hits` 读全量 `memory_vectors` 后按 id 取行，没有 owner 过滤；活体 `memory_vectors` 425 条中有 210 条属非 owner unit（另有 3 条 orphan）；
- `build_embeddings.py` 扫全量 705 行，继续给内部行建向量。

修复：关键词查询加 owner 条件；向量查询 JOIN `memory_units` 加 owner 条件，最终取行也加 owner 条件；`build_embeddings.py` 只取 owner 行，新增 `--prune` 只删非 owner/孤儿向量。

- 测试：`test_diary_keyword_search_filters_owner_sessions`、`test_diary_vector_search_filters_owner_sessions`、`test_build_embeddings.py::test_owner_rows_and_prune_vectors`；`tests\test_embeddings_dryrun.py` 的 fixture 补 `session` 列（owner 行）以匹配新过滤；全量 `pytest -q` **802 passed**（原 799，新增 3）。
- live `--prune`：425 → 212 条；清 213 条（非 owner/孤儿）；备份 `backup\pre-vectors-20261223-014139`；`memory_vectors` 现 212 条，JOIN 非 owner=0；`integrity_check` ok。已有的 owner 向量未动；仍有约 250 条 owner 行缺向量，补算需调用 embedding API，本次未执行。
- 部署：sync 备份 `state\sync-backups\20261223-014154`；AstrBot 01:42 加载 whale_diary，无 ERROR/Traceback。
- 边界：当前本文件内没有 `_search`/`_search_keyword`/`_vector_hits` 的调用点（保留为检索 helper，已修过滤）；raw `memory_units` 历史内部行未删。

## 10. 附：whale_alive 私聊状态隔离（C-62）

C-59/C-61 的 owner 过滤之后继续查状态污染，发现 `whale_alive.on_llm_request`：

- 在 sender 校验之前就更新 `state.lastUmo`，陌生人/群聊/验收探针都能改它；`_maybe_share` 会往 `lastUmo` 主动发消息，可能发去群或探针。
- 主人身份的群聊消息仍会写私聊草稿、注入私人草稿/时间线/取舍，并把群会话记为 `_last_master_event`（自主深醒的工具循环上下文）。
- 活体实锤：每次 verify-all 后 `state.lastUmo` 都变成 `...!v_meme_<ts>`；修前是 `v_meme_1797961530`，第一次修复后一次 verify-all 又变成 `v_meme_1797962001`。

修复：sender 先校验；群聊直接早退（不注入/不写/不记）；只有精确 owner 私聊会话才更新 `lastUmo`、记录 `_last_master_event` 和写主人草稿；**主人身份的非私聊会话仍保留内容注入**（供 verify-all/ask_her 核对内容），但不再改持久私聊状态。新增 `_is_owner_private_umo` 和 `_is_group_event`。

- 测试：`test_alive_group_and_stranger_events_do_not_touch_owner_state`、`test_alive_owner_private_event_updates_state_and_injects`、`test_alive_probe_master_session_gets_injection_but_not_owner_state`；`test_timeline_wake.py` 的测试事件改成真实 owner UMO。全量 `pytest -q` **805 passed**（原 802，新增 3）。
- live：sync 备份 `20261223-015242`、`20261223-015621`；state 备份 `state\whale-alive-state-pre-c62-20261223.json`、`whale-alive-state-pre-c62b-20261223.json`；AstrBot 01:52:55 / 01:56:33 加载 whale_alive，无 ERROR/Traceback。
- live verify-all：复跑 11/11 PASS（清理 0）；修后 `lastUmo` 保持 owner 私聊，不再变成 `v_meme_*`。第一次修后验证曾出现 10/11（「02」子串检查偶发不中），复跑通过。
- 待验收：真实群聊/陌生人消息，以及主动分享的下一次实际发送路径；其他插件的群聊内容注入（如 whale_memory 等）未在本轮统一处理，可另开 C-63。
