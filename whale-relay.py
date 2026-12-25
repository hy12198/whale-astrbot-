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
import sys
import threading
import time
import uuid
import asyncio
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import requests

# C-73 追加：主动搭话/主动分享正文过第二路小嘴门禁。语音插件不在时保持旧行为。
_VOICE_PLUGIN_DIR = Path(__file__).resolve().parent / "plugins" / "astrbot_plugin_voice_fastpath"
_VOICE_IMPORT_ERROR = ""
try:
    if str(_VOICE_PLUGIN_DIR) not in sys.path:
        sys.path.insert(0, str(_VOICE_PLUGIN_DIR))
    import voice_care as _voice_care
    import voice_share as _voice_share
except Exception as exc:  # noqa: BLE001
    _voice_care = None
    _voice_share = None
    _VOICE_IMPORT_ERROR = f"{type(exc).__name__}: {exc}"

# C-16（2026-12-18）：stdout 在 DEVNULL/GBK 环境下无法 print emoji（🐟），
# 以前 log() 里的 print 直接抛 UnicodeEncodeError，把 webhook 线程打死，
# 桥接收到 RemoteDisconnected 并重试到过期。先重设输出编码，再兜 print。
for _stream in (sys.stdout, sys.stderr):
    try:
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

ASTROBOT = "http://127.0.0.1:6185"
KEY_FILE = r"D:\whale-astrbot\.api-key"
LOG_FILE = r"D:\whale-astrbot\relay.log"
# C-56：她说「不想醒」时，主动搭话也要停（rest 在 whale_alive 的 wake.json 里）
WAKE_FILE = Path(
    r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_whale_alive\data\wake.json"
)
PORT = 8787

# 表情包目录：走新家（whale_sticker 的 33 个分类），不再读旧家 data/stickers。
# 旧家断掉之后这一行就是"表情包还能不能发"的开关。
STICKER_DIR = Path(
    r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_whale_sticker\data\stickers"
)
STICKER_GENERATION = "relay-gen-001"
STICKER_EXTS = (".jpg", ".jpeg", ".png", ".gif", ".webp")
STICKER_MARK = re.compile(r"\[\[sticker:\s*([^\]]+?)\s*\]\]")
STICKER_STRIP = re.compile(r"\[\[sticker:[^\]]*\]\]")
STICKER_JOB_TTL_SECONDS = 600  # C-19：10 分钟没人来领的任务直接过期（防旧任务一直堆在 gate）
PENDING: dict[str, dict] = {}
# C-43：ThreadingHTTPServer 多线程会同时 plan/purge/gate/claim/ack，PENDING 必须加锁
PENDING_LOCK = threading.RLock()

# C-11（2026-12-19）：双桥接的兜底。停旧桥接后正常只会各来一条，但万一又起了
# 成对入站（同 chat、同文本、前后相差不到 1 秒），AstrBot 会连答两遍。
# 这里按「同 chat + 同文本」秒级去重，只拦重复的（3 秒内）。
INBOUND_DEDUPE_TTL_S = 3.0
_INBOUND_SEEN: dict[tuple[str, str], float] = {}
_INBOUND_LOCK = threading.Lock()


def _inbound_is_duplicate(chat_key: str, text: str, now: float | None = None) -> bool:
    now = time.time() if now is None else now
    key = (chat_key, text)
    with _INBOUND_LOCK:
        if len(_INBOUND_SEEN) > 500:
            for k, ts in list(_INBOUND_SEEN.items()):
                if now - ts > INBOUND_DEDUPE_TTL_S:
                    _INBOUND_SEEN.pop(k, None)
        prev = _INBOUND_SEEN.get(key)
        _INBOUND_SEEN[key] = now
        return prev is not None and now - prev <= INBOUND_DEDUPE_TTL_S


# C-26（2026-12-22）：bridge→relay 读超时（180s）后会用同一条消息 id 重投。
# 同一 chat+message_id 只能跑一轮模型：第一次处理完把结果留在这里，
# 重投直接复用（正在跑就等它跑完）。笔记同时落盘，relay 重启后也能补。
IDEM_TTL_S = 30 * 60
IDEM_MAX = 200
IDEM_WAIT_S = 35 * 60
IDEM_FILE = Path(r"D:\whale-astrbot\state\relay-replies.json")
_IDEM_LOCK = threading.Lock()
_IDEM_DONE: "OrderedDict[str, dict]" = OrderedDict()
_IDEM_INFLIGHT: dict[str, threading.Event] = {}
_IDEM_LOADED = False


class _StillProcessing(Exception):
    """首轮还在跑且等太久；webhook 回 503 让桥接下次再取，不推进水位。"""


def _idem_purge_locked(now: float | None = None) -> None:
    now = time.time() if now is None else now
    stale = [
        k
        for k, entry in _IDEM_DONE.items()
        if now - float(entry.get("at") or 0) > IDEM_TTL_S
    ]
    for k in stale:
        _IDEM_DONE.pop(k, None)
    while len(_IDEM_DONE) > IDEM_MAX:
        _IDEM_DONE.popitem(last=False)


