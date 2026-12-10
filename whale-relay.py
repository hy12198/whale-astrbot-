"""鲸鲸转述服务（whale-relay）

作用：让旧家微信桥接以为自己在跟旧家内核说话，实际把对话转给 AstrBot。

   微信 ←→ 旧家桥接（wechat_db + UIA）
                ↓ POST /webhook/wechat  (127.0.0.1:8787)
           本服务（监听 8787，伪装旧家内核）
                ↓ POST /api/v1/chat      (127.0.0.1:6185, OpenAPI Key)
           AstrBot（人格/插件/记忆）
                ↓ SSE 回复
           本服务 → {action:'reply', reply, bubbles} → 桥接发送

只实现桥接真正会调的那几个接口，其余一律返回安全默认值。
"""

from __future__ import annotations

import json
import os
import random
import re
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import requests

ASTROBOT = "http://127.0.0.1:6185"
KEY_FILE = r"D:\whale-astrbot\.api-key"
LOG_FILE = r"D:\whale-astrbot\relay.log"
PORT = 8787

STICKER_DIR = Path(r"D:\whale-girl\data\stickers")
STICKER_GENERATION = "relay-gen-001"
STICKER_MARK = re.compile(r"\[\[sticker:\s*([^\]]+?)\s*\]\]")
STICKER_STRIP = re.compile(r"\[\[sticker:[^\]]*\]\]")
PENDING: dict[str, dict] = {}

OLD_CFG = r"D:\whale-girl\config.json"

# 视觉：复用 AstrBot 里配好的多模态 provider（手机发图要她看得懂）
VISION_BASE = "https://api.deepseek.com/v1"
VISION_MODEL = "deepseek-flash"
ASTRBOT_CFG = r"D:\whale-astrbot\AstrBot\data\cmd_config.json"
BRIDGE_HB = Path(r"D:\whale-astrbot\bridge-heartbeat.json")


def _vision_key() -> str:
    """从 AstrBot 配置里找支持 image 的 provider 的 key。"""
    try:
        with open(ASTRBOT_CFG, encoding="utf-8-sig") as f:
            cfg = json.load(f)
    except Exception:  # noqa: BLE001
        return ""
    image_ids = {
        p.get("provider_source_id")
        for p in (cfg.get("provider") or [])
        if "image" in (p.get("modalities") or [])
    }
    for src in cfg.get("provider_sources") or []:
        if src.get("id") in image_ids:
            keys = src.get("key") or []
            if keys:
                return str(keys[0])
    return ""
MASTER_WXID = "wxid_c5jpthmgpy6222"
MASTER_NAME = "02"
CARE_STATE = {"lastTs": 0, "day": "", "count": 0}
PENDING_SHARE: dict = {}

# 提醒存储：桥接的 reminder_watch 会轮询 /api/reminders/due，到点发微信
REMINDERS_FILE = Path(r"D:\whale-astrbot\reminders.json")
_reminders_lock = threading.Lock()


