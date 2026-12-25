"""B站探索状态：每日额度、已看/已读、已展示候选、待续与申请。

只做纯数据和文件操作，不依赖 AstrBot，方便主插件和测试共用。
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

DEFAULT_CAPS = {"views": 20, "deep": 20, "shares": 8}
SEEN_RETENTION_DAYS = 3
_LOCK = threading.RLock()


def today(now: float | None = None) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(now if now is not None else time.time()))


def _empty(day: str | None = None) -> dict:
    return {
        "version": 1,
        "day": day or today(),
        "caps": dict(DEFAULT_CAPS),
        "extra": {"views": 0, "deep": 0, "shares": 0},
        "used": {"views": 0, "deep": 0, "shares": 0},
        "viewed": {},
        "deep": {},
        "seen": {},
        "watch": {},
        "interests": [],
        "notes": [],
        "requests": [],
        "actions": [],
        "history": {},
        "lastFeed": {},
    }


def _read(path: Path) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else _empty()
    except Exception:  # noqa: BLE001
        return _empty()


def _write(path: Path, data: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp-{os.getpid()}-{time.time_ns()}")
    try:
        tmp.write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        os.replace(tmp, path)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def _normalize(data: dict, now: float | None = None) -> dict:
    base = _empty()
    base.update(data or {})
    day = str(base.get("day") or today(now))
    base["day"] = day
    caps = base.get("caps") if isinstance(base.get("caps"), dict) else {}
    base["caps"] = {
        k: int(caps.get(k, DEFAULT_CAPS[k]) or 0) for k in DEFAULT_CAPS
    }
    for key in ("extra", "used"):
        value = base.get(key) if isinstance(base.get(key), dict) else {}
        base[key] = {k: int(value.get(k, 0) or 0) for k in DEFAULT_CAPS}
    for key in ("viewed", "deep", "seen", "watch", "history", "lastFeed"):
        if not isinstance(base.get(key), dict):
            base[key] = {}
    for key in ("interests", "notes", "requests", "actions"):
        if not isinstance(base.get(key), list):
            base[key] = []

    today_str = today(now)
    if day != today_str:
        base["day"] = today_str
        base["extra"] = {"views": 0, "deep": 0, "shares": 0}
        base["used"] = {"views": 0, "deep": 0, "shares": 0}
        base["viewed"] = {}
        base["deep"] = {}
        for req in base["requests"]:
            if isinstance(req, dict) and req.get("status") == "pending":
                req["status"] = "expired"
                req["expiredAt"] = int((now if now is not None else time.time()) * 1000)

    cutoff = (now if now is not None else time.time()) - SEEN_RETENTION_DAYS * 86400
    try:
        base["seen"] = {
            str(k): v for k, v in base["seen"].items() if float(v or 0) / 1000 >= cutoff
        }
    except Exception:  # noqa: BLE001
        base["seen"] = {}
    return base


def load(path: Path, now: float | None = None) -> dict:
    with _LOCK:
        return _normalize(_read(path), now)


def save(path: Path, data: dict) -> None:
    with _LOCK:
        _write(path, _normalize(data))


def limits(data: dict) -> dict:
    """当日可用上限（基础上限 + 主人加的今日额度）。"""
    caps = data.get("caps") or {}
    extra = data.get("extra") or {}
    return {k: int(caps.get(k, DEFAULT_CAPS[k]) or 0) + int(extra.get(k, 0) or 0) for k in DEFAULT_CAPS}


def remaining(data: dict) -> dict:
    used = data.get("used") or {}
    lim = limits(data)
    return {k: max(0, lim[k] - int(used.get(k, 0) or 0)) for k in lim}


def summary(data: dict) -> str:
    used = data.get("used") or {}
    lim = limits(data)
    extra = data.get("extra") or {}
    bits = []
    for key, label in (("views", "看"), ("deep", "深读"), ("shares", "主动分享")):
        add = f"，主人加 {extra.get(key)}" if int(extra.get(key) or 0) else ""
        bits.append(f"{label} {int(used.get(key, 0) or 0)}/{lim[key]}{add}")
    pending = [r for r in (data.get("requests") or []) if r.get("status") == "pending"]
    tail = f"；待批申请 {len(pending)} 条" if pending else ""
    return "B站今日额度：" + "，".join(bits) + tail


def precheck(path: Path, bvid: str, deep: bool = False, now: float | None = None) -> tuple[bool, str, dict]:
    """在真正请求 B站 前检查额度；不写状态。"""
    bvid = str(bvid or "").strip()
    if not bvid:
        return False, "缺少 BV 号。", load(path, now)
    with _LOCK:
        data = _normalize(_read(path), now)
        lim = limits(data)
        used = data["used"]
        if bvid not in data["viewed"] and int(used.get("views", 0) or 0) >= lim["views"]:
            return False, budget_message(data, "views"), data
        if deep and bvid not in data["deep"] and int(used.get("deep", 0) or 0) >= lim["deep"]:
            return False, budget_message(data, "deep"), data
        return True, "", data


def consume(path: Path, bvid: str, deep: bool = False, now: float | None = None) -> tuple[bool, str, dict]:
    """登记一次打开；deep=True 同时消耗一次深读。同一天同一 BV 只算一次。"""
    bvid = str(bvid or "").strip()
    if not bvid:
        return False, "缺少 BV 号。", load(path, now)
    stamp = int((now if now is not None else time.time()) * 1000)
    with _LOCK:
        data = _normalize(_read(path), now)
        viewed = data["viewed"]
        deep_map = data["deep"]
        lim = limits(data)
        used = data["used"]
        new_view = bvid not in viewed
        new_deep = bool(deep) and bvid not in deep_map
        if new_view and int(used.get("views", 0) or 0) >= lim["views"]:
            return False, budget_message(data, "views"), data
        if new_deep and int(used.get("deep", 0) or 0) >= lim["deep"]:
            return False, budget_message(data, "deep"), data
        if new_view:
            viewed[bvid] = {"at": stamp}
            used["views"] = int(used.get("views", 0) or 0) + 1
            data["seen"][bvid] = stamp
        if new_deep:
            deep_map[bvid] = {"at": stamp}
            used["deep"] = int(used.get("deep", 0) or 0) + 1
        history = data["history"]
        h = history.get(bvid)
        if not isinstance(h, dict):
            h = {}
        h.setdefault("viewedAt", stamp)
        h["lastAt"] = stamp
        if new_deep:
            h["deepAt"] = stamp
        history[bvid] = h
        if len(history) > 500:
            keep = sorted(history.items(), key=lambda kv: int((kv[1] or {}).get("lastAt") or 0), reverse=True)[:300]
            data["history"] = dict(keep)
        _write(path, data)
        return True, "", data


def consume_share(
    path: Path,
    text: str = "",
    bvid: str = "",
    now: float | None = None,
) -> tuple[bool, str, dict]:
    """占一条“主动分享”额度；真正发送由 relay/bridge 完成。"""
    stamp = int((now if now is not None else time.time()) * 1000)
    with _LOCK:
        data = _normalize(_read(path), now)
        lim = limits(data)["shares"]
        used = data["used"]
        if int(used.get("shares", 0) or 0) >= lim:
            return False, budget_message(data, "shares"), data
        used["shares"] = int(used.get("shares", 0) or 0) + 1
        data["actions"].append(
            {"kind": "share", "bvid": str(bvid or ""), "target": "", "result": str(text or "")[:200], "at": stamp}
        )
        data["actions"] = data["actions"][-300:]
        _write(path, data)
        return True, "", data


def budget_message(data: dict, kind: str) -> str:
    if kind == "shares":
        lim = limits(data)["shares"]
        return f"今天的 B站主动分享额度已经用完（{lim} 次）；明天再分享，不能自己突破。"
    label = {"views": "看视频", "deep": "深读", "shares": "主动分享"}.get(kind, kind)
    extras = data.get("extra") or {}
    caps = data.get("caps") or {}
    base = int(caps.get(kind, DEFAULT_CAPS.get(kind, 0)) or 0)
    extra = int(extras.get(kind, 0) or 0)
    return (
        f"今天的 B站{label}额度已经用完（{base}+{extra}）。"
        "可以用 bili_request_quota 向主人申请今天再加几条；主人同意前不要继续。"
    )


def mark_seen(path: Path, bvids: list[str], now: float | None = None) -> dict:
    stamp = int((now if now is not None else time.time()) * 1000)
    with _LOCK:
        data = _normalize(_read(path), now)
        for bvid in bvids:
            bvid = str(bvid or "").strip()
            if bvid:
                data["seen"][bvid] = stamp
        _write(path, data)
        return data


def is_recently_seen(data: dict, bvid: str, now: float | None = None) -> bool:
    ts = (data.get("seen") or {}).get(str(bvid or ""))
    if not ts:
        return False
    cutoff = (now if now is not None else time.time()) - SEEN_RETENTION_DAYS * 86400
    return float(ts or 0) / 1000 >= cutoff


def add_request(path: Path, kind: str, amount: int, reason: str = "", now: float | None = None) -> tuple[dict, str]:
    kind = str(kind or "").strip().lower()
    label = {"view": "views", "views": "views", "看": "views", "deep": "deep", "深读": "deep", "share": "shares", "shares": "shares", "分享": "shares"}.get(kind)
    if not label:
        return {}, "申请类型只能是 views / deep / shares。"
    try:
        amount = int(amount)
    except (TypeError, ValueError):
        amount = 0
    amount = max(1, min(amount, 20))
    with _LOCK:
        data = _normalize(_read(path), now)
        for req in data["requests"]:
            if isinstance(req, dict) and req.get("status") == "pending" and req.get("kind") == label:
                return req, f"今天已经有一条待批的{ {'views':'看视频','deep':'深读','shares':'主动分享'}[label] }申请了。"
        used_ids = {str(req.get("id")) for req in data["requests"] if isinstance(req, dict)}
        base_id = f"q_{int(time.time() * 1000)}"
        req_id = base_id
        suffix = 1
        while req_id in used_ids:
            req_id = f"{base_id}_{suffix}"
            suffix += 1
        req = {
            "id": req_id,
            "kind": label,
            "amount": amount,
            "reason": str(reason or "")[:200],
            "createdAt": int((now if now is not None else time.time()) * 1000),
            "status": "pending",
        }
        data["requests"].append(req)
        data["requests"] = data["requests"][-30:]
        _write(path, data)
        return req, "已向主人提交加额申请。"


def approve_request(path: Path, req_id: str = "", now: float | None = None) -> tuple[bool, str]:
    with _LOCK:
        data = _normalize(_read(path), now)
        pending = [r for r in data["requests"] if isinstance(r, dict) and r.get("status") == "pending"]
        target = next((r for r in pending if str(r.get("id")) == str(req_id)), None) if req_id else (pending[-1] if pending else None)
        if target is None:
            return False, "没有待批准的加额申请。"
        target["status"] = "approved"
        target["approvedAt"] = int((now if now is not None else time.time()) * 1000)
        kind = str(target.get("kind") or "views")
        data["extra"][kind] = int(data["extra"].get(kind, 0) or 0) + int(target.get("amount") or 0)
        _write(path, data)
        label = {"views": "看", "deep": "深读", "shares": "主动分享"}.get(kind, kind)
        return True, f"已批准：今天{label}额度 +{target.get('amount')}。"


def add_note(path: Path, bvid: str, note: str, question: str = "", now: float | None = None) -> tuple[dict, dict | None]:
    stamp = int((now if now is not None else time.time()) * 1000)
    with _LOCK:
        data = _normalize(_read(path), now)
        rec = {
            "bvid": str(bvid or "").strip(),
            "note": str(note or "")[:1000],
            "question": str(question or "")[:500],
            "at": stamp,
        }
        data["notes"].append(rec)
        data["notes"] = data["notes"][-200:]
        interest = None
        if rec["question"]:
            interest = {
                "id": f"i_{stamp}",
                "text": rec["question"][:300],
                "bvid": rec["bvid"],
                "createdAt": stamp,
                "lastTouched": stamp,
                "status": "open",
            }
            data["interests"].append(interest)
            data["interests"] = data["interests"][-100:]
        _write(path, data)
        return rec, interest


def open_items(data: dict, limit: int = 5) -> list[str]:
    """给深醒/注入用的未完成线索，不直接命令她去做。"""
    out: list[str] = []
    interests = [
        it for it in (data.get("interests") or [])
        if isinstance(it, dict) and it.get("status") == "open" and it.get("text")
    ]
    for item in interests[-limit:]:
        out.append(str(item["text"])[:80])
    watch = [
        (bvid, rec) for bvid, rec in (data.get("watch") or {}).items()
        if isinstance(rec, dict) and rec.get("next")
    ]
    for bvid, rec in watch[-limit:]:
        label = str(rec.get("title") or bvid)[:80]
        if rec.get("ready"):
            label += f"（转写已生成 {int(rec.get('chars') or 0)} 字，可用 bili_video 续读）"
        out.append(label)
    return out[:limit]


def add_pending_watch(
    path: Path,
    bvid: str,
    title: str = "",
    reason: str = "等待字幕/本地转写",
    duration: float = 0,
    now: float | None = None,
) -> dict:
    bvid = str(bvid or "").strip()
    if not bvid:
        return {}
    try:
        duration_f = float(duration or 0)
    except (TypeError, ValueError):
        duration_f = 0.0
    with _LOCK:
        data = _normalize(_read(path), now)
        data["watch"][bvid] = {
            "title": str(title or "")[:200],
            "reason": str(reason or "")[:200],
            "duration": duration_f,
            "next": True,
            "ready": False,
            "chars": 0,
            "addedAt": int((now if now is not None else time.time()) * 1000),
        }
        _write(path, data)
        return data["watch"][bvid]


def mark_watch_ready(path: Path, bvid: str, chars: int = 0, now: float | None = None) -> None:
    """ASR 文件已经生成，但还没有真正读进模型；保持 next=True。"""
    bvid = str(bvid or "").strip()
    if not bvid:
        return
    with _LOCK:
        data = _normalize(_read(path), now)
        rec = data["watch"].get(bvid)
        if not isinstance(rec, dict):
            return
        rec["ready"] = True
        rec["chars"] = int(chars or 0)
        rec["readyAt"] = int((now if now is not None else time.time()) * 1000)
        _write(path, data)


def action_done_today(
    data: dict,
    kind: str,
    bvid: str,
    target: str = "",
    now: float | None = None,
) -> bool:
    day = today(now)
    bvid = str(bvid or "").strip()
    for rec in data.get("actions") or []:
        if not isinstance(rec, dict):
            continue
        if rec.get("kind") != kind or str(rec.get("bvid") or "") != bvid:
            continue
        if target and str(rec.get("target") or "") not in ("", target):
            continue
        ts = int(rec.get("at") or 0)
        if time.strftime("%Y-%m-%d", time.localtime(ts / 1000)) == day:
            return True
    return False


def record_action(
    path: Path,
    kind: str,
    bvid: str,
    target: str = "",
    result: str = "",
    now: float | None = None,
) -> dict:
    stamp = int((now if now is not None else time.time()) * 1000)
    with _LOCK:
        data = _normalize(_read(path), now)
        rec = {
            "kind": str(kind or "")[:20],
            "bvid": str(bvid or "").strip(),
            "target": str(target or "")[:200],
            "result": str(result or "")[:300],
            "at": stamp,
        }
        data["actions"].append(rec)
        data["actions"] = data["actions"][-300:]
        _write(path, data)
        return rec


def mark_watch_done(path: Path, bvid: str, now: float | None = None) -> None:
    bvid = str(bvid or "").strip()
    if not bvid:
        return
    with _LOCK:
        data = _normalize(_read(path), now)
        rec = data["watch"].get(bvid)
        if isinstance(rec, dict):
            rec["next"] = False
            rec["doneAt"] = int((now if now is not None else time.time()) * 1000)
            _write(path, data)