def _idem_load_locked() -> None:
    global _IDEM_LOADED
    if _IDEM_LOADED:
        return
    _IDEM_LOADED = True
    try:
        raw = json.loads(IDEM_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    if isinstance(raw, dict):
        for key, entry in raw.items():
            if not isinstance(entry, dict):
                continue
            payload = entry.get("payload")
            if not isinstance(payload, dict) or payload.get("sticker"):
                # 表情包任务（PENDING）只活在内存里，不落盘，免得重启后指向空任务
                continue
            _IDEM_DONE[str(key)] = {
                "payload": payload,
                "at": float(entry.get("at") or 0),
            }
    _idem_purge_locked()


def _idem_save_locked() -> None:
    try:
        IDEM_FILE.parent.mkdir(parents=True, exist_ok=True)
        data = {
            k: v
            for k, v in _IDEM_DONE.items()
            if not v.get("payload", {}).get("sticker")
        }
        tmp = IDEM_FILE.with_suffix(IDEM_FILE.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(IDEM_FILE)
    except OSError as exc:
        log(f"幂等缓存落盘失败: {exc}")


def _idempotent_call(key: str, compute):
    """同一 key 只跑一次 compute；重投等待并复用第一次的 payload。"""
    with _IDEM_LOCK:
        _idem_load_locked()
        _idem_purge_locked()
        entry = _IDEM_DONE.get(key)
        if entry is not None:
            log(f"重复投递复用首次回复：{key[:100]}")
            return entry["payload"]
        event = _IDEM_INFLIGHT.get(key)
        owner = event is None
        if owner:
            event = threading.Event()
            _IDEM_INFLIGHT[key] = event
    if owner:
        try:
            payload = compute()
        except BaseException:
            with _IDEM_LOCK:
                _IDEM_INFLIGHT.pop(key, None)
            event.set()
            raise
        if not isinstance(payload, dict):
            payload = {"ok": False, "error": "compute must return dict"}
        with _IDEM_LOCK:
            _IDEM_DONE[key] = {"payload": payload, "at": time.time()}
            _IDEM_DONE.move_to_end(key)
            _idem_purge_locked()
            _idem_save_locked()
            _IDEM_INFLIGHT.pop(key, None)
        event.set()
        return payload
    event.wait(timeout=IDEM_WAIT_S)
    with _IDEM_LOCK:
        _idem_load_locked()
        _idem_purge_locked()
        entry = _IDEM_DONE.get(key)
        if entry is not None:
            log(f"重投等待到首次回复：{key[:100]}")
            return entry["payload"]
        if key in _IDEM_INFLIGHT:
            raise _StillProcessing(key)
    # 第一轮异常退出（没有缓存）：由这次重投自己来跑
    return _idempotent_call(key, compute)


OLD_CFG = r"D:\whale-girl\config.json"

# 视觉：复用 AstrBot 里配好的多模态 provider（手机发图要她看得懂）
# 不写死模型——2026-12-13 写死 deepseek-flash 导致「图片请求成功但 content 空」，
# 现在由 `_vision_resolve()` 按配置里的 image 模态挑。
ASTRBOT_CFG = r"D:\whale-astrbot\AstrBot\data\cmd_config.json"
BRIDGE_HB = Path(r"D:\whale-astrbot\bridge-heartbeat.json")


def _vision_resolve() -> tuple[str, str, str]:
    """从 AstrBot 配置里解出 (base_url, model, key)。

    2026-12-13：以前 VISION_BASE/VISION_MODEL 写死成 deepseek-flash，而它根本没有
    视觉能力（图片被忽略、content 返回空串），主人发图她只能回「没识别出来」。
    现在严格按配置来：只有 `modalities` 里声明了 image 的 provider 才用；
    配了真多模态（doubao-vision / qwen-vl / gpt-4o 之类）就自动生效，不用改代码。
    """
    try:
        cfg = json.loads(Path(ASTRBOT_CFG).read_text(encoding="utf-8-sig"))
    except Exception:  # noqa: BLE001
        return "", "", ""
    sources = {s.get("id"): s for s in (cfg.get("provider_sources") or [])}
    for p in cfg.get("provider") or []:
        if p.get("enable") is False:
            continue
        if "image" not in (p.get("modalities") or []):
            continue
        src = sources.get(p.get("provider_source_id")) or {}
        keys = src.get("key") or []
        base = str(src.get("api_base") or "").rstrip("/")
        model = str(p.get("model") or "")
        if keys and base and model:
            return base, model, str(keys[0])
    return "", "", ""


def _vision_key() -> str:
    """兼容旧调用：只要 key。"""
    return _vision_resolve()[2]
MASTER_WXID = "wxid_c5jpthmgpy6222"
MASTER_NAME = "02"
CARE_STATE = {"lastTs": 0, "day": "", "count": 0, "blockedUntil": 0.0}
PENDING_SHARE: dict = {}
BILI_SHARE_FILE = Path(r"D:\whale-astrbot\state\bili-share-queue.json")
BILI_SHARE_LOCK = threading.RLock()
BILI_SHARE_CAP = 8


def _bili_share_load() -> dict:
    """B站主动分享队列；和 care 的每天 3 次分开算。"""
    day = time.strftime("%Y-%m-%d")
    data = {}
    try:
        raw = json.loads(BILI_SHARE_FILE.read_text(encoding="utf-8-sig"))
        if isinstance(raw, dict):
            data = raw
    except Exception:
        data = {}
    if data.get("day") != day:
        data["day"] = day
        data["sent"] = []
    if not isinstance(data.get("queue"), list):
        data["queue"] = []
    if not isinstance(data.get("sent"), list):
        data["sent"] = []
    return data


def _bili_share_save(data: dict) -> None:
    try:
        BILI_SHARE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = BILI_SHARE_FILE.with_name(BILI_SHARE_FILE.name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, BILI_SHARE_FILE)
    except Exception as exc:  # noqa: BLE001
        log(f"B站分享队列保存失败: {exc}")


def _bili_share_remaining(data: dict) -> int:
    return max(0, BILI_SHARE_CAP - len(data.get("sent") or []) - len(data.get("queue") or []))

# 提醒存储：桥接的 reminder_watch 会轮询 /api/reminders/due，到点发微信
REMINDERS_FILE = Path(r"D:\whale-astrbot\reminders.json")
_reminders_lock = threading.Lock()


class _RemindersTxn:
    """读-改-写 reminders.json 的事务：线程锁 + 跨进程文件锁。

    2026-12-14：relay（8787）和 capability 插件（6185）是两个进程，都会写
    这个文件。以前只有 threading.Lock，跨进程等于没锁——「添加」和「注入时
    回写 notifiedFailed」会互相覆盖。加锁是给新功能（改/删）铺路，也是修旧账。
    """

    def __enter__(self) -> "_RemindersTxn":
        _reminders_lock.acquire()
        try:
            import msvcrt

            self._fh = open(REMINDERS_FILE.with_suffix(".lock"), "a+")
            for _ in range(100):
                try:
                    msvcrt.locking(self._fh.fileno(), msvcrt.LK_NBLCK, 1)
                    return self
                except OSError:
                    time.sleep(0.02)
            raise TimeoutError("reminders 文件锁超时")
        except Exception:
            # Q-4：拿锁超时/打开失败时，句柄也要关掉（__exit__ 不会被调用）
            fh = getattr(self, "_fh", None)
            if fh is not None:
                try:
                    fh.close()
                except OSError:
                    pass
            _reminders_lock.release()
            raise

    def __exit__(self, *_a) -> None:
        try:
            import msvcrt

            msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
        except Exception:  # noqa: BLE001
            pass
        try:
            self._fh.close()
        except Exception:  # noqa: BLE001
            pass
        _reminders_lock.release()


def reminders_txn() -> _RemindersTxn:
    return _RemindersTxn()


class RemindersFileError(RuntimeError):
    """reminders.json 读不出来（损坏/IO 错误）。

    C-44：以前这里把所有异常都吞成 []，随后的 `_add_reminder`/`_ack_reminder`
    无条件 `_save_reminders(items)` → 把历史/待发提醒全部清空。文件损坏或短暂
    读失败时必须报错拒写，不能当成「没有提醒」。
    """


def _load_reminders() -> list[dict]:
    try:
        raw = REMINDERS_FILE.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise RemindersFileError(f"reminders.json 读取失败: {exc}") from exc
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise RemindersFileError(f"reminders.json 损坏: {exc}") from exc
    if not isinstance(data, list):
        raise RemindersFileError("reminders.json 内容不是列表")
    return data


def _reminders_unreadable(exc: Exception) -> dict:
    log(f"提醒文件不可读，拒绝读写以免清空提醒: {exc}")
    return {"ok": False, "error": "reminders_unreadable"}


def _save_reminders(items: list[dict]) -> None:
    tmp = REMINDERS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(REMINDERS_FILE)


def _match_reminder(items: list[dict], key: str) -> dict | None:
    """先按 id 精确匹配，再按内容模糊匹配（她记不住 r_1797… 这种 id）。"""
    key = str(key or "").strip()
    if not key:
        return None
    for it in items:
        if str(it.get("id")) == key:
            return it
    hits = [it for it in items if key in str(it.get("text") or "")]
    return hits[0] if len(hits) == 1 else None


# Q-2（2026-12-14）：改期/取消的状态口径必须一致。
# 「还没发出去」的能改、能撤：pending（待发）和 retrying（发失败等重试）。
# sending/done/failed/expired 都是已经发生过的事，不许改写（done→cancelled 是在伪造历史）。
MODIFIABLE_STATUSES = ("pending", "retrying")


def _update_reminder(key: str, body: dict) -> dict:
    with reminders_txn():
        try:
            items = _load_reminders()
        except RemindersFileError as exc:
            return _reminders_unreadable(exc)
        target = _match_reminder(items, key)
        if target is None:
            return {"ok": False, "error": "没找到唯一的提醒（id 不对，或内容匹配到多条）"}
        if str(target.get("status")) not in MODIFIABLE_STATUSES:
            return {
                "ok": False,
                "error": f"这条状态是 {target.get('status')}，不是待提醒/重试中，不能改",
            }
        if str(body.get("text") or "").strip():
            target["text"] = str(body["text"]).strip()[:200]
        if body.get("at"):
            target["at"] = int(body["at"])
            target["status"] = "pending"
            target.pop("ackedAt", None)
        target["updatedAt"] = int(time.time() * 1000)
        _save_reminders(items)
        return {"ok": True, "item": target}


def _cancel_reminder(key: str) -> dict:
    """软删：只把 status 改成 cancelled，桥接的 due 只认 pending，自然不再触发。"""
    with reminders_txn():
        try:
            items = _load_reminders()
        except RemindersFileError as exc:
            return _reminders_unreadable(exc)
        target = _match_reminder(items, key)
        if target is None:
            return {"ok": False, "error": "没找到唯一的提醒（id 不对，或内容匹配到多条）"}
        if str(target.get("status")) == "cancelled":
            return {"ok": True, "item": target, "already": True}
        if str(target.get("status")) not in MODIFIABLE_STATUSES:
            return {
                "ok": False,
                "error": f"这条状态是 {target.get('status')}，不是待提醒/重试中，不能取消",
            }
        target["status"] = "cancelled"
        target["cancelledAt"] = int(time.time() * 1000)
        _save_reminders(items)
        return {"ok": True, "item": target}


def _new_reminder_id(now_ms: int) -> str:
    """毫秒时间戳 + 短随机后缀（Q-3：同毫秒两次新增不再撞 id）。"""
    return f"r_{now_ms}_{random.randint(0, 0xFFFF):04x}"


def _add_reminder(text: str, at_ms: int) -> dict:
    now_ms = int(time.time() * 1000)
    item = {
        "id": _new_reminder_id(now_ms),
        "text": str(text)[:200],
        "at": int(at_ms),
        "wxid": MASTER_WXID,
        "name": MASTER_NAME,
        "kind": "private",
        "status": "pending",
        "createdAt": int(time.time() * 1000),
    }
    with reminders_txn():
        try:
            items = _load_reminders()
        except RemindersFileError as exc:
            return _reminders_unreadable(exc)
        items.append(item)
        _save_reminders(items)
    return item


def _requeue_sending_reminders(ids: list[str]) -> int:
    """C-47：due 响应没写出去时，把刚标成 sending 的条目改回 retrying。

    响应能写出去 → 桥接拿到了任务，走正常的发送/ack/超时逻辑；
    响应写不出去（断连/Windows ConnectionAbortedError）→ 桥接根本没收到，
    不还原的话 3 分钟后会被标成 failed 永久丢提醒。
    """
    wanted = {str(x) for x in ids if x}
    if not wanted:
        return 0
    restored = 0
    with reminders_txn():
        try:
            items = _load_reminders()
        except RemindersFileError as exc:
            log(f"还原 due 任务失败（文件不可读）: {exc}")
            return 0
        for it in items:
            if str(it.get("id")) in wanted and it.get("status") == "sending":
                it["status"] = "retrying"
                it.pop("claimedAt", None)
                restored += 1
        if restored:
            _save_reminders(items)
    return restored


def _due_reminders() -> dict:
    """返回到点的提醒 + 下一条的时间（桥接据此准点睡眠）。"""
    now = int(time.time() * 1000)
    with reminders_txn():
        try:
            items = _load_reminders()
        except RemindersFileError as exc:
            return {**_reminders_unreadable(exc), "items": [], "nextDueAt": 0}
        due = []
        next_at = 0
        keep = []
        changed = False
        for it in items:
            status = it.get("status") or "pending"
            at = int(it.get("at") or 0)
            if status == "sending":
                # sending 卡死回收：桥接拿走 3 分钟还没 ack，多半是发失败没回调。
                # 2026-12-18 C-3：超时起点必须是 claimedAt（领取时刻），不是 createdAt
                # （创建时刻可能是几小时前）。旧写法会让早先创建的提醒一领取就被判超时。
                claimed = int(it.get("claimedAt") or it.get("createdAt") or at)
                if claimed and now - claimed > 3 * 60 * 1000:
                    it["status"] = "failed"
                    it["error"] = "发送回执超时（可能已发出，不自动重发）"
                    changed = True
                keep.append(it)
                continue
            if status in ("pending", "retrying"):
                if at <= now:
                    # 过点不补发：超过 5 分钟才放出来的，标 expired 不发
                    if now - at > 5 * 60 * 1000:
                        it["status"] = "expired"
                        changed = True
                        keep.append(it)
                        continue
                    it["status"] = "sending"
                    it["claimedAt"] = now
                    changed = True
                    keep.append(it)
                    due.append(it)
                else:
                    keep.append(it)
                    next_at = at if not next_at else min(next_at, at)
                continue
            keep.append(it)
        if changed:
            _save_reminders(keep)
    return {"ok": True, "items": due, "nextDueAt": next_at}


def _ack_reminder(rid: str, ok: bool, error: str = "") -> dict:
    with reminders_txn():
        try:
            items = _load_reminders()
        except RemindersFileError as exc:
            return _reminders_unreadable(exc)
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


def _is_resting() -> bool:
    """C-56：wake.json 里 rest=True 时，主动搭话也静默（主人指令：不想醒时彻底静默）。"""
    try:
        data = json.loads(WAKE_FILE.read_text(encoding="utf-8-sig"))
        return bool(isinstance(data, dict) and data.get("rest"))
    except Exception:  # noqa: BLE001
        return False


def _care_due(last_ms: int, sent_today: int) -> dict:
    if float(CARE_STATE.get("blockedUntil") or 0) > time.time():
        # 上一轮生成全是编造动作、已被丢弃；别让桥接每分钟重试烧模型。
        return {"due": False, "reason": "blocked_after_fabrication"}
    care = _care_cfg()
    if not care.get("enabled", True):
        return {"due": False, "reason": "disabled"}
    if _is_resting():
        return {"due": False, "reason": "rest"}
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

def _care_prompt(share_videos: list[str] | None = None) -> str:
    """主动搭话 prompt（C-25）。

    分到的素材只有首页标题，必须写明「没点进去」，否则模型会把标题
    写成看过的内容（12-21 20:00 的「点进去又没耐心看完了」）。
    """
    if share_videos:
        titles = "；".join(str(v)[:36] for v in share_videos[:4])
        return (
            "（这是你主动发起的对话，不是对方先说话。）你刚在 B 站首页看到这些标题"
            f"（只是首页标题，你没点进去，也没看过正文、字幕或视频）：{titles}。"
            "挑一个你最想聊的标题，用一两句自然的话分享给主人，带一点你自己的判断或吐槽。"
            "只准聊标题本身：不许说「点进去」「看完」「看过」「看了视频/正文/字幕」这类没做过的动作；"
            "别像报菜名，别解释你为什么发消息。"
        )
    return (
        "（这是你主动发起的对话，不是对方先说话。）你现在没什么特别的事，"
        "想找主人说句话。用一两句自然的话开头，别问「在吗」，别解释自己为什么发消息。"
        "只准说你这轮真做过的事；B 站首页标题只是标题，"
        "没点进去就不能说看完/看过/点进去了，只能聊标题本身。"
    )


# /api/care 是纯文字回合，从没给过视频正文；出现这些「完成态」就是把标题当看过了。
_CARE_WATCHED_RE = re.compile(
    r"点进去"
    r"|点开[^，。！？\s]{0,4}(?:看|视频|正文|字幕)"
    r"|看完"
    r"|看过(?:了)?(?:那个|这条|那条|这个)?(?:视频|正文|字幕|内容|简介|评论|画面)"
    r"|看了[^，。！？；\n]{0,8}(?:视频|字幕|正文|简介|评论|画面|内容)"
    r"|(?:视频|字幕|正文|简介|内容)[^，。！？；\n]{0,6}(?:看|读)(?:了|过|完)"
)
_CARE_NEGATED_BEFORE_RE = re.compile(
    r"(?:没|没有|未|还没|并未|没来得及|不打算|不准备|不去|更别说|更别提)\s*$"
)
_CARE_NEGATED_INSIDE_RE = re.compile(
    r"(?:没|没有|未|还没|并未|没来得及|不打算|不准备|不去)\s*(?:看|点|读)"
)


def _care_claims_watched(text: str) -> bool:
    """主动搭话是否声称看过/点进去。否定说法（没点进去/没看完）不算。"""
    raw = str(text or "")
    for m in _CARE_WATCHED_RE.finditer(raw):
        before = raw[max(0, m.start() - 6):m.start()]
        if _CARE_NEGATED_BEFORE_RE.search(before):
            continue
        if _CARE_NEGATED_INSIDE_RE.search(m.group(0)):
            continue
        seg = m.group(0)
        after = raw[m.end():m.end() + 6]
        before8 = raw[max(0, m.start() - 8):m.start()]
        # 「只看完了标题/标题看完了/看完首页」是实话，别误拦
        if seg.startswith("看完") and (
            re.match(r"\s*了?\s*(?:标题|题目|题|名字|首页|列表)", after)
            or re.search(r"(?:标题|题目|名字|首页|列表)[^，。！？\n]{0,4}$", before8)
        ):
            continue
        return True
    return False


def _generate_care(ask, share_videos: list[str] | None = None, now: float | None = None) -> tuple[str, str]:
    """生成主动搭话：编造「看过」就重写一次，仍编就丢弃（返回 error）。

    ask(prompt, session_id) -> text，便于单测注入假模型。
    """
    now = time.time() if now is None else now
    prompt = _care_prompt(share_videos)
    text = STICKER_STRIP.sub("", ask(prompt, f"care:{int(now)}") or "").strip()
    if not _care_claims_watched(text):
        return text, ""
    log(f"主动搭话写了没做过的动作，重写一次：{text[:80]}")
    retry_prompt = (
        "你上一版把「只看到标题」写成了「点进去/看完」。重写下面这段开场白："
        "只能聊标题本身，必须明确你没点进去、没看过视频或正文，"
        "不许出现点进去/看完/看过/看了视频这类说法；也别解释你在改稿。\n"
        + prompt
    )
    text = STICKER_STRIP.sub(
        "", ask(retry_prompt, f"care-r:{int(now)}") or ""
    ).strip()
    if _care_claims_watched(text):
        log(f"主动搭话两次都在编动作，丢弃不发：{text[:80]}")
        return "", "fabricated_action"
    return text, ""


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
    # print 只是给前台/诊断用；不能再让 emoji/编码错误打断 webhook 请求（C-16）
    try:
        print(line, flush=True)
    except Exception:  # noqa: BLE001
        pass
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def _style_gate_proactive(text: str, *, share: bool) -> tuple[str, str]:
    """把主动搭话/主动分享正文过第二路小嘴门禁；模块不可用时保持旧行为。

    share=True 用 B站分享门禁；False 用主动搭话门禁。返回 (最终文本, 错误码)；
    门禁明确拒绝时返回空文本，调用方不发。
    """
    module = _voice_share if share else _voice_care
    if module is None:
        return text, ""
    try:
        result = asyncio.run(module.gate_or_rewrite(text))
    except Exception as exc:  # noqa: BLE001
        log(f"主动文本门禁失败: {type(exc).__name__}: {str(exc)[:200]}")
        return "", "style_gate_error"
    if not result.get("ok"):
        log(f"主动文本门禁拦下: {result.get('reasons')}")
        return "", "style_gate_rejected"
    out = str(result.get("text") or "").strip()
    if not out:
        return "", "style_gate_empty"
    return out, ""


TIMELINE_DIR = Path(r"D:\DeepSeekHarness\memory\timeline")


def _append_timeline(kind: str, summary: str, now: float | None = None) -> bool:
    """C-29：主动搭话也写进「她的一天」时间线，自述时才不会漏。

    只记事实（什么时间、搭过话），不记消息正文；行格式与
    whale_alive.timeline.append_entry 一致（`- HH:MM 搭话｜...`）。
    """
    try:
        now = time.time() if now is None else now
        day = time.strftime("%Y-%m-%d", time.localtime(now))
        path = TIMELINE_DIR / f"{day}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_text(f"# {day} 时间线\n\n", encoding="utf-8")
        stamp = time.strftime("%H:%M", time.localtime(now))
        text = " ".join(str(summary or "").split()) or kind
        with path.open("a", encoding="utf-8") as f:
            f.write(f"- {stamp} {kind}｜{text}\n")
        return True
    except OSError:
        return False


ALERT_FILE = Path(r"D:\whale-astrbot\ALERT.txt")


def _alert(msg: str) -> None:
    """写 ALERT.txt（monitor 用同一份），连接类彻底失败时留个能对上的时间点。"""
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    try:
        # C-54：monitor/watchdog/git_backup/backup 共用 ALERT.txt，追加写，别覆盖。
        with ALERT_FILE.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


# 连接类失败：服务端可能正在重启（watchdog 拉起 AstrBot 的窗口），
# 这类错误值得等——重启窗口内的消息不该丢。
CONN_ERROR_MARKERS = (
    "ConnectionResetError",
    "Connection aborted",
    "Connection refused",
    "10054",
    "10060",
    "10061",
    "Max retries exceeded",
    "Failed to establish a new connection",
)


def _is_conn_error(exc: BaseException) -> bool:
    text = str(exc)
    return any(marker in text for marker in CONN_ERROR_MARKERS)


def ask_astrobot(text: str, username: str, session_id: str) -> str:
    """调用 AstrBot OpenAPI，把 SSE 里的 plain 段拼成完整回复。

    两类失败分开处理（以前一刀切重试 3 次、6 秒就放弃）：
    - 连接类（10054/10061/超时）：AstrBot 可能正在被 watchdog 重启，
      60 秒内按 3/6/12/24 秒退避重试，期间不向用户报错。
    - 内容类（stream truncated，没收到 complete）：重试 2 次（2s/4s），
      仍断就报错——宁可不回，也不发半句。
    """
    conn_delays = [3, 6, 12, 24]
    content_delays = [2, 4]
    is_command = str(text or "").lstrip().startswith("/")
    last_exc: BaseException | None = None
    attempt = 0
    while True:
        attempt += 1
        try:
            return _ask_once(text, username, session_id)
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if is_command:
                # 命令有副作用（/wants do 会真去做一件事），重试 = 重复执行
                raise last_exc  # type: ignore[misc]
            if _is_conn_error(exc):
                if attempt <= len(conn_delays):
                    delay = conn_delays[attempt - 1]
                    log(
                        f"转述失败（连接类 {attempt}/{len(conn_delays)}）："
                        f"{str(exc)[:80]}；{delay}s 后重试"
                    )
                    time.sleep(delay)
                    continue
            elif attempt <= len(content_delays):
                delay = content_delays[attempt - 1]
                log(
                    f"转述失败（内容类 {attempt}/{len(content_delays)}）："
                    f"{str(exc)[:80]}；{delay}s 后重试"
                )
                time.sleep(delay)
                continue
            # 重试耗尽。连接类说明 AstrBot 真的不在，光写 relay.log 没人看；
            # 落一份 ALERT.txt（monitor 用同一份），至少事后能对上时间。
            if _is_conn_error(last_exc):
                _alert(f"relay 连不上 AstrBot（{len(conn_delays)} 次重试耗尽）：{str(last_exc)[:120]}")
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
    # 命令（/ 开头）的回复不走 LLM 流式，AstrBot 不发 type=complete。
    # 把它当「半截」处理会触发重试——而命令有副作用（/wants do 会真去做事），
    # 重试一次就等于重复执行一次。所以命令只要求「有内容」。
    is_command = str(text or "").lstrip().startswith("/")
    if not complete and not is_command:
        raise RuntimeError(
            f"stream truncated (no complete event), got {len(joined)} chars"
        )
    log(f"转述完成 {len(joined)} 字，耗时 {time.time() - started:.1f}s")
    return joined


def _purge_expired_stickers(now: float | None = None) -> int:
    """丢掉过期没人领的表情包任务，返回清掉几个（C-19）。

    C-19 接线前留下的、或回复没送到桥接的 job 会永远停在 sending；
    没有这个过期清理，gate 会越积越多，且旧图可能被误领。
    没有 createdAt 的旧格式任务一律当作过期。
    """
    now = float(now) if now is not None else time.time()
    with PENDING_LOCK:
        dead = [
            jid
            for jid, job in PENDING.items()
            if now - float(job.get("createdAt") or 0) >= STICKER_JOB_TTL_SECONDS
        ]
        for jid in dead:
            PENDING.pop(jid, None)
    if dead:
        log(f"清理过期表情包任务 {len(dead)} 个")
    return len(dead)


def sticker_jobs(now: float | None = None) -> list[dict]:
    """当前还能领的表情包任务（先清过期）。返回副本，调用方改不到 PENDING。"""
    _purge_expired_stickers(now)
    with PENDING_LOCK:
        return [dict(j) for j in PENDING.values() if j.get("status") == "sending"]


def plan_sticker(category: str, chat: str, chat_username: str) -> dict | None:
    """按模型给的 `情绪/文件名` 精确登记一张图（桥接会来 claim）。

    C-42：输入来自模型（原 `[[sticker:分类]]`，C-71 起 `[[sticker:情绪/文件名]]`），
    **不能**直接拼路径：拒绝绝对路径、`..`、多级路径；resolve 后必须仍在
    STICKER_DIR 内。C-71（2026-12-23）：不再随机抽。多层文件夹里必须点明
    具体文件名；只有文件夹恰好一张图时才允许只写分类名。
    """
    spec = (category or "").strip()
    if not spec:
        return None
    category, _, target = spec.partition("/")
    category = category.strip()
    target = target.strip()
    if not category:
        return None
    if (
        category in (".", "..")
        or any(sep in category for sep in ("/", "\\"))
        or ":" in category
        or Path(category).name != category
    ):
        log(f"表情包分类非法（拒绝目录穿越）：{spec!r}")
        return None
    if target and (
        target in (".", "..")
        or any(sep in target for sep in ("/", "\\"))
        or ":" in target
        or Path(target).name != target
    ):
        log(f"表情包文件名非法（拒绝目录穿越）：{spec!r}")
        return None
    try:
        root = STICKER_DIR.resolve()
        d = (root / category).resolve()
        if d.parent != root or not d.is_dir():
            log(f"表情包分类不存在：{category!r}")
            return None
        if target:
            exact = (d / target).resolve()
            if (
                exact.parent != d
                or not exact.is_file()
                or exact.suffix.lower() not in STICKER_EXTS
            ):
                log(f"表情包文件不存在或非法：{spec!r}")
                return None
            path = str(exact)
        else:
            files = [
                p
                for p in d.iterdir()
                if p.is_file()
                and p.suffix.lower() in STICKER_EXTS
                and p.resolve().is_relative_to(root)
            ]
            if not files:
                log(f"表情包分类没有图：{category!r}")
                return None
            if len(files) != 1:
                log(f"表情包需要指定文件名：{category}（{len(files)} 张），拒绝随机抽")
                return None
            path = str(files[0])
    except OSError as exc:
        log(f"表情包分类读取失败：{spec!r} {exc}")
        return None
    job_id = str(uuid.uuid4())
    with PENDING_LOCK:
        _purge_expired_stickers()
        PENDING[job_id] = {
            "id": job_id,
            "generation": STICKER_GENERATION,
            "path": path,
            "chat": chat,
            "chatUsername": chat_username,
            "status": "sending",
            "createdAt": time.time(),
        }
    log(f"表情包排程：{spec} → {Path(path).name}")
    return {
        "id": job_id,
        "generation": STICKER_GENERATION,
        "chatUsername": chat_username,
    }


def _wechat_reply_payload(
    text: str, chat_id: str, user_id: str, session_id: str
) -> dict:
    """跑一轮 AstrBot 并拼成桥接要的 payload（C-26：只算一次，重投走缓存）。"""
    username = user_id or "wechat_unknown"
    with _session_lock(session_id):  # 只锁同一会话，不再全局串行
        try:
            reply = ask_astrobot(text, username, session_id)
        except Exception as exc:  # noqa: BLE001
            log(f"转述失败: {exc}")
            # 静默丢弃最伤：你只会看到「她不回」。宁可发一句系统提示，
            # 让你知道是卡住了、可以再说一遍，而不是以为她不理你。
            return {
                "ok": True,
                "action": "reply",
                "reply": "（刚才卡了一下，你再说一遍？）",
                "bubbles": ["（刚才卡了一下，你再说一遍？）"],
                "reason": "relay_error",
                "error": str(exc)[:200],
            }

    # 解析模型写的 [[sticker:情绪/文件名]]（C-71），从正文里剥干净
    match = STICKER_MARK.search(reply or "")
    category = match.group(1).strip() if match else ""
    reply = STICKER_STRIP.sub("", reply or "").strip()
    sticker = plan_sticker(category, chat_id, user_id) if category else None

    if not reply and not sticker:
        return {"ok": True, "action": "ignore", "reason": "empty_reply"}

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
    return payload


class Handler(BaseHTTPRequestHandler):
    server_version = "WhaleRelay/0.1"

    # ---------- 基础工具 ----------
    def _json(self, obj: dict, status: int = 200) -> bool:
        """写 JSON 响应；返回 False = 响应没写出去（对端已断开）。

        C-47：Windows 上写已断开的连接抛的是 ConnectionAbortedError
        [WinError 10053]，以前只抓 BrokenPipeError/ConnectionResetError，
        会留完整 traceback。这里按 OSError 兜住，并把「写没写出去」告诉调用方
        （/api/reminders/due 靠它决定要不要把 sending 还原成 retrying）。
        """
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        try:
            self.wfile.write(raw)
        except OSError:
            return False
        return True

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
        v_base, v_model, v_key = _vision_resolve()
        if not v_key:
            log("vision 跳过：配置里没有声明 image 模态的 provider（她看不了图）")
            return self._json(
                {
                    "ok": True,
                    "text": "我这边没有能看图的模型（配置里没有支持 image 的 provider），"
                    "你可以自己描述一下，或者让我按文字帮你查。",
                    "reason": "no_vision_provider",
                }
            )
        try:
            resp = requests.post(
                v_base + "/chat/completions",
                headers={
                    "Authorization": f"Bearer {v_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": v_model,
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
            # 视觉服务出错时返回的是 {"error": {...}} 之类的结构，没有 choices。
            # 直接 data["choices"] 会 KeyError，被上层吞成一句「vision 失败」，
            # 你发图她看不懂，日志里还只有一行警告。这里把原始响应前 200 字留下来。
            if resp.status_code != 200:
                log(f"vision 失败：HTTP {resp.status_code} {resp.text[:200]}")
                return self._json({"ok": True, "text": ""})
            try:
                data = resp.json()
            except ValueError:
                log(f"vision 失败：响应不是 JSON：{resp.text[:200]}")
                return self._json({"ok": True, "text": ""})
            choices = data.get("choices") if isinstance(data, dict) else None
            if not choices:
                log(f"vision 失败：响应里没有 choices：{str(data)[:200]}")
                return self._json({"ok": True, "text": ""})
            message = (choices[0] or {}).get("message") or {}
            text = str(message.get("content") or "").strip()
            if not text:
                log(f"vision 空回复：{str(data)[:200]}")
            log(f"vision 完成：{len(text)} 字")
            return self._json({"ok": True, "text": text})
        except Exception as exc:  # noqa: BLE001
            log(f"vision 失败：{type(exc).__name__} {str(exc)[:120]}")
            return self._json({"ok": True, "text": ""})

    # ---------- 路由 ----------
    def _browser_origin(self) -> bool:
        """C-48：带浏览器 Origin/外站 Referer 的请求一律拒绝（本机接口的 CSRF 防护）。

        本服务只给桥接 / AstrBot 插件 / 本机脚本用，它们都不带 Origin；
        本机网页（哪怕 text/plain 简单请求）会带 Origin 或外站 Referer。
        注意：这不是完整鉴权——本机任意进程仍能直接调用（残余风险已记录在案）。
        """
        headers = getattr(self, "headers", None)
        if headers is None:
            return False
        origin = (headers.get("Origin") or "").strip()
        if origin:
            return True
        referer = (headers.get("Referer") or "").strip().lower()
        if referer and not referer.startswith(("http://127.0.0.1:", "http://localhost:")):
            return True
        return False

    def do_GET(self) -> None:  # noqa: N802
        if self._browser_origin():
            return self._json({"ok": False, "error": "browser_origin_not_allowed"}, 403)
        path = urlparse(self.path).path
        if path == "/healthz":
            # 桥接的 wait_for_server 要求 service == "whale-girl"，这里必须保持一致
            return self._json(
                {"ok": True, "up": True, "service": "whale-girl", "pid": os.getpid()}
            )
        if path == "/api/reminders":
            qs = parse_qs(urlparse(self.path).query)
            status = (qs.get("status") or [""])[0]
            try:
                items = _load_reminders()
            except RemindersFileError as exc:
                return self._json(_reminders_unreadable(exc), 500)
            if status:
                items = [x for x in items if str(x.get("status")) == status]
            return self._json({"ok": True, "items": items[-30:]})
        if path == "/api/reminders/due":
            data = _due_reminders()
            if not self._json(data):
                # C-47：响应没写出去 → 桥接没收到任务，把刚标 sending 的改回 retrying
                ids = [str(it.get("id") or "") for it in (data.get("items") or [])]
                restored = _requeue_sending_reminders(ids)
                log(f"提醒 due 响应未送达，已还原 {restored} 条为 retrying")
            return
        if path == "/api/bili_share/due":
            with BILI_SHARE_LOCK:
                st = _bili_share_load()
                item = (st.get("queue") or [None])[0]
            if not item:
                return self._json({"ok": True, "item": None})
            return self._json(
                {
                    "ok": True,
                    "item": item,
                    "target": {
                        "wxid": MASTER_WXID,
                        "name": MASTER_NAME,
                        "kind": "private",
                    },
                }
            )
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
            try:
                text, error = _generate_care(
                    lambda p, sid: ask_astrobot(p, MASTER_WXID, sid),
                    share,
                    now=time.time(),
                )
            except Exception as exc:  # noqa: BLE001
                log(f"主动搭话生成失败: {exc}")
                return self._json({"ok": False, "error": str(exc)[:200]})
            if error:
                if error == "fabricated_action":
                    CARE_STATE["blockedUntil"] = time.time() + 30 * 60
                return self._json({"ok": False, "error": error})
            text, gate_error = _style_gate_proactive(text, share=bool(share))
            if gate_error:
                return self._json({"ok": False, "error": gate_error})
            if _care_claims_watched(text):
                CARE_STATE["blockedUntil"] = time.time() + 30 * 60
                return self._json({"ok": False, "error": "fabricated_action"})
            if share:
                PENDING_SHARE.pop("videos", None)
                log(f"主动分享生成 {len(text)} 字（素材 {len(share)} 条）")
            else:
                log(f"主动搭话生成 {len(text)} 字")
            return self._json({"ok": True, "text": text})
        if path == "/api/stickers/gate":
            qs = parse_qs(urlparse(self.path).query)
            job_id = (qs.get("id") or [""])[0]
            jobs = sticker_jobs()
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
        if self._browser_origin():
            return self._json({"ok": False, "error": "browser_origin_not_allowed"}, 403)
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
        if path == "/api/bili_share":
            body = self._body()
            text = str(body.get("text") or "").strip()[:1000]
            bvid = str(body.get("bvid") or "").strip()
            if not text or not bvid:
                return self._json({"ok": False, "error": "text and bvid required"}, 400)
            with BILI_SHARE_LOCK:
                st = _bili_share_load()
                if _bili_share_remaining(st) <= 0:
                    return self._json({"ok": False, "error": "daily_cap", "remaining": 0})
                item = {
                    "id": str(uuid.uuid4()),
                    "text": text,
                    "bvid": bvid,
                    "createdAt": int(time.time() * 1000),
                }
                st.setdefault("queue", []).append(item)
                _bili_share_save(st)
                remaining = _bili_share_remaining(st)
            log(f"B站分享排程：{bvid} → 待发（今日剩余 {remaining}）")
            return self._json({"ok": True, "id": item["id"], "remaining": remaining})
        if path == "/api/bili_share/ack":
            body = self._body()
            share_id = str(body.get("id") or "")
            ok = bool(body.get("ok"))
            error = str(body.get("error") or "")[:200]
            with BILI_SHARE_LOCK:
                st = _bili_share_load()
                queue = st.get("queue") or []
                found = None
                kept = []
                for item in queue:
                    if found is None and str((item or {}).get("id") or "") == share_id:
                        found = item
                    else:
                        kept.append(item)
                st["queue"] = kept
                if found is not None and ok:
                    st.setdefault("sent", []).append(
                        {"id": share_id, "at": int(time.time() * 1000), "bvid": found.get("bvid", "")}
                    )
                _bili_share_save(st)
                remaining = _bili_share_remaining(st)
            if found is None:
                log(f"B站分享回执找不到：{share_id[:12]}")
                return self._json({"ok": True, "missing": True})
            log(f"B站分享结果：{'sent' if ok else 'failed'} {found.get('bvid')} {error}")
            return self._json({"ok": True, "remaining": remaining})
        if path == "/api/care/sent":
            body = self._body()
            now = time.time()
            today = time.strftime("%Y-%m-%d")
            if CARE_STATE.get("day") != today:
                CARE_STATE["day"] = today
                CARE_STATE["count"] = 0
            CARE_STATE["lastTs"] = now
            CARE_STATE["count"] += 1
            _append_timeline("搭话", "主动发了一条消息", now=now)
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
            if isinstance(item, dict) and item.get("ok") is False:
                return self._json(item, 500)
            log(f"新提醒：{text[:40]}（{time.strftime('%H:%M', time.localtime(at_ms / 1000))}）")
            return self._json({"ok": True, "item": item})
        if path.startswith("/api/reminders/"):
            # C-45：路径段要 URL 解码（capability 插件把中文 target 编码后放进路径；
            # 不解码 = 按内容改/取消永远匹配不到，生产日志已有实证）
            parts = [unquote(p) for p in path.strip("/").split("/") if p]
            if len(parts) >= 4 and parts[0] == "api" and parts[1] == "reminders" and parts[3] in ("update", "cancel"):
                rid, action = parts[2], parts[3]
                body = self._body()
                if action == "update":
                    out = _update_reminder(rid, body)
                    log(f"改提醒 {rid[:24]}：{out.get('ok')}")
                    return self._json(out)
                out = _cancel_reminder(rid)
                log(f"取消提醒 {rid[:24]}：{out.get('ok')}")
                return self._json(out)
            # C-49：认不出的 /api/reminders/... 路径不能落到通用 {"ok": true}
            # （否则 target 含 / 时插件会拿假成功骗主人）
            return self._json({"ok": False, "error": "unknown_reminder_route"}, 404)
        if path == "/api/stickers/claim":
            body = self._body()
            with PENDING_LOCK:
                _purge_expired_stickers()
                job = PENDING.get(str(body.get("id") or ""))
                item = dict(job) if job else None
            if not item:
                return self._json({"ok": False, "error": "job not found or expired"}, 404)
            log(f"表情包领取：{Path(item['path']).name}")
            return self._json({"ok": True, "item": item})
        if path == "/api/stickers/ack":
            body = self._body()
            with PENDING_LOCK:
                job = PENDING.pop(str(body.get("id") or ""), None)
            log(f"表情包结果：{body.get('status')} {body.get('error') or ''}")
            return self._json({"ok": True})
        if path == "/api/stickers/cancel":
            return self._json({"ok": True})
        if path == "/api/vision":
            return self.api_vision()
        if path.startswith("/api/moments/"):
            return self._json({"ok": False, "error": "moments_disabled"})
        # C-49：未匹配的 POST 不承认成功（以前落回 {"ok": True}，调用方以为做成了）
        return self._json({"ok": False, "error": "not_found"}, 404)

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

        # D1（2026-12-13）：带上 chat_id。以前只记 nickname/user_id，
        # 同一条消息被两个会话各推一次时（一个 02、一个 wxid）完全看不出是重复。
        log(f"收到 [{chat_type}] chat={chat_id or '-'} from={nickname or user_id} → {text[:80]}")
        message_id = str(body.get("message_id") or "").strip()
        session_id = f"wechat:{chat_type}:{chat_id or user_id}"
        compute = lambda: _wechat_reply_payload(text, chat_id, user_id, session_id)  # noqa: E731

        # C-26：桥接超时重投会带同一个 message_id。第一次的模型结果留下，
        # 重投直接复用；不再跑第二轮，也不会把首答丢在断掉的连接上。
        chat_key = chat_id or user_id
        idem_key = f"{chat_key}|{message_id}" if chat_key and message_id else ""

        # C-46：幂等必须排在 C-11 秒级文本去重之前。以前先去重：首个请求登记后
        # 连接断开/处理线程异常，桥接 1 秒后带同一 message_id 重投，会被判
        # duplicate_inbound 回 200 ignore → 桥接推水位，C-26 的首答缓存永不生效。
        # 带 message_id 的重投交给幂等（等待首轮/复用结果）；C-11 只兜
        # 没有 message_id 的旧桥接/成对入站。
        if not idem_key and chat_key and _inbound_is_duplicate(chat_key, text):
            log(
                f"重复入站已丢弃（{INBOUND_DEDUPE_TTL_S:.0f}s 内同 chat 同文本）"
                f"chat={chat_key} → {text[:40]}"
            )
            return self._json(
                {"ok": True, "action": "ignore", "reason": "duplicate_inbound"}
            )

        if idem_key:
            try:
                payload = _idempotent_call(idem_key, compute)
            except _StillProcessing:
                log(f"首轮仍在处理，让桥接稍后重试：{idem_key[:80]}")
                return self._json({"ok": False, "error": "still_processing"}, 503)
        else:
            payload = compute()
        return self._json(payload)


def main() -> None:
    log(f"whale-relay 启动，监听 127.0.0.1:{PORT} → {ASTROBOT}")
    if _voice_care is not None and _voice_share is not None:
        log("主动文本门禁已加载（care/share）")
    else:
        log(f"主动文本门禁不可用：{_VOICE_IMPORT_ERROR or 'module missing'}")
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    server.daemon_threads = True
    server.serve_forever()


if __name__ == "__main__":
    main()