def _load_reminders() -> list[dict]:
    try:
        data = json.loads(REMINDERS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:  # noqa: BLE001
        return []


def _save_reminders(items: list[dict]) -> None:
    tmp = REMINDERS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(REMINDERS_FILE)


def _add_reminder(text: str, at_ms: int) -> dict:
    item = {
        "id": f"r_{int(time.time() * 1000)}",
        "text": str(text)[:200],
        "at": int(at_ms),
        "wxid": MASTER_WXID,
        "name": MASTER_NAME,
        "kind": "private",
        "status": "pending",
        "createdAt": int(time.time() * 1000),
    }
    with _reminders_lock:
        items = _load_reminders()
        items.append(item)
        _save_reminders(items)
    return item


def _due_reminders() -> dict:
    """返回到点的提醒 + 下一条的时间（桥接据此准点睡眠）。"""
    now = int(time.time() * 1000)
    with _reminders_lock:
        items = _load_reminders()
        due = []
        next_at = 0
        keep = []
        for it in items:
            status = it.get("status") or "pending"
            at = int(it.get("at") or 0)
            # sending 卡死回收：桥接拿走 3 分钟还没 ack，多半是发失败没回调
            if status == "sending" and now - int(it.get("createdAt") or at) > 3 * 60 * 1000:
                it["status"] = "failed"
                it["error"] = "sending 超时未回执"
                keep.append(it)
                continue
            if status in ("pending", "retrying") and at <= now:
                # 过点不补发：超过 5 分钟才放出来的，标 expired 不发
                if now - at > 5 * 60 * 1000:
                    it["status"] = "expired"
                    keep.append(it)
                    continue
                it["status"] = "sending"
                keep.append(it)
                due.append(it)
            elif status in ("pending", "retrying") and at > now:
                keep.append(it)
                next_at = at if not next_at else min(next_at, at)
            else:
                keep.append(it)
        _save_reminders(keep)
    return {"ok": True, "items": due, "nextDueAt": next_at}


def _ack_reminder(rid: str, ok: bool, error: str = "") -> dict:
    with _reminders_lock:
        items = _load_reminders()
        for it in items:
            if it.get("id") == rid:
                it["ackedAt"] = int(time.time() * 1000)
                attempts = int(it.get("attempts") or 0) + 1
                it["attempts"] = attempts
                if ok:
                    it["status"] = "done"
                elif attempts >= 3:
                    # 重试 3 次还不行就放弃，别再无限重试
                    it["status"] = "failed"
                    it["error"] = f"{error}（已重试 {attempts} 次，放弃）"
                else:
                    it["status"] = "retrying"
                    if error:
                        it["error"] = str(error)[:200]
                    # 失败的重试时间：5 分钟后
                    if it.get("at"):
                        it["at"] = int(time.time() * 1000) + 5 * 60 * 1000
                break
        _save_reminders(items)
    return {"ok": True}


def _care_cfg() -> dict:
    """主动搭话策略：优先读她自己维护的 care_policy.json，退回旧家 config。"""
    policy = Path(r"D:\whale-astrbot\care_policy.json")
    if policy.exists():
        try:
            data = json.loads(policy.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("windows"), list):
                return data
        except Exception:  # noqa: BLE001
            log("care_policy.json 损坏，退回默认策略")
    try:
        with open(OLD_CFG, encoding="utf-8-sig") as f:
            cfg = json.load(f)
        care = cfg.get("care") or {}
        if not isinstance(care, dict):
            care = {}
        return care
    except Exception:  # noqa: BLE001
        return {}


def _parse_window(raw: str) -> tuple[int, int] | None:
    m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*[-~到]\s*(\d{1,2}):(\d{2})\s*$", str(raw or ""))
    if not m:
        return None
    sh, sm, eh, em = (int(x) for x in m.groups())
    # 非法时间要拦住：25:00 这种会让窗口判断变成永远为真
    if sh > 23 or eh > 23 or sm > 59 or em > 59:
        return None
    return sh * 60 + sm, eh * 60 + em


def _in_windows(minutes: int, windows: list[tuple[int, int]]) -> bool:
    for start, end in windows:
        if start <= end:
            if start <= minutes <= end:
                return True
        else:  # 跨零点
            if minutes >= start or minutes <= end:
                return True
    return False


def _care_due(last_ms: int, sent_today: int) -> dict:
    care = _care_cfg()
    if not care.get("enabled", True):
        return {"due": False, "reason": "disabled"}
    windows = [
        w
        for w in (_parse_window(x) for x in (care.get("windows") or ["09:00-23:00"]))
        if w
    ] or [(9 * 60, 23 * 60)]
    now = time.localtime()
    minutes = now.tm_hour * 60 + now.tm_min
    if not _in_windows(minutes, windows):
        return {"due": False, "reason": "out_of_window"}
    every = int(care.get("everyMinutes") or 45) * 60 * 1000
    if last_ms and time.time() * 1000 - last_ms < every:
        return {"due": False, "reason": "too_soon"}
    max_per_day = int(care.get("maxPerDay") or 1)
    if sent_today >= max_per_day:
        return {"due": False, "reason": "daily_cap"}
    if not care.get("onlyMaster", True):
        return {"due": False, "reason": "no_target"}
    return {
        "due": True,
        "reason": "ok",
        "target": {
            "wxid": MASTER_WXID,
            "name": MASTER_NAME,
            "kind": "private",
        },
    }

with open(KEY_FILE, encoding="utf-8") as f:
    API_KEY = f.read().strip()

_lock = threading.Lock()

# 按会话加锁：同一会话串行（保证顺序），不同会话并行——
# 全局锁会让一条 111 秒的回复把后面所有消息堵死。
_session_locks: dict[str, threading.Lock] = {}
_session_locks_guard = threading.Lock()


def _session_lock(session_id: str) -> threading.Lock:
    with _session_locks_guard:
        lock = _session_locks.get(session_id)
        if lock is None:
            lock = threading.Lock()
            _session_locks[session_id] = lock
        return lock


def log(msg: str) -> None:
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def ask_astrobot(text: str, username: str, session_id: str) -> str:
    """调用 AstrBot OpenAPI，把 SSE 里的 plain 段拼成完整回复。

    AstrBot 偶发断连（10054）会让这条消息彻底丢掉。实测同一句话
    连续两次都失败的概率不低，所以重试 3 次、间隔递增（2s/4s）。
    """
    last_exc = None
    delays = [2, 4]
    for attempt in range(3):
        try:
            return _ask_once(text, username, session_id)
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            log(
                f"转述失败（第 {attempt + 1}/3 次）：{str(exc)[:100]}"
            )
            if attempt < len(delays):
                time.sleep(delays[attempt])
    raise last_exc  # type: ignore[misc]


def _ask_once(text: str, username: str, session_id: str) -> str:
    body = {
        "username": username,
        "session_id": session_id,
        "message": text,
        "enable_streaming": True,
    }
    headers = {"Authorization": f"Bearer {API_KEY}", "Content-Type": "application/json"}
    started = time.time()
    reply_parts: list[str] = []
    complete = False  # AstrBot 正常结束会发 type=complete；没收到就是半截
    with requests.post(
        f"{ASTROBOT}/api/v1/chat",
        headers=headers,
        json=body,
        stream=True,
        timeout=(10, 180),
    ) as resp:
        if resp.status_code != 200:
            raise RuntimeError(f"astrobot http {resp.status_code}: {resp.text[:200]}")
        for raw in resp.iter_lines(decode_unicode=True):
            if not raw:
                continue
            if not raw.startswith("data:"):
                continue
            payload = raw[5:].strip()
            if not payload:
                continue
            try:
                event = json.loads(payload)
            except json.JSONDecodeError:
                continue
            etype = event.get("type")
            chain_type = event.get("chain_type")
            # AstrBot 的 reasoning / tool 流也用 type=plain 发，只靠 chain_type 区分。
            # 不过滤会把模型的思考过程直接发到微信里。
            if etype == "plain" and chain_type not in (
                "reasoning",
                "tool_call",
                "tool_call_result",
            ):
                data = event.get("data")
                if isinstance(data, str):
                    reply_parts.append(data)
            elif etype == "complete":
                complete = True
            elif etype == "error":
                log(f"astrobot error event: {str(event)[:300]}")
    joined = "".join(reply_parts).strip()
    # 没收到 complete 说明流被中途掐断——直接返回就是「说半截」。
    # 抛出去让 ask_astrobot 重试一次；重试还断就宁可不回，也别发半句。
    if not complete:
        raise RuntimeError(
            f"stream truncated (no complete event), got {len(joined)} chars"
        )
    log(f"转述完成 {len(joined)} 字，耗时 {time.time() - started:.1f}s")
    return joined


def plan_sticker(category: str, chat: str, chat_username: str) -> dict | None:
    """按模型给的分类挑一张图，登记成待发任务（桥接会来 claim）。"""
    category = (category or "").strip()
    if not category:
        return None
    d = STICKER_DIR / category
    if not d.is_dir():
        log(f"表情包分类不存在：{category!r}")
        return None
    files = [
        p
        for p in d.iterdir()
        if p.is_file() and p.suffix.lower() in (".jpg", ".jpeg", ".png", ".gif", ".webp")
    ]
    if not files:
        log(f"表情包分类没有图：{category!r}")
        return None
    path = str(random.choice(files))
    job_id = str(uuid.uuid4())
    PENDING[job_id] = {
        "id": job_id,
        "generation": STICKER_GENERATION,
        "path": path,
        "chat": chat,
        "chatUsername": chat_username,
        "status": "sending",
    }
    log(f"表情包排程：{category} → {Path(path).name}")
    return {
        "id": job_id,
        "generation": STICKER_GENERATION,
        "chatUsername": chat_username,
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "WhaleRelay/0.1"

    # ---------- 基础工具 ----------
    def _json(self, obj: dict, status: int = 200) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        try:
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _body(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                return {}
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:  # noqa: BLE001
            return {}

    def log_message(self, fmt: str, *args) -> None:  # 静默默认访问日志
        return

    # ---------- 桥接心跳（判断它是不是真活着） ----------
    def bridge_heartbeat(self) -> None:
        """记录桥接心跳。

        以前只回 ok、什么都不存：桥接心跳成功时不写日志，所以「日志不动」
        既可能是空闲也可能是卡死，看门狗只能瞎猜。现在把它的自报状态存下来
        （尤其 listener —— 监听线程是否还活着），看门狗读这个文件判断。
        """
        body = self._body()
        snapshot = {
            "at": int(time.time() * 1000),
            "listener": body.get("listener"),
            "uia": body.get("uia"),
            "ffmpeg": body.get("ffmpeg"),
            "account_ok": body.get("account_ok"),
            "window": body.get("window"),
        }
        try:
            BRIDGE_HB.write_text(
                json.dumps(snapshot, ensure_ascii=False), encoding="utf-8"
            )
        except OSError:
            pass
        return self._json({"ok": True})

    # ---------- 视觉（桥接发图片/表情包来识别） ----------
    def api_vision(self) -> None:
        """把图交给多模态模型描述。

        以前这里是空壳、永远返回空串，所以你把表情包发给她，她永远
        「识别失败」。现在真的去问模型。失败仍返回空串（桥接会当没识别出来）。
        """
        body = self._body()
        img = str(body.get("image") or "")
        prompt = str(body.get("prompt") or "描述这张图，中文，简短。")
        mime = str(body.get("mime") or "image/png")
        if not img:
            return self._json({"ok": True, "text": ""})
        key = _vision_key()
        if not key:
            log("vision 跳过：没找到可用的多模态 API Key")
            return self._json({"ok": True, "text": ""})
        try:
            resp = requests.post(
                VISION_BASE + "/chat/completions",
                headers={
                    "Authorization": f"Bearer {key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": VISION_MODEL,
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": prompt},
                                {
                                    "type": "image_url",
                                    "image_url": {"url": f"data:{mime};base64,{img}"},
                                },
                            ],
                        }
                    ],
                    "max_tokens": 400,
                },
                timeout=90,
            )
            data = resp.json()
            text = str(data["choices"][0]["message"]["content"] or "").strip()
            log(f"vision 完成：{len(text)} 字")
            return self._json({"ok": True, "text": text})
        except Exception as exc:  # noqa: BLE001
            log(f"vision 失败：{type(exc).__name__} {str(exc)[:120]}")
            return self._json({"ok": True, "text": ""})

    # ---------- 路由 ----------
    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path == "/healthz":
            # 桥接的 wait_for_server 要求 service == "whale-girl"，这里必须保持一致
            return self._json(
                {"ok": True, "up": True, "service": "whale-girl", "pid": os.getpid()}
            )
        if path == "/api/reminders/due":
            return self._json(_due_reminders())
        if path == "/api/care/due":
            qs = parse_qs(urlparse(self.path).query)
            try:
                last_ms = int((qs.get("last") or ["0"])[0] or 0)
            except ValueError:
                last_ms = 0
            try:
                sent = int((qs.get("sentToday") or ["0"])[0] or 0)
            except ValueError:
                sent = 0
            return self._json(_care_due(last_ms, sent))
        if path == "/api/care":
            chat = (parse_qs(urlparse(self.path).query).get("chat") or [""])[0]
            # 有分享素材就优先用它，否则走普通搭话
            share = PENDING_SHARE.get("videos") or []
            if share:
                titles = "；".join(str(v)[:36] for v in share[:4])
                prompt = (
                    "（这是你主动发起的对话，不是对方先说话。）你刚在 B 站刷到这些："
                    f"{titles}。挑一个你最想说的，用一两句自然的话分享给主人，"
                    "带一点你自己的判断或吐槽，别像报菜名，别解释你为什么发消息。"
                )
            else:
                prompt = (
                    "（这是你主动发起的对话，不是对方先说话。）你现在没什么特别的事，"
                    "想找主人说句话。用一两句自然的话开头，别问「在吗」，别解释自己为什么发消息。"
                )
            try:
                text = ask_astrobot(prompt, MASTER_WXID, f"care:{int(time.time())}")
            except Exception as exc:  # noqa: BLE001
                log(f"主动搭话生成失败: {exc}")
                return self._json({"ok": False, "error": str(exc)[:200]})
            text = STICKER_STRIP.sub("", text or "").strip()
            if share:
                PENDING_SHARE.pop("videos", None)
                log(f"主动分享生成 {len(text)} 字（素材 {len(share)} 条）")
            else:
                log(f"主动搭话生成 {len(text)} 字")
            return self._json({"ok": True, "text": text})
        if path == "/api/stickers/gate":
            qs = parse_qs(urlparse(self.path).query)
            job_id = (qs.get("id") or [""])[0]
            jobs = [j for j in PENDING.values() if j["status"] == "sending"]
            if job_id:
                jobs = [j for j in jobs if j["id"] == job_id]
            return self._json(
                {
                    "ok": True,
                    "enabled": True,
                    "generation": STICKER_GENERATION,
                    "jobs": jobs,
                }
            )
        if path == "/api/stickers/pending":
            return self._json({"ok": True, "items": []})
        if path.startswith("/api/moments/"):
            return self._json({"ok": False, "error": "moments_disabled"})
        return self._json({"ok": True})

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path == "/webhook/wechat":
            return self.webhook_wechat()

        # 桥接会用到的内核接口：全部给安全默认值
        if path == "/api/bridge/heartbeat":
            return self.bridge_heartbeat()
        if path == "/api/wechat/send-permission":
            return self._json({"ok": True, "allowed": True})
        if path == "/api/wechat/contacts/sync":
            return self._json({"ok": True, "saved": 0})
        if path == "/api/share/pending":
            body = self._body()
            videos = body.get("videos") or []
            if isinstance(videos, list) and videos:
                PENDING_SHARE["videos"] = [str(v)[:80] for v in videos[:5]]
                log(f"收到分享素材 {len(PENDING_SHARE['videos'])} 条")
            return self._json({"ok": True})
        if path == "/api/care/sent":
            body = self._body()
            now = time.time()
            today = time.strftime("%Y-%m-%d")
            if CARE_STATE.get("day") != today:
                CARE_STATE["day"] = today
                CARE_STATE["count"] = 0
            CARE_STATE["lastTs"] = now
            CARE_STATE["count"] += 1
            log(f"主动搭话已发 → {body.get('name')}（今日第 {CARE_STATE['count']} 次）")
            return self._json({"ok": True})
        if path == "/api/reminders/ack":
            body = self._body()
            return self._json(
                _ack_reminder(
                    str(body.get("id") or ""),
                    bool(body.get("ok")),
                    str(body.get("error") or ""),
                )
            )
        if path == "/api/reminders":
            body = self._body()
            text = str(body.get("text") or "").strip()
            if not text:
                return self._json({"ok": False, "error": "text required"}, 400)
            at_ms = int(body.get("at") or 0)
            if not at_ms:
                minutes = float(body.get("minutes") or 0)
                if minutes <= 0:
                    return self._json(
                        {"ok": False, "error": "at or minutes required"}, 400
                    )
                at_ms = int(time.time() * 1000) + int(minutes * 60 * 1000)
            item = _add_reminder(text, at_ms)
            log(f"新提醒：{text[:40]}（{time.strftime('%H:%M', time.localtime(at_ms / 1000))}）")
            return self._json({"ok": True, "item": item})
        if path == "/api/stickers/claim":
            body = self._body()
            job = PENDING.get(str(body.get("id") or ""))
            if not job:
                return self._json({"ok": False, "error": "job not found"}, 404)
            log(f"表情包领取：{Path(job['path']).name}")
            return self._json({"ok": True, "item": job})
        if path == "/api/stickers/ack":
            body = self._body()
            job = PENDING.pop(str(body.get("id") or ""), None)
            log(f"表情包结果：{body.get('status')} {body.get('error') or ''}")
            return self._json({"ok": True})
        if path == "/api/stickers/cancel":
            return self._json({"ok": True})
        if path == "/api/vision":
            return self.api_vision()
        if path.startswith("/api/moments/"):
            return self._json({"ok": False, "error": "moments_disabled"})
        return self._json({"ok": True})

    def webhook_wechat(self) -> None:
        body = self._body()
        text = str(body.get("text") or "").strip()
        chat_id = str(body.get("chat_id") or "").strip()
        user_id = str(body.get("user_id") or "").strip()
        chat_type = str(body.get("chat_type") or "private")
        nickname = str(body.get("nickname") or "").strip()

        if not text:
            return self._json({"ok": True, "action": "ignore", "reason": "no_text"})

        # 只做单聊：群聊不接（群里的陌生人边界、@ 唤醒、多人群发言都不在范围内）
        if chat_type != "private":
            log(f"忽略 [{chat_type}] 消息（只处理单聊）")
            return self._json(
                {"ok": True, "action": "ignore", "reason": "group_not_supported"}
            )

        log(f"收到 [{chat_type}] {nickname or user_id} → {text[:80]}")
        username = user_id or "wechat_unknown"
        session_id = f"wechat:{chat_type}:{chat_id or user_id}"

        with _session_lock(session_id):  # 只锁同一会话，不再全局串行
            try:
                reply = ask_astrobot(text, username, session_id)
            except Exception as exc:  # noqa: BLE001
                log(f"转述失败: {exc}")
                # 静默丢弃最伤：你只会看到「她不回」。宁可发一句系统提示，
                # 让你知道是卡住了、可以再说一遍，而不是以为她不理你。
                return self._json(
                    {
                        "ok": True,
                        "action": "reply",
                        "reply": "（刚才卡了一下，你再说一遍？）",
                        "bubbles": ["（刚才卡了一下，你再说一遍？）"],
                        "reason": "relay_error",
                        "error": str(exc)[:200],
                    }
                )

        # 解析模型写的 [[sticker:分类]]，从正文里剥干净
        match = STICKER_MARK.search(reply or "")
        category = match.group(1).strip() if match else ""
        reply = STICKER_STRIP.sub("", reply or "").strip()
        sticker = plan_sticker(category, chat_id, user_id) if category else None

        if not reply and not sticker:
            return self._json({"ok": True, "action": "ignore", "reason": "empty_reply"})

        payload = {
            "ok": True,
            "action": "reply",
            "reply": reply or "……",
            "bubbles": [reply] if reply else [],
            "mention": "",
            "reason": "relayed",
        }
        if sticker:
            payload["sticker"] = sticker
            if not reply:
                payload["stickerOnly"] = True
        return self._json(payload)


def main() -> None:
    log(f"whale-relay 启动，监听 127.0.0.1:{PORT} → {ASTROBOT}")
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    server.daemon_threads = True
    server.serve_forever()


if __name__ == "__main__":
    main()
