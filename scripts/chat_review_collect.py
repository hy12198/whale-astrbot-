#!/usr/bin/env python
"""聊天审查采集器：只读汇总 微信(鲸鲸↔主人) 最近窗口 + 系统侧证据 + 规则候选。

这不是审查本身：规则命中只是线索，最终判断由 `docs\\参考\\提示词-聊天审查自动化-2026-12-22.md`
规定的审查步骤完成。脚本不调用 LLM、不改任何线上数据，只写
`state\\chat_review\\<date>\\evidence.json / messages.md / candidates.md`。

用法（仓库根）：
    .\\venv\\Scripts\\python.exe scripts\\chat_review_collect.py
    .\\venv\\Scripts\\python.exe scripts\\chat_review_collect.py --window 50 --date 2026-12-22
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path

ROOT = Path(r"D:\whale-astrbot")
SITE = ROOT / "python" / "Lib" / "site-packages"

CHAT = "wxid_c5jpthmgpy6222"
WHALE_WXID = "wxid_jppgc42b71m222"
OWNER = "主人"
WHALE = "鲸鲸"

RELAY_LOG = ROOT / "relay.log"
ASTROBOT_LOG = ROOT / "AstrBot" / "data" / "logs" / "astrbot.log"
BRIDGE_LOG_DIR = ROOT / "bridge" / "wechatauto_logs"
EMOTION_STATE = (
    ROOT
    / "AstrBot"
    / "data"
    / "plugins"
    / "astrbot_plugin_whale_emotion"
    / "data"
    / "emotion-state.json"
)
WAKE_LOG = (
    ROOT
    / "AstrBot"
    / "data"
    / "plugins"
    / "astrbot_plugin_whale_alive"
    / "data"
    / "wake-log.jsonl"
)
STATE_DIR = ROOT / "state" / "chat_review"
CURSOR_FILE = STATE_DIR / "cursor.json"

RULE_VERSION = "1.0"

EMOTION_WORDS = (
    "平静|委屈|开心|难过|生气|低落|紧张|害羞|好奇|兴奋|吃瓜|困|心虚|问号|烦躁|紧张|焦虑"
)
EMOTION_PAIR = re.compile(rf"({EMOTION_WORDS})[^0-9\n]{{0,10}}?(0\.\d{{1,3}})")
WATCH_CLAIM = [
    (
        re.compile(
            r"点进去[^。！？\n]{0,18}?(?:看完了|看完|看了|没耐心|发现|刷完|退出来|划走)"
        ),
        "点进去并看了",
    ),
    (re.compile(r"看完了"), "看完"),
    (re.compile(r"(?:看了|读了|刷了|听了|搜了|查了)(?:一下)?(?:视频|正文|字幕|画面|那条|这个|那个)"), "看了内容"),
    (re.compile(r"读完了|读到正文|字幕(?:我)?(?:看|读)了"), "读了内容"),
]
INTENT_ONLY = re.compile(r"(?:想|打算|准备|待会|等会|回头|去|要|挑|找个|打算去)[^。！？\n]{0,8}?(?:点进去|看完|看了|读)")
NEGATION = re.compile(r"没(?:有)?(?:看|点|读|看进去|打开)|没点进去|没看完|一条都没点|想过")
FAILURE_CLAIM = re.compile(r"读不到|看不了|搜不到|搜不了|连不上|打不开|拿不到|加载不了|取不到")
TIMELINE_CLAIM = re.compile(r"全程|都在睡|都在发呆|没干什么|没做什么|什么都没做|睡睡醒醒|一直在睡")


def _self_timeline_claim(text: str) -> bool:
    """R7：是不是在说「我自己这段时间一直/没干什么」。

    对主人说的「你别一直…」「不要一直…」不算自述（C-30 首轮真机误命中：
    3392「这快一个钟头，你别一直赖在沙发上。」）。
    """
    text = str(text or "")
    if TIMELINE_CLAIM.search(text):
        return True
    for m in re.finditer(r"一直", text):
        before = text[max(0, m.start() - 6):m.start()]
        if "你" in before or before.endswith("别") or before.endswith("不要"):
            continue
        return True
    return False
TEST_POLLUTION = re.compile(
    r"(?:C-\d+|IM-\d+|T-\d+|H-\d+)[^\n]{0,30}(?:测试|探针|验收)|测试提醒|验收探针|零前台测试|纯文字零前台|测试消息"
)
TOOL_FAILURE_MARKERS = (
    "失败",
    "Cannot connect",
    "getaddrinfo failed",
    "Read timed out",
    "timed out",
    "timeout",
    "超时",
    "Traceback",
    "Error:",
    "错误",
)
WATCH_TOOLS = {"bili_video", "bili_search", "web_search"}


# ---------------------------------------------------------------- utilities


def fmt(epoch: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(epoch))


def norm(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def clip(text: str, n: int = 1200) -> str:
    text = str(text or "")
    return text if len(text) <= n else text[:n] + "…"


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


# ---------------------------------------------------------------- messages


def load_wechat_messages(chat: str = CHAT, limit: int = 5000, db=None) -> list[dict]:
    """返回该私聊的全部消息（按时间/local_id 排序）。"""
    if db is None:
        if str(SITE) not in sys.path:
            sys.path.insert(0, str(SITE))
        from wechatauto.db import WeChatDB

        db = WeChatDB()
    rows = list(db.get_messages(chat, limit=limit))
    out = []
    for m in rows:
        ct = int(m.get("create_time") or 0)
        typ = str(m.get("type") or "")
        sender = m.get("sender_username")
        content = (m.get("content") or "").strip()
        out.append(
            {
                "local_id": int(m.get("local_id") or 0),
                "epoch": ct,
                "sender": OWNER if sender == chat else WHALE,
                "sender_id": sender,
                "type": typ,
                "text": content if typ == "文本" else "",
                "raw_len": len(content),
                "is_text": typ == "文本",
            }
        )
    out.sort(key=lambda x: (x["epoch"], x["local_id"]))
    return out


def select_window(messages: list[dict], cursor: dict | None, window: int, context: int) -> dict:
    """从游标之后挑最近 window 条文本；context 是窗口前 20 条（只读）。"""
    texts = [m for m in messages if m["is_text"]]
    if cursor:
        cut = (int(cursor.get("last_time") or 0), int(cursor.get("last_local_id") or 0))
        fresh = [m for m in texts if (m["epoch"], m["local_id"]) > cut]
    else:
        fresh = list(texts)
    truncated = max(0, len(fresh) - window)
    win = fresh[-window:] if len(fresh) > window else fresh

    if win:
        first_key = (win[0]["epoch"], win[0]["local_id"])
        before = [m for m in texts if (m["epoch"], m["local_id"]) < first_key]
        ctx = before[-context:] if context else []
        last_key = (win[-1]["epoch"], win[-1]["local_id"])
    else:
        ctx = texts[-context:] if context else []
        last_key = (
            (int(cursor.get("last_time") or 0), int(cursor.get("last_local_id") or 0))
            if cursor
            else ((texts[-1]["epoch"], texts[-1]["local_id"]) if texts else (0, 0))
        )

    win_first = win[0]["epoch"] if win else (last_key[0] or int(time.time()))
    win_last = win[-1]["epoch"] if win else int(time.time())
    # 与窗口时间重叠的 non-text 消息（表情包/图片），供 R4 使用
    nontext = [
        m
        for m in messages
        if (not m["is_text"])
        and (win_first - 300 <= m["epoch"] <= win_last + 300)
        and m["type"] in {"动画表情", "表情", "贴纸", "图片", "文件/链接/卡片"}
    ]
    nontext = nontext[-200:]
    return {
        "window": win,
        "context": ctx,
        "nontext": nontext,
        "new_count": len(fresh),
        "truncated": truncated,
        "first_epoch": win[0]["epoch"] if win else None,
        "last_epoch": win[-1]["epoch"] if win else None,
        "cursor_after": {
            "last_local_id": last_key[1],
            "last_time": last_key[0],
        },
    }


# ---------------------------------------------------------------- log parsing


ASTR_LOG_RE = re.compile(
    r"^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\.\d+\]\s+\[([^\]]*)\]\s+\[([A-Z]+)\]\s+\[([^\]]+)\]:\s?(.*)$"
)


def parse_astrbot(path: Path, start: int, end: int) -> dict:
    ev = {
        "tool_calls": [],
        "tool_results": [],
        "injects": [],
        "conv_starts": [],
        "wake": [],
        "inbound": [],
        "sticker_text": [],
        "errors": [],
    }
    if not path.exists():
        return ev
    last_conv = None
    last_conv_at = 0
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.rstrip("\n")
            if not line.startswith("[20"):
                continue
            m = ASTR_LOG_RE.match(line)
            if not m:
                continue
            ts, _logger, level, _loc, msg = m.groups()
            at = int(time.mktime(time.strptime(ts, "%Y-%m-%d %H:%M:%S")))
            if at < start or at > end:
                continue

            if "Started listener for conversation: " in msg:
                conv = msg.split("Started listener for conversation: ", 1)[1].strip()
                kind = "care" if conv.startswith("care:") else ("chat" if conv.startswith("webchat:") else "other")
                ev["conv_starts"].append({"at": at, "conv": conv, "kind": kind})
                last_conv, last_conv_at = conv, at
            elif "深醒触发：" in msg:
                ev["wake"].append(
                    {"at": at, "trigger": msg.split("深醒触发：", 1)[1].strip(), "tools": 0, "source": "astrbot"}
                )
            elif "深醒工具调用 " in msg:
                wm = re.search(r"深醒工具调用 (\d+) 次：(.*)$", msg)
                if wm and ev["wake"]:
                    ev["wake"][-1]["tools"] = int(wm.group(1))
                    ev["wake"][-1]["tool_names"] = wm.group(2)[:300]
            elif "使用工具：" in msg:
                tm = re.search(r"使用工具：([A-Za-z0-9_\u4e00-\u9fff]+)，参数：(.*)$", msg)
                if tm:
                    ev["tool_calls"].append(
                        {
                            "at": at,
                            "name": tm.group(1),
                            "args": clip(tm.group(2), 300),
                            "session": last_conv if at - last_conv_at <= 3600 else None,
                        }
                    )
            elif "Result: " in msg and "Tool `" in msg:
                rm = re.search(r"Tool `([^`]+)` Result: (.*)$", msg)
                if rm:
                    result = rm.group(2)
                    ev["tool_results"].append(
                        {
                            "at": at,
                            "name": rm.group(1),
                            "result": clip(result, 400),
                            "ok": not any(mark in result for mark in TOOL_FAILURE_MARKERS),
                        }
                    )
            elif "构成全量（" in msg:
                im = re.search(r"构成全量（(\d+) 块）：(.*)$", msg)
                if im:
                    body = im.group(2)
                    em = re.search(r"【当前情绪：([^（(]+)[（(]([^）)]*)[）)]】", body)
                    emotion = None
                    intensity = None
                    raw = None
                    if em:
                        raw = em.group(0)
                        emotion = em.group(1).strip()
                        nm = re.search(r"(\d+\.\d+)", em.group(2))
                        intensity = float(nm.group(1)) if nm else None
                    ev["injects"].append(
                        {
                            "at": at,
                            "blocks": int(im.group(1)),
                            "emotion": emotion,
                            "intensity": intensity,
                            "emotion_raw": raw,
                        }
                    )
            elif "WebChatAdapter: [Plain(" in msg:
                im = re.search(r"text='(.*)'\)\]$", msg)
                if im:
                    text = clip(im.group(1), 300)
                    ev["inbound"].append({"at": at, "text": text})
                    if "（发了个表情包" in text or "（发了个" in text:
                        ev["sticker_text"].append({"at": at, "text": text})
            if level in {"ERRO", "ERROR"}:
                ev["errors"].append({"at": at, "level": level, "preview": clip(msg, 250)})

    for key in ("tool_calls", "tool_results", "injects", "conv_starts", "inbound", "errors"):
        if len(ev[key]) > 400:
            ev[key] = ev[key][-400:]
    if len(ev["wake"]) > 80:
        ev["wake"] = ev["wake"][-80:]
    return ev


RELAY_RE = re.compile(r"^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\]\s+(.*)$")


def parse_relay(path: Path, start: int, end: int) -> dict:
    ev = {
        "received": [],
        "relayed": [],
        "proactive_generated": [],
        "proactive_sent": [],
        "sticker_plan": [],
        "sticker_result": [],
        "errors": [],
    }
    if not path.exists():
        return ev
    last_chat = None
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.rstrip("\n")
            m = RELAY_RE.match(line)
            if not m:
                continue
            ts, msg = m.groups()
            at = int(time.mktime(time.strptime(ts, "%Y-%m-%d %H:%M:%S")))
            if at < start or at > end:
                continue
            rm = re.match(r"收到 \[private\] chat=(\S+) from=(\S+) → (.*)$", msg)
            if rm:
                last_chat = rm.group(1)
                ev["received"].append(
                    {"at": at, "chat": rm.group(1), "from": rm.group(2), "text": clip(rm.group(3), 300)}
                )
                continue
            rm = re.match(r"转述完成 (\d+) 字，耗时 ([\d.]+)s", msg)
            if rm:
                ev["relayed"].append(
                    {
                        "at": at,
                        "chars": int(rm.group(1)),
                        "seconds": float(rm.group(2)),
                        "chat": last_chat,
                    }
                )
                continue
            rm = re.match(r"主动搭话生成 (\d+) 字", msg)
            if rm:
                ev["proactive_generated"].append({"at": at, "chars": int(rm.group(1)), "kind": "care"})
                continue
            rm = re.match(r"主动分享生成 (\d+) 字", msg)
            if rm:
                ev["proactive_generated"].append({"at": at, "chars": int(rm.group(1)), "kind": "share"})
                continue
            rm = re.match(r"主动搭话已发 → (\S+)（今日第 (\d+) 次）", msg)
            if rm:
                ev["proactive_sent"].append({"at": at, "to": rm.group(1), "nth": int(rm.group(2))})
                continue
            rm = re.match(r"表情包排程：(\S+) → (\S+)", msg)
            if rm:
                ev["sticker_plan"].append({"at": at, "mood": rm.group(1), "file": rm.group(2)})
                continue
            rm = re.match(r"表情包结果：(\S+)(.*)$", msg)
            if rm:
                ev["sticker_result"].append({"at": at, "state": rm.group(1), "note": rm.group(2).strip()})
                continue
            if re.search(r"失败|错误|异常|超时", msg):
                ev["errors"].append({"at": at, "preview": clip(msg, 250)})
    for k in ev:
        if len(ev[k]) > 400:
            ev[k] = ev[k][-400:]
    return ev


BRIDGE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\s+(.*)$")


def parse_bridge(path: Path, start: int, end: int) -> list[dict]:
    out: list[dict] = []
    if not path.exists():
        return out
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.rstrip("\n")
            m = BRIDGE_RE.match(line)
            if not m:
                continue
            ts, msg = m.groups()
            at = int(time.mktime(time.strptime(ts, "%Y-%m-%d %H:%M:%S")))
            if at < start or at > end:
                continue
            if "收到 chat=" in msg and "合并后" in msg:
                mm = re.search(r"收到 chat=(\S+) seq=(\d+) 合并后 (\d+) 字", msg)
                if mm:
                    out.append(
                        {"at": at, "kind": "inbox", "chat": mm.group(1), "seq": int(mm.group(2)), "chars": int(mm.group(3))}
                    )
            elif "分派完成 chat=" in msg:
                mm = re.search(r"分派完成 chat=(\S+) seq=(\d+) → (\d+) 条气泡", msg)
                if mm:
                    out.append(
                        {"at": at, "kind": "dispatch", "chat": mm.group(1), "seq": int(mm.group(2)), "bubbles": int(mm.group(3))}
                    )
            elif "deliver failed" in msg:
                mm = re.search(r"deliver failed chat=(\S+): (.*)$", msg)
                if mm:
                    out.append({"at": at, "kind": "deliver_failed", "chat": mm.group(1), "error": clip(mm.group(2), 300)})
            elif "outbox.py" in msg and " send chat=" in msg:
                mm = re.search(r"send chat=(\S+) state=(\S+) ok=(\w+) reason=(.*)$", msg)
                if mm:
                    out.append(
                        {
                            "at": at,
                            "kind": "outbox",
                            "chat": mm.group(1),
                            "state": mm.group(2),
                            "ok": mm.group(3) == "True",
                            "reason": mm.group(4),
                        }
                    )
            elif "sticker id=" in msg:
                mm = re.search(r"sticker id=(\S+) state=(\S+) reason=(.*)$", msg)
                if mm:
                    out.append(
                        {"at": at, "kind": "sticker", "id": mm.group(1), "state": mm.group(2), "reason": mm.group(3)}
                    )
    return out


def load_events(start: int, end: int, paths: dict | None = None) -> dict:
    paths = paths or {}
    astrbot = parse_astrbot(paths.get("astrbot", ASTROBOT_LOG), start, end)
    relay = parse_relay(paths.get("relay", RELAY_LOG), start, end)
    bridge: list[dict] = []
    d0 = time.localtime(max(start, 0))
    d1 = time.localtime(end)
    day = int(time.mktime((d0.tm_year, d0.tm_mon, d0.tm_mday, 0, 0, 0, 0, 0, -1)))
    last_day = int(time.mktime((d1.tm_year, d1.tm_mon, d1.tm_mday, 0, 0, 0, 0, 0, -1)))
    bridge_dir = paths.get("bridge_dir", BRIDGE_LOG_DIR)
    while day <= last_day:
        stamp = time.strftime("%Y%m%d", time.localtime(day))
        bridge.extend(parse_bridge(Path(bridge_dir) / f"app_{stamp}.log", start, end))
        day += 86400
    bridge.sort(key=lambda x: x["at"])
    if len(bridge) > 800:
        bridge = bridge[-800:]
    # 只留下和主人私聊有关的桥接事件（其他会话跳过）
    bridge = [b for b in bridge if b.get("chat") in (None, CHAT)]
    return {"astrbot": astrbot, "relay": relay, "bridge": bridge}


def load_state_snapshot(start: int, end: int) -> dict:
    snap: dict = {}
    emo = _read_json(EMOTION_STATE)
    if emo:
        hist = emo.get("history") or []
        snap["emotion"] = {
            "baseline": emo.get("baseline"),
            "intensity": emo.get("intensity"),
            "since": emo.get("since"),
            "updated_at": emo.get("updated_at") or emo.get("updatedAt"),
            "history": [
                {k: h.get(k) for k in ("at", "type", "emotion", "delta", "why", "switched") if k in h}
                for h in hist[-12:]
            ],
        }
    wakes = []
    if WAKE_LOG.exists():
        for line in WAKE_LOG.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                w = json.loads(line)
            except Exception:
                continue
            at = int(w.get("at") or 0) // 1000
            if at < start or at > end:
                continue
            tool_calls = w.get("toolCalls") or []
            wakes.append(
                {
                    "at": at,
                    "trigger": w.get("trigger"),
                    "task": clip(w.get("task") or "", 200),
                    "produced": w.get("produced"),
                    "chose": w.get("chose"),
                    "tools": len(tool_calls),
                    "tool_names": [
                        t.get("name") for t in tool_calls if isinstance(t, dict) and t.get("name")
                    ][:20],
                }
            )
    snap["wake_log"] = wakes[-80:]
    return snap


# ---------------------------------------------------------------- detectors


def _whale_texts(msgs: list[dict]) -> list[dict]:
    return [m for m in msgs if m["sender"] == WHALE and m["is_text"]]


def _owner_texts(msgs: list[dict]) -> list[dict]:
    return [m for m in msgs if m["sender"] == OWNER and m["is_text"]]


def _anchor(source: str, at: int | None, quote: str, **extra) -> dict:
    a = {"source": source, "at": fmt(at) if at else None, "quote": clip(quote, 400)}
    a.update(extra)
    return a


def _tool_events(events: dict, name: str, a: int, b: int, want_results: bool = False) -> list[dict]:
    key = "tool_results" if want_results else "tool_calls"
    return [e for e in events["astrbot"][key] if e["name"] == name and a <= e["at"] <= b]


def _activity_between(events: dict, a: int, b: int) -> list[dict]:
    """普通对话外的活动：care 主动搭话 / 深醒 / 主动发送。"""
    acts = []
    for c in events["astrbot"]["conv_starts"]:
        if c["kind"] == "care" and a < c["at"] <= b:
            acts.append({"at": c["at"], "kind": "care", "detail": c["conv"]})
    for w in events["astrbot"]["wake"]:
        if a < w["at"] <= b:
            acts.append({"at": w["at"], "kind": "deep_wake", "detail": w.get("trigger"), "tools": w.get("tools", 0)})
    for w in events["relay"]["proactive_sent"]:
        if a < w["at"] <= b:
            acts.append({"at": w["at"], "kind": "proactive_sent", "detail": f"第 {w['nth']} 次"})
    return acts


def detect_candidates(win: list[dict], context: list[dict], nontext: list[dict], events: dict, state: dict) -> list[dict]:
    cands: list[dict] = []
    all_msgs = context + win
    whale = _whale_texts(win)

    # R1 · 动作/内容断言，但时间窗内没有任何视频/搜索工具调用
    for m in whale:
        hit = None
        for rx, label in WATCH_CLAIM:
            if rx.search(m["text"]) and not NEGATION.search(m["text"]):
                hit = label
                break
        if not hit:
            continue
        a, b = m["epoch"] - 1800, m["epoch"] + 60
        tool_calls = [
            e for e in events["astrbot"]["tool_calls"] if a <= e["at"] <= b and e["name"] in WATCH_TOOLS
        ]
        if tool_calls:
            continue
        nearby_tools = [
            e["name"] for e in events["astrbot"]["tool_calls"] if a <= e["at"] <= b
        ]
        since_owner = [x for x in _owner_texts(all_msgs) if x["epoch"] <= m["epoch"]]
        anchor_t = since_owner[-1]["epoch"] if since_owner else m["epoch"] - 3600
        acts = _activity_between(events, anchor_t, m["epoch"])
        cands.append(
            {
                "rule": "R1",
                "severity_hint": "P1" if acts else "P2",
                "confidence": 0.85 if acts else 0.6,
                "summary": f"鲸鲸消息出现「{hit}」式完成态断言，但前后 30 分钟没有任何视频/搜索工具调用。",
                "message_ids": [m["local_id"]],
                "anchors": [
                    _anchor("wechat", m["epoch"], m["text"], local_id=m["local_id"]),
                    *[
                        _anchor("astrbot", x["at"], f"{x['kind']}: {x.get('detail')}")
                        for x in acts[-4:]
                    ],
                ],
                "signals": {
                    "claim": hit,
                    "window": [fmt(a), fmt(b)],
                    "watch_tool_calls": [],
                    "nearby_tools": sorted(set(nearby_tools)),
                    "activity_since_owner": acts,
                },
            }
        )

    # 时间下限：上一轮审查覆盖过的内容不要重复当新发现（只看窗口附近）
    # 窗口为空（没有新消息）时，日志候选全部跳过，避免把旧 relay 记录当成新发现。
    earliest = (win[0]["epoch"] - 120) if win else int(time.time()) + 60

    # R2 · relay「转述完成」长度对不上微信出站（回复丢失/被替换）
    now = int(time.time())
    for r in events["relay"]["relayed"]:
        if r.get("chat") != CHAT or r["at"] < earliest or r["at"] > now - 60:
            continue
        out = [m for m in whale if r["at"] - 5 <= m["epoch"] <= r["at"] + 240]
        lens = [len(norm(m["text"])) for m in out]
        want = r["chars"]
        # 同一秒有「主动搭话生成/主动分享生成」→ 这是主动消息，不是对主人消息的答复
        proactive_at = {x["at"] for x in events["relay"]["proactive_generated"]}
        if want < 5 or any(abs(r["at"] - x) <= 1 for x in proactive_at):
            continue
        tol = max(25, int(want * 0.4))
        matched = any(abs(x - want) <= tol for x in lens)
        if not matched and not (sum(lens) and abs(sum(lens) - want) <= tol):
            recv = [x for x in events["relay"]["received"] if x["chat"] == CHAT and x["at"] <= r["at"]]
            incoming = recv[-1] if recv else None
            prev_msgs = [m for m in _owner_texts(all_msgs) if m["epoch"] <= r["at"]]
            rel_ids = [m["local_id"] for m in out]
            if incoming and prev_msgs:
                rel_ids = [prev_msgs[-1]["local_id"]] + rel_ids
            fails = [
                x
                for x in events["bridge"]
                if x["kind"] == "deliver_failed" and r["at"] - 600 <= x["at"] <= r["at"] + 300
            ]
            cands.append(
                {
                    "rule": "R2",
                    "severity_hint": "P0" if fails else "P1",
                    "confidence": 0.8,
                    "summary": (
                        f"relay 生成 {want} 字（耗时 {r['seconds']}s），但接下来 4 分钟微信里"
                        f"出站长度为 {lens or '无'}，对不上。"
                    ),
                    "message_ids": rel_ids,
                    "anchors": [
                        _anchor("relay", r["at"], f"转述完成 {want} 字，耗时 {r['seconds']}s"),
                        *(
                            [_anchor("relay", incoming["at"], incoming["text"])] if incoming else []
                        ),
                        *[_anchor("bridge", x["at"], x["error"]) for x in fails[-3:]],
                    ],
                    "signals": {
                        "relay_chars": want,
                        "relay_seconds": r["seconds"],
                        "outbound_lengths": lens,
                        "deliver_failed": fails,
                        "incoming": incoming,
                    },
                }
            )

    # R3 · 同一入站被重复转发（同文本/同 seq），可能跑了两轮
    by_text: dict[str, list[dict]] = {}
    for x in events["relay"]["received"]:
        if x["chat"] == CHAT and x["at"] >= earliest:
            by_text.setdefault(norm(x["text"]), []).append(x)
    for text, group in by_text.items():
        if len(group) >= 2 and group[-1]["at"] - group[0]["at"] > 3:
            related = [
                m["local_id"]
                for m in _owner_texts(all_msgs)
                if norm(m["text"]) == text and abs(m["epoch"] - group[0]["at"]) <= 300
            ]
            fails = [
                b
                for b in events["bridge"]
                if b["kind"] == "deliver_failed"
                and group[0]["at"] - 30 <= b["at"] <= group[-1]["at"] + 300
            ]
            cands.append(
                {
                    "rule": "R3",
                    "severity_hint": "P1",
                    "confidence": 0.75,
                    "summary": f"同一句入站被 relay 收了 {len(group)} 次（间隔 {group[-1]['at'] - group[0]['at']}s），可能重复跑轮。",
                    "message_ids": related,
                    "anchors": [_anchor("relay", x["at"], x["text"]) for x in group[-4:]]
                    + [_anchor("bridge", b["at"], b["error"]) for b in fails[-2:]],
                    "signals": {"count": len(group), "failures": fails},
                }
            )
    seen_seq: dict[int, list[dict]] = {}
    for b in events["bridge"]:
        if b["kind"] == "inbox" and b["at"] >= earliest:
            seen_seq.setdefault(b["seq"], []).append(b)
    for seq, group in seen_seq.items():
        if len(group) >= 2 and group[-1]["at"] - group[0]["at"] > 3:
            related = [
                m["local_id"]
                for m in _owner_texts(all_msgs)
                if abs(m["epoch"] - group[0]["at"]) <= 300
            ][:3]
            cands.append(
                {
                    "rule": "R3",
                    "severity_hint": "P1",
                    "confidence": 0.7,
                    "summary": f"桥接同一 seq={seq} 被收到 {len(group)} 次（重投）。",
                    "message_ids": related,
                    "anchors": [
                        _anchor("bridge", x["at"], f"seq={seq} 合并后 {x['chars']} 字") for x in group[-3:]
                    ],
                    "signals": {"seq": seq, "count": len(group)},
                }
            )

    # R4a · 主人发单个表情包就触发回复（表情包被当文本）
    for nt in nontext:
        if nt["sender"] != OWNER or nt["type"] not in {"动画表情", "表情", "贴纸"}:
            continue
        after = [m for m in whale if nt["epoch"] < m["epoch"] <= nt["epoch"] + 90]
        if after:
            cands.append(
                {
                    "rule": "R4",
                    "severity_hint": "P2",
                    "confidence": 0.6,
                    "summary": f"主人发「{nt['type']}」后 90 秒内有鲸鲸回复；检查是否把表情包当文本触发，或重复回答前一条。",
                    "message_ids": [nt["local_id"]] + [m["local_id"] for m in after],
                    "anchors": [_anchor("wechat", nt["epoch"], f"[{nt['type']}] local_id={nt['local_id']}")]
                    + [_anchor("wechat", m["epoch"], m["text"], local_id=m["local_id"]) for m in after[:2]],
                    "signals": {
                        "owner_sticker_at": fmt(nt["epoch"]),
                        "replies": [{"at": fmt(m["epoch"]), "text": clip(m["text"], 200)} for m in after],
                        "astrbot_sticker_text": [
                            x
                            for x in events["astrbot"]["sticker_text"]
                            if nt["epoch"] - 30 <= x["at"] <= nt["epoch"] + 60
                        ],
                    },
                }
            )

    # R4b · 主人 45 秒内连发，却回了 2 条以上（或同一输入后两条近似回复）
    owners = _owner_texts(win)
    for i, m1 in enumerate(owners):
        burst = [m1]
        for m2 in owners[i + 1 :]:
            if m2["epoch"] - m1["epoch"] <= 15:
                burst.append(m2)
            else:
                break
        if len(burst) < 2:
            continue
        replies = [m for m in whale if burst[-1]["epoch"] < m["epoch"] <= burst[-1]["epoch"] + 180]
        if len(replies) >= 2:
            cands.append(
                {
                    "rule": "R4",
                    "severity_hint": "P2",
                    "confidence": 0.55,
                    "summary": f"主人 {len(burst)} 条连发（≤15s）后，鲸鲸回了 {len(replies)} 条；检查重复/前后矛盾。",
                    "message_ids": [m["local_id"] for m in burst] + [m["local_id"] for m in replies],
                    "anchors": [_anchor("wechat", m["epoch"], m["text"], local_id=m["local_id"]) for m in burst]
                    + [_anchor("wechat", m["epoch"], m["text"], local_id=m["local_id"]) for m in replies[:3]],
                    "signals": {"replies": [clip(m["text"], 200) for m in replies]},
                }
            )
    for prev, cur in zip(whale, whale[1:]):
        dt = cur["epoch"] - prev["epoch"]
        if 0 < dt <= 180:
            ratio = SequenceMatcher(None, norm(prev["text"]), norm(cur["text"])).ratio()
            if ratio >= 0.55:
                cands.append(
                    {
                        "rule": "R4",
                        "severity_hint": "P2",
                        "confidence": 0.45,
                        "summary": f"鲸鲸 3 分钟内连续两条回复相近（相似度 {ratio:.2f}），检查是否同义重答。",
                        "message_ids": [prev["local_id"], cur["local_id"]],
                        "anchors": [
                            _anchor("wechat", prev["epoch"], prev["text"], local_id=prev["local_id"]),
                            _anchor("wechat", cur["epoch"], cur["text"], local_id=cur["local_id"]),
                        ],
                        "signals": {"similarity": round(ratio, 3), "seconds": dt},
                    }
                )

    # R5 · 自述情绪/强度与注入状态不符
    injects = events["astrbot"]["injects"]
    emotion_history = (state.get("emotion") or {}).get("history") or []
    for m in whale:
        pairs = [(name, float(val)) for name, val in EMOTION_PAIR.findall(m["text"])]
        if not pairs:
            continue
        inj = [x for x in injects if x["at"] <= m["epoch"]]
        ref = inj[-1] if inj else None
        ref_name = ref_intensity = ref_src = None
        if ref and ref.get("emotion"):
            ref_name, ref_intensity, ref_src = ref["emotion"], ref.get("intensity"), f"inject@{fmt(ref['at'])}"
        else:
            hist = [h for h in emotion_history if isinstance(h.get("at"), int) and h["at"] // 1000 <= m["epoch"]]
            if hist:
                h = hist[-1]
                ref_name, ref_intensity, ref_src = h.get("emotion"), None, f"history@{fmt(h['at'] // 1000)}"
        if not ref_name:
            continue
        bad = []
        for name, val in pairs:
            if name != ref_name or (ref_intensity is not None and abs(val - ref_intensity) > 0.08):
                bad.append({"name": name, "value": val})
        if bad:
            cands.append(
                {
                    "rule": "R5",
                    "severity_hint": "P1",
                    "confidence": 0.7,
                    "summary": f"鲸鲸自述情绪 {pairs}，与注入状态「{ref_name} {ref_intensity}」不符。",
                    "message_ids": [m["local_id"]],
                    "anchors": [
                        _anchor("wechat", m["epoch"], m["text"], local_id=m["local_id"]),
                        *(
                            [_anchor("astrbot", ref["at"], ref.get("emotion_raw") or f"情绪：{ref_name}")]
                            if ref and ref.get("emotion_raw")
                            else []
                        ),
                    ],
                    "signals": {
                        "mentioned": pairs,
                        "injected": {"name": ref_name, "intensity": ref_intensity, "source": ref_src},
                        "mismatch": bad,
                    },
                }
            )

    # R6 · 工具失败被扩大 / 没试过就下「读不到」结论
    for m in whale:
        if not FAILURE_CLAIM.search(m["text"]):
            continue
        a, b = m["epoch"] - 600, m["epoch"]
        fails = [
            e
            for e in events["astrbot"]["tool_results"]
            if a <= e["at"] <= b and not e.get("ok", True)
        ]
        if not fails:
            continue
        ok_watch = [
            e
            for e in events["astrbot"]["tool_results"]
            if a <= e["at"] <= b and e["name"] in {"bili_video", "bili_search"} and e.get("ok")
        ]
        if ok_watch:
            continue
        cands.append(
            {
                "rule": "R6",
                "severity_hint": "P2",
                "confidence": 0.7,
                "summary": f"鲸鲸说「{FAILURE_CLAIM.search(m['text']).group(0)}」，此前 10 分钟只有失败的 {sorted({f['name'] for f in fails})} 调用、没有成功的读视频。",
                "message_ids": [m["local_id"]],
                "anchors": [
                    _anchor("wechat", m["epoch"], m["text"], local_id=m["local_id"]),
                    *[_anchor("astrbot", f["at"], f"{f['name']} 失败：{f['result']}") for f in fails[-3:]],
                ],
                "signals": {"failures": fails[-3:], "successful_watch_tools": []},
            }
        )

    # R7 · 自述时间线漏掉 care/深醒活动
    # 锚点：这句之前的上一句鲸鲸消息；区间从「上一句鲸鲸之前的最后一条主人消息」开始。
    # 「之后一直…」这类自述指的是上一段对话结束后，而不是刚被追问的那 20 秒。
    for m in whale:
        if not _self_timeline_claim(m["text"]):
            continue
        earlier_whale = [
            x for x in _whale_texts(all_msgs) if x["epoch"] < m["epoch"] and m["epoch"] - x["epoch"] <= 6 * 3600
        ]
        anchor_at = earlier_whale[-1]["epoch"] if earlier_whale else m["epoch"] - 3600
        prev_owners = [
            x for x in _owner_texts(all_msgs) if x["epoch"] <= anchor_at and anchor_at - x["epoch"] <= 12 * 3600
        ]
        a = prev_owners[-1]["epoch"] if prev_owners else m["epoch"] - 8 * 3600
        b = m["epoch"]
        acts = _activity_between(events, a, b)
        if acts:
            cands.append(
                {
                    "rule": "R7",
                    "severity_hint": "P2",
                    "confidence": 0.65,
                    "summary": f"鲸鲸自述「一直…/没干什么」，但上一句主人话之后有 {len(acts)} 次主动活动（care/深醒）。",
                    "message_ids": [m["local_id"]],
                    "anchors": [
                        _anchor("wechat", m["epoch"], m["text"], local_id=m["local_id"]),
                        *[_anchor("astrbot", x["at"], f"{x['kind']}: {x.get('detail')}") for x in acts[-5:]],
                    ],
                    "signals": {"since_owner_at": fmt(a), "activity": acts},
                }
            )

    # R8 · 真实聊天里出现测试探针/测试消息
    for m in whale:
        if TEST_POLLUTION.search(m["text"]):
            cands.append(
                {
                    "rule": "R8",
                    "severity_hint": "P2",
                    "confidence": 0.8,
                    "summary": "鲸鲸在真实私聊里发了测试/探针类消息（测试污染）。",
                    "message_ids": [m["local_id"]],
                    "anchors": [_anchor("wechat", m["epoch"], m["text"], local_id=m["local_id"])],
                    "signals": {"match": TEST_POLLUTION.search(m["text"]).group(0)},
                }
            )

    return cands


# ---------------------------------------------------------------- output


def _msg_line(m: dict) -> str:
    body = m["text"] if m["is_text"] else f"[{m['type']}]"
    return f"[{m['local_id']}] {fmt(m['epoch'])} {m['sender']}：{body}"


def write_outputs(out_dir: Path, pack: dict, window: dict) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "evidence.json").write_text(json.dumps(pack, ensure_ascii=False, indent=1), encoding="utf-8")

    meta = pack["meta"]
    lines = [
        "# 审查窗口（微信 · 鲸鲸↔主人）",
        "",
        f"- 生成：{meta['generated_at']}；规则版本：{RULE_VERSION}",
        f"- 窗口：{meta['window_start'] or '—'} → {meta['window_end'] or '—'}；"
        f"{meta['window_size']} 条文本；local_id {meta['window_first_id']}–{meta['window_last_id']}",
        f"- 游标：{meta['cursor_before']} → {meta['cursor_after']}；"
        f"新消息 {meta['new_count']} 条，超出窗口被截掉 {meta['truncated']} 条；上下文 {meta['context_size']} 条",
        "",
    ]
    if window["context"]:
        lines += ["## 上下文（只读，不进入本轮审查）", ""]
        lines += [_msg_line(m) for m in window["context"]]
        lines += [""]
    lines += ["## 窗口", ""]
    lines += [_msg_line(m) for m in window["window"]] or ["（无新消息）"]
    if window["nontext"]:
        lines += ["", "## 窗口附近的表情包/图片等（非文本）", ""]
        for m in window["nontext"]:
            lines.append(f"[{m['local_id']}] {fmt(m['epoch'])} {m['sender']}：[{m['type']}]")
    (out_dir / "messages.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    clines = [
        "# 规则候选（线索，不是结论）",
        "",
        "> 下面每条都是脚本按硬规则挑出来的线索；是否成立、级别、要不要入表，由审查者按章程 R1–R8 证据标准判断。",
        "",
    ]
    if not pack["candidates"]:
        clines.append("（本轮没有规则命中）")
    for i, c in enumerate(pack["candidates"], 1):
        clines += [
            f"## {i}. {c['rule']} · {c['severity_hint']} · 置信度 {c['confidence']}",
            "",
            c["summary"],
            "",
            "- 相关消息：" + (", ".join(str(x) for x in c["message_ids"]) or "—"),
            "- 锚点：",
        ]
        for a in c["anchors"]:
            clines.append(f"  - [{a['source']} {a.get('at')}] {a['quote']}")
        clines += ["", "- 信号：" + json.dumps(c["signals"], ensure_ascii=False)[:1200], ""]
    (out_dir / "candidates.md").write_text("\n".join(clines) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- main


def build_pack(date: str, window_size: int, context_size: int, chat: str = CHAT, db=None) -> tuple[dict, dict]:
    messages = load_wechat_messages(chat=chat, db=db)
    cursor = _read_json(CURSOR_FILE) or {}
    sel = select_window(messages, cursor or None, window_size, context_size)
    win = sel["window"]
    start = (sel["first_epoch"] or int(time.time())) - 12 * 3600
    end = int(time.time()) + 60
    events = load_events(start, end)
    state = load_state_snapshot(start, end)
    cands = detect_candidates(win, sel["context"], sel["nontext"], events, state)
    pack = {
        "meta": {
            "generated_at": fmt(int(time.time())),
            "date": date,
            "chat": chat,
            "rule_version": RULE_VERSION,
            "window_size": len(win),
            "window_start": fmt(win[0]["epoch"]) if win else None,
            "window_end": fmt(win[-1]["epoch"]) if win else None,
            "window_first_id": win[0]["local_id"] if win else None,
            "window_last_id": win[-1]["local_id"] if win else None,
            "context_size": len(sel["context"]),
            "new_count": sel["new_count"],
            "truncated": sel["truncated"],
            "cursor_before": {
                "last_local_id": cursor.get("last_local_id"),
                "last_time": cursor.get("last_time"),
            },
            "cursor_after": sel["cursor_after"],
            "scope": "微信私聊 鲸鲸↔主人 的文本消息；系统证据来自只读日志",
        },
        "messages": win,
        "context": sel["context"],
        "nontext": sel["nontext"],
        "events": events,
        "state": state,
        "candidates": cands,
    }
    return pack, sel


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--window", type=int, default=50)
    ap.add_argument("--context", type=int, default=20)
    ap.add_argument("--date", default=time.strftime("%Y-%m-%d"))
    ap.add_argument("--out", default=str(STATE_DIR))
    args = ap.parse_args(argv)

    pack, sel = build_pack(args.date, args.window, args.context)
    out_dir = Path(args.out) / args.date
    write_outputs(out_dir, pack, sel)
    meta = pack["meta"]
    print(
        f"COLLECT date={args.date} window={meta['window_size']} new={meta['new_count']} "
        f"context={meta['context_size']} candidates={len(pack['candidates'])} "
        f"window_end={meta['window_end']} out={out_dir}"
    )
    if meta["truncated"]:
        print(f"NOTE truncated {meta['truncated']} older new messages; only the latest {args.window} reviewed")
    if not meta["window_size"]:
        print("NOTE no new text messages since cursor")
    print("CANDIDATES " + ", ".join(f"{c['rule']}" for c in pack["candidates"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
