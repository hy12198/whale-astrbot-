# whale-relay 只读审计与修复（C-42..C-49）— 2026-12-22

> 来源：2026-12-22 20:1x 子代理 `agent-18` 对 `whale-relay.py` 的只读审计（8 条，按影响排序）。
> 测试：`.\venv\Scripts\python.exe -m pytest tests/test_relay_audit_fixes.py -q`（13 passed）；
> `pytest tests -q` → **495 passed**（基线 482）。
> 状态看 `docs\工作计划.md` 的 C-42..C-49。

## 1 · C-42 表情包分类目录穿越（P1，安全/本地图片外泄）

- **问题**：`plan_sticker` 直接 `STICKER_DIR / category` 后只判 `is_dir()`；`category` 来自模型
  输出的 `[[sticker:…]]`，可写绝对路径或 `..\` 逃出贴纸库，随机把本机任意目录的图片经桥接
  发到微信；`iterdir()` 的 OSError 还会从 `_wechat_reply_payload` 冒出打死 webhook 线程。
- **修法**：只接受贴纸库下**单级**分类名（拒绝 `.`/`..`、`/`、`\`、`:`，且 `Path(name).name
  == name`）；`resolve()` 后必须 `parent == STICKER_DIR.resolve()`；图片逐个 `resolve()` 后必须
  仍在 root 内；`iterdir()`/解析的 OSError 全部捕获按「没有」返回 None。
- **测试**：`test_sticker_category_traversal_is_rejected`（`..\outside`、绝对路径、`../`、`.`、
  混入 `..` 全部 None，合法分类能排程）、`test_sticker_iterdir_oserror_is_swallowed`。

## 2 · C-43 PENDING 全局字典多线程无锁（P1，丢消息/崩溃）

- **问题**：`ThreadingHTTPServer` 多线程同时 `plan_sticker` / `_purge_expired_stickers` /
  `sticker_jobs` / claim / ack，无锁 → `RuntimeError: dictionary changed size during iteration`。
- **修法**：新增 `PENDING_LOCK = threading.RLock()`；`_purge_expired_stickers`、`sticker_jobs`
  （返回 `dict` 副本）、`plan_sticker` 插入、handler 的 claim/ack 全部在锁内；claim 返回副本。
- **测试**：`test_pending_access_is_locked_and_returns_copies`（副本隔离 + 2 plan/2 read 线程压测
  0.3s 无异常）。

## 3 · C-44 reminders.json 读失败被当成空列表并覆盖（P1，数据丢失）

- **问题**：`_load_reminders` 吞掉所有异常返回 `[]`，`_add_reminder` / `_ack_reminder` /
  `_update_reminder` / `_cancel_reminder` 随后无条件 `_save_reminders(items)` → 文件损坏或
  短暂读失败时把全部提醒清空。
- **修法**：新增 `RemindersFileError`；文件**不存在**仍返回 `[]`（兼容首次使用），解析/IO
  失败/内容非列表 → 抛错；所有加载提醒的函数捕获后返回 `{"ok": False, "error":
  "reminders_unreadable"}`（不写回、不改文件）；`GET /api/reminders` 返回 500 + error；
  `/api/reminders` POST 在 `_add_reminder` 失败时回 500 而不是假成功。
- **测试**：`test_corrupt_reminders_file_is_not_overwritten`（坏文件字节不变、add/ack/due 均
  ok False、`_load_reminders` 抛错）、`test_missing_reminders_file_is_still_empty`。

## 4 · C-45 中文提醒 target 不 URL 解码（P1，按内容改/取消失效，生产有实证）

- **问题**：relay 取 `urlparse(self.path).path` 后直接按 `/` 切段，不 `unquote`；capability
  插件把中文 target 编码后放进路径 → `_match_reminder` 拿 `%E6…` 去比对必然失败。生产
  `relay.log` 已有 `取消提醒 %E8%B5%B6%E8%BD%A6：False`、`改提醒 %E5%88%AB%E7%9D%A1%E8%BF：False`。
- **修法**：relay 侧 `parts = [unquote(p) for p in ...]`；插件侧 `_relay` 不再对整条 path 再
  `quote`（避免双重编码），动态 target 改为 `quote(target, safe="")` 放进 URL 段（含 `/`、`?`、
  `&` 的 target 也不拆段）。
- **测试**：`test_unquoted_chinese_target_can_cancel`（`晾衣服` → cancelled）、
  `test_target_with_slash_is_encoded_then_matched`（`8/15 交房租` → cancelled）。

## 5 · C-46 C-11 文本去重排在 C-26 幂等之前（P1，重投被当重复丢首答）

- **问题**：`webhook_wechat` 先查 `_inbound_is_duplicate(chat,text)`，命中立即 200
  `action:ignore`；14 行后才处理 `message_id` 幂等。首个请求登记去重后连接断开/线程异常，桥接
  1 秒后带同一 message_id 重投 → 被判 `duplicate_inbound`，桥接推水位，C-26 首答缓存永不生效。
- **修法**：先算 `idem_key`；**只有没有 `message_id` 时**才走 C-11 文本去重（旧桥接/成对入站
  兜底），带 message_id 的请求一律交给 `_idempotent_call`（等待首轮/复用结果）。
- **测试**：`TestWebhookOrder`：同 message_id 3 秒内重投复用首答（模型只跑一次）；
  无 message_id 的重复文本仍 `duplicate_inbound`。

## 6 · C-47 due 先标 sending 再返回，响应丢失即丢提醒；_json 漏抓 ConnectionAbortedError（P1）

- **问题**：`/api/reminders/due` 先落盘 `status=sending` 再写响应；响应没送到桥接时无人发送，
  3 分钟后被标 `failed` 且不重发。`_json` 只抓 BrokenPipeError/ConnectionResetError，Windows
  写已断连接抛 `ConnectionAbortedError [WinError 10053]`，留完整 traceback。
- **修法**：`_json` 返回 bool、按 `OSError` 兜底；`/api/reminders/due` 写失败时调用新增
  `_requeue_sending_reminders(ids)` 把刚标 sending 的条目改回 `retrying` 并清 `claimedAt`，
  下次 due 还能再发（桥接没收到 → 不会重复）。3 分钟超时的既有语义不变（桥接拿到了但没 ack
  → 可能已发出，不自动重发）。
- **测试**：`test_due_response_lost_requeues_reminders`（`_json` 返回 False → 文件回 retrying、
  下次 due 还能拿到）、`test_json_swallows_connection_aborted`。

## 7 · C-48 本地 HTTP 接口无鉴权（P2，CSRF 最小防护，残余风险记录）

- **问题**：所有写接口（POST /api/reminders、/api/care、/api/vision 等）无 token/签名/来源
  校验；本机网页用 `Content-Type: text/plain` 简单请求即可写提醒、烧模型额度、注入分享素材。
- **本轮修法（最小）**：新增 `_browser_origin()`：请求带 `Origin` 头，或 `Referer` 不是本机
  `127.0.0.1` / `localhost` → 403（GET 与 POST 都拦）。桥接、AstrBot 插件、本机脚本都不带
  Origin，不受影响。
- **残余风险（未修，记录在案）**：没有共享密钥/令牌，本机任意进程仍可直接调用；`<img>` 之类
  不带 Origin/Referer 的 GET 仍可能触发 `/api/reminders/due`（本机浏览器隐私设置下）。彻底
  修法需要给 relay ↔ bridge / 插件加共享 token，并改所有调用方（后续如需要再立项）。
- **测试**：`test_browser_origin_and_referer_rejected`（Origin/外站 Referer → 403；无头请求
  正常 200）。

## 8 · C-49 未匹配 POST 落到通用 {"ok": true}（P2，假成功）

- **问题**：`/api/reminders/<x>/<action>` 只在 `len(parts)>=4` 且 action 精确等于
  update/cancel 时处理；target 含 `/` 被切成多段，或 action 拼错时直接走到 `do_POST` 末尾
  的 `{"ok": true}`，插件只看 `ok` 就报「取消了」。
- **修法**：`do_POST` 末尾改为 404 `{"ok": False, "error": "not_found"}`；`/api/reminders/…`
  具体校验 update/cancel，其他一律 404 `unknown_reminder_route`。已核对桥接
  （`transport/http.py`）与仓库内插件调用到的路径全部是已实现路由，不会误伤。
- **测试**：`test_unknown_post_route_is_404`（`/api/nope` → 404 not_found；`/api/reminders/8/15/cancel`
  → 404 unknown_reminder_route）。

## 9 · 部署与验证

- 2026-12-22 20:36 `scripts\sync_plugins.py`：`astrbot_plugin_capability` 1 个文件（main.py）已同步。
- 2026-12-22 20:37:47 重启 relay（PID 26220；`relay.log` 有「whale-relay 启动，监听 127.0.0.1:8787」）。
- 2026-12-22 20:39:12 重启桥接（PID 22816；`bridge\state\bridge-c34-20261222.log` 有
  `bridge started (mode=full)`、`C-28 连发去抖已启用 debounce_ms=15000`；心跳
  `bridge-heartbeat.json` `listener=true inboxLag=0 outboxPending=0`）。
- 2026-12-22 20:40:09 重启 AstrBot（PID 26872，端口 6185 up 4s，加载新 capability 插件）。
- HTTP 探针（修复生效后）：
  - `POST /api/__probe_unknown` → **404** `{"ok": false, "error": "not_found"}`（C-49）
  - `POST /api/reminders/8/15/cancel` → **404** `{"ok": false, "error": "unknown_reminder_route"}`（C-49）
  - `GET /healthz` 带 `Origin: https://evil.example` → **403** `browser_origin_not_allowed`（C-48）
  - `GET /healthz` 正常 → `{"ok": true, "service": "whale-girl", "pid": 26220}`（relay 新进程）
- 桥接侧（C-34..C-41）与 relay 侧（C-42..C-49）部署后尚无真实业务消息触发自然验证；
  计划表各行状态保持 `待验收`，等自然消息/提醒验证后再闭环。
- 已知未修（审计之外也记录）：C-48 残余本机进程无鉴权风险。
