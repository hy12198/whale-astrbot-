"""鲸鲸的「醒着时间」（中档）：草稿纸主循环。

依据：抖音《如何让你的AI变成人 第十一期：真正的主动响应》
  - 被动响应 = 你说一句她才醒，答完接着睡
  - 主动响应 = 一直醒着，想做什么做什么；载体是「草稿纸」（本地 md，不占上下文）
  - 每天给 1–2 次机会；没有内驱力，醒着也空转

中档相比轻档多做三件事：
  1. **连续**：每次醒来读今天/昨天草稿的尾部，接着上次的线索往下，不从零开始
  2. **主人留言**：主人发给她的微信消息会追加到草稿的「## 主人留言」区，她翻阅时能看到
  3. **节奏**：每 30 分钟检查一次；默认间隔 ≥3 小时、一天最多 3 次、只在 09:00–22:30，
     这套作息默认值可由她通过 set_rhythm 自己改（C-14，硬边界仍在代码里）

草稿：D:\\DeepSeekHarness\\memory\\草稿\\<日期>.md
"""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import requests

from astrbot.api import logger, star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest
from astrbot.core.star.filter.command import GreedyStr

# C-73 追加：深醒主动发的那一句也过第二路小嘴风格门禁。
_VOICE_PLUGIN_DIR = (
    Path(__file__).resolve().parent.parent / "astrbot_plugin_voice_fastpath"
)
try:
    if str(_VOICE_PLUGIN_DIR) not in sys.path:
        sys.path.insert(0, str(_VOICE_PLUGIN_DIR))
    import voice_care as _voice_care
except Exception as exc:  # noqa: BLE001
    _voice_care = None
    logger.warning(f"[whale-alive] voice care gate unavailable: {type(exc).__name__}: {exc}")

try:  # 运行时按包导入；单测用 spec_from_file_location 直接读 main.py 时走兜底
    from . import timeline, wake
except ImportError:  # pragma: no cover - 单测路径
    import importlib.util as _ilu

    def _load_sibling(_name: str):
        _spec = _ilu.spec_from_file_location(
            f"whale_alive_{_name}", Path(__file__).resolve().parent / f"{_name}.py"
        )
        _mod = _ilu.module_from_spec(_spec)
        _spec.loader.exec_module(_mod)
        return _mod

    timeline = _load_sibling("timeline")
    wake = _load_sibling("wake")

DRAFT_DIR = Path(r"D:\DeepSeekHarness\memory\草稿")
DIARY_ARCHIVE = Path(r"D:\DeepSeekHarness\memory\日记")
DIARY_DB = Path(
    r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_whale_diary\data\memory.db"
)
SELF_ACTIONS = DIARY_ARCHIVE / "self-actions"
DATA_DIR = Path(__file__).parent / "data"
STATE_FILE = DATA_DIR / "state.json"

NODE = r"D:\whale-astrbot\runtime\node.exe"
BROWSER_CLI = r"D:\whale-astrbot\runtime\cli-anything\browser-cli.js"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
BING = "https://www.bing.com/search?q={}&setlang=zh-CN"
MASTER_WXID = "wxid_c5jpthmgpy6222"


def _is_owner_event(event) -> bool:
    """C-56：LLM 工具只允许主人调用（自主深醒的 AgentWakeupEvent 拷贝主人
    sender，所以也会通过；陌生人在私聊/群聊里让模型调 set_wake 会被挡下）。"""
    try:
        return str(event.get_sender_id() or "") == MASTER_WXID
    except Exception:  # noqa: BLE001
        return False


def _is_group_event(event) -> bool:
    """C-62：群聊事件不注入私人草稿/时间线，也不写主人私聊草稿。"""
    try:
        return "GroupMessage" in str(event.unified_msg_origin or "")
    except Exception:  # noqa: BLE001
        return False
OWNER_PRIVATE_TAIL = f"wechat:private:{MASTER_WXID}"
OWNER_SESSION_LIKE = f"%!{OWNER_PRIVATE_TAIL}"
OWNER_MIGRATED_SESSION = f"migrated:{MASTER_WXID}"
OWNER_SESSION_COND = "(session LIKE ? OR session = ? OR session = ?)"
OWNER_SESSION_ARGS = (OWNER_SESSION_LIKE, OWNER_PRIVATE_TAIL, OWNER_MIGRATED_SESSION)


def _is_owner_private_umo(umo: str) -> bool:
    """C-62：只有主人自己的私聊会话才能改 lastUmo / 草稿 / 深醒上下文。

    主人身份跑验收脚本的 v_* 会话仍可拿到私人注入（内容核对要用），但不得
    覆盖持久状态。
    """
    s = str(umo or "")
    return (
        s == OWNER_PRIVATE_TAIL
        or s.endswith("!" + OWNER_PRIVATE_TAIL)
        or s == OWNER_MIGRATED_SESSION
    )

WAKE_GAP_HOURS = 3      # 默认两次系统叫醒至少隔 3 小时（C-14：她可改，见 wake.rhythm_of）
MAX_LIVES_PER_DAY = 3   # 默认一天系统叫醒最多 3 次（同上）
ACTIVE_START = 9 * 60   # 默认 09:00（同上）
ACTIVE_END = 22 * 60 + 30  # 默认 22:30（同上）
MAX_DRAFT_CHARS = 5000

# T-1（2026-12-15）：她的时间
MAX_DEEP_WAKES_PER_DAY = 7   # 2026-12-18 主人定：硬边界，总深醒上限 7（永远不交给她改）
MSG_DB = Path(r"D:\whale-astrbot\AstrBot\data\data_v4.db")
BILI_STATE = Path(
    r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_bili_browse\data\state.json"
)
BILI_EXPLORE = Path(
    r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_bili_browse\data\explore.json"
)
WAKE_WISH_INBOX = Path(r"D:\whale-astrbot\state\wake-wishes.jsonl")

# 任务书 A1：自主路径以前是裸模型（不传 system_prompt），醒着写的都是
# 「记忆里那道划痕」这种通用作文。这里给她补一份轻量人格 system。
SELF_FILE = Path(
    r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_whale_self\data\persona-self\self.json"
)
EMOTION_STATE = Path(
    r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_whale_emotion\data\emotion-state.json"
)
# A4：内驱力三源——长期目标（self.json）、心愿（wants.json）、主人允诺（pending-promises.json）
WANTS_FILE = Path(
    r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_whale_wants\data\wants.json"
)
PROMISES_FILE = Path(r"D:\whale-astrbot\pending-promises.json")
PERSONA_HEAD = (
    "你是「小鲸鱼（Whaley）」，不是助手，是住在主人电脑里的一条小鲸鱼。"
    "说话可爱、有点懒散、嘴毒但心软；不用客服腔，不列点、不总结、不喊口号。"
    "你在过自己的日子，不是在完成任务。"
)


def _trait_word(name: str, value: float) -> str:
    if value >= 0.9:
        return f"特别{name}"
    if value >= 0.7:
        return f"很{name}"
    if value >= 0.4:
        return name
    return f"不太{name}"


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:  # noqa: BLE001
        return {}


def _persona_system() -> str:
    """轻量人格 system：人设摘要 + traits/items/goals + 情绪 + 时间锚点。"""
    parts = [PERSONA_HEAD]
    self_data = _read_json(SELF_FILE)
    traits = self_data.get("traits") or {}
    if traits:
        desc = "、".join(_trait_word(k, float(v)) for k, v in traits.items())
        parts.append(f"你现在的性格：{desc}。")
    items = self_data.get("items") or []
    if items:
        texts = [str(it.get("text") or "") for it in items if it.get("text")]
        if texts:
            parts.append("你自己攒下的偏好和看法：" + "；".join(texts[:8]) + "。")
    goals = self_data.get("goals") or []
    if goals:
        lines = ["你想成为的样子："]
        for g in goals[:5]:
            p = g.get("progress")
            if isinstance(p, (int, float)):
                lines.append(f"- {g.get('text')}（进展 {int(max(0.0, min(1.0, float(p))) * 100)}%）")
            else:
                lines.append(f"- {g.get('text')}")
        parts.append("\n".join(lines))
    emotion = _read_json(EMOTION_STATE)
    if emotion:
        parts.append(
            f"当前情绪：{emotion.get('baseline') or '平静'}"
            f"（强度 {float(emotion.get('intensity') or 0.0):.1f}）。"
        )
    now = time.localtime()
    weekday = "一二三四五六日"[now.tm_wday]
    parts.append(f"现在是 {time.strftime('%Y-%m-%d %H:%M', now)}，星期{weekday}。")
    return "\n".join(parts)


def _today() -> str:
    return time.strftime("%Y-%m-%d")


def _draft_path(day: str) -> Path:
    return DRAFT_DIR / f"{day}.md"


def _read_draft(day: str) -> str:
    try:
        return _draft_path(day).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _write_draft(day: str, text: str) -> None:
    DRAFT_DIR.mkdir(parents=True, exist_ok=True)
    _draft_path(day).write_text(text, encoding="utf-8")


def _ensure_draft(day: str) -> str:
    text = _read_draft(day)
    if not text.strip():
        text = f"# {day} 草稿\n\n## 主人留言\n"
        _write_draft(day, text)
    return text


# 去重：同一条消息会触发多轮 LLM 请求（工具循环），不能每轮都记一遍——
# 12-13 09:44「可以，今天不想刷视频玩吗」在草稿里记了 8 遍。
_owner_msg_seen: dict[str, float] = {}
OWNER_DEDUP_WINDOW_S = 60


def _owner_msg_is_duplicate(sender: str, text: str, now: float | None = None) -> bool:
    """同一个人同一句话，60 秒内只认一次。"""
    now = time.time() if now is None else now
    key = f"{sender}|{str(text)[:200]}"
    last = _owner_msg_seen.get(key)
    if last is not None and now - last < OWNER_DEDUP_WINDOW_S:
        return True
    _owner_msg_seen[key] = now
    if len(_owner_msg_seen) > 200:
        for k, ts in list(_owner_msg_seen.items()):
            if now - ts > OWNER_DEDUP_WINDOW_S:
                _owner_msg_seen.pop(k, None)
    return False


# 验收脚本（memory_acceptance.py / ask_her.py）用主人身份跑题，会把探测句写进
# 草稿的「主人留言」区，下一次写日记就成了「她的一天」的一部分。它们跑的时候
# 放一个锁文件，这里看到锁就不记。
ACCEPTANCE_LOCK = Path(r"D:\whale-astrbot\state\acceptance.lock")


def _append_owner_message(text: str, sender: str = "") -> None:
    """把主人的话追加到草稿的「## 主人留言」区（在下一段 ## 之前插入）。"""
    if ACCEPTANCE_LOCK.exists():
        return
    if _owner_msg_is_duplicate(sender, text):
        return
    day = _today()
    content = _ensure_draft(day)
    line = f"- {time.strftime('%H:%M')} 主人：{str(text)[:200]}"
    head = "## 主人留言"
    idx = content.find(head)
    if idx < 0:
        content = content.rstrip() + f"\n\n{head}\n{line}\n"
    else:
        after = content[idx + len(head):]
        m = re.search(r"\n## ", after)
        insert_at = idx + len(head) + (m.start() if m else len(after))
        content = content[:insert_at].rstrip() + "\n" + line + "\n" + content[insert_at:]
    _write_draft(day, content)


def _append_draft_block(day: str, block: str) -> None:
    content = _ensure_draft(day)
    _write_draft(day, content.rstrip() + "\n\n" + block.strip() + "\n")


def _recent_diary(limit: int = 2) -> str:
    try:
        con = sqlite3.connect(DIARY_DB)
        rows = con.execute(
            "SELECT day, text FROM diary_entries ORDER BY day DESC LIMIT ?", (limit,)
        ).fetchall()
        con.close()
        return "\n".join(f"- {d}：{str(t)[:200]}" for d, t in rows)
    except Exception:  # noqa: BLE001
        return ""


def _state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8-sig"))
    except Exception:  # noqa: BLE001
        return {}


def _save_state(data: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _search_web(query: str, count: int = 4) -> str:
    try:
        r = requests.get(
            BING.format(requests.utils.quote(str(query)[:120])),
            headers={"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9"},
            timeout=15,
        )
    except Exception as exc:  # noqa: BLE001
        return f"搜索没连上（{type(exc).__name__}）。"
    if r.status_code != 200:
        return f"搜索页返回 {r.status_code}。"
    blocks = re.findall(r'<li class="b_algo".*?</li>', r.text, re.S)[:count]
    items = []
    for b in blocks:
        m = re.search(r'<h2[^>]*>\s*<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', b, re.S)
        if not m:
            continue
        title = re.sub(r"<[^>]+>", "", m.group(2)).strip()
        snip = ""
        for s in re.findall(r"<p[^>]*>(.*?)</p>", b, re.S):
            cleaned = re.sub(r"<[^>]+>", "", s).strip()
            if len(cleaned) > len(snip):
                snip = cleaned
        if title:
            items.append(f"- {title[:80]}：{snip[:120]}")
    return "\n".join(items) if items else "没搜到结果。"


def _run_browser(args: list[str], timeout: int = 120) -> dict:
    try:
        proc = subprocess.run(
            [NODE, BROWSER_CLI, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            encoding="utf-8",
            errors="replace",
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "timeout"}
    text = (proc.stdout or "").strip()
    if not text:
        return {"ok": False, "error": "empty_output"}
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {"ok": False, "error": "bad_json"}


def _memory_hits(query: str, limit: int = 6) -> str:
    try:
        con = sqlite3.connect(DIARY_DB)
        rows = con.execute(
            "SELECT day, user_msg, reply FROM memory_units WHERE (user_msg LIKE ? OR reply LIKE ?) "
            "AND " + OWNER_SESSION_COND + " ORDER BY at DESC LIMIT ?",
            (f"%{query}%", f"%{query}%", *OWNER_SESSION_ARGS, limit),
        ).fetchall()
        con.close()
    except Exception:  # noqa: BLE001
        return "翻记忆失败。"
    if not rows:
        return "记忆里没有相关的。"
    return "\n".join(
        f"- {d}：{(um or '')[:40]} / {(rp or '')[:50]}" for d, um, rp in rows
    )


def _keywords(text: str) -> str:
    """从任务描述里抽一个能搜的关键词短语（去掉动词和虚词）。"""
    t = str(text or "")
    for w in ("我想", "我想试试", "想试试", "想搞明白", "搞明白", "查一下", "查查", "看看", "翻记忆", "找出", "记下"):
        t = t.replace(w, "")
    t = re.sub(r"[，。！？、：；「」\"'（）()]", " ", t).strip()
    parts = [p for p in t.split() if len(p) >= 2]
    return (parts[0] if parts else t)[:20]


def _bigrams(text: str) -> set[str]:
    t = re.sub(r"\s+", "", text or "")
    return {t[i : i + 2] for i in range(max(0, len(t) - 1))}


def _draft_excerpt(content: str, max_chars: int = 700) -> str:
    """从草稿里取「主人留言」+ 最后一段醒着，供聊天时注入。"""
    if not content or not content.strip():
        return ""
    parts: list[str] = []
    m = re.search(r"## 主人留言\n(.*?)(?=\n## |\Z)", content, re.S)
    if m:
        lines = [l.strip() for l in m.group(1).splitlines() if l.strip()]
        if lines:
            parts.append("主人最近说的：" + "；".join(lines[-3:]))
    blocks = re.findall(
        r"## \d{2}:\d{2} (?:醒着|自由时间)\n(.*?)(?=\n## |\Z)", content, re.S
    )
    if blocks:
        parts.append("你上次自己写的：" + blocks[-1].strip()[:400])
    return "\n".join(parts)[:max_chars]


def _owner_spoke_within(minutes: int = 30) -> bool:
    """主人最近说过话没有（刚聊完就别主动插一条）。"""
    try:
        con = sqlite3.connect(DIARY_DB)
        row = con.execute(
            "SELECT MAX(at) FROM memory_units WHERE " + OWNER_SESSION_COND,
            OWNER_SESSION_ARGS,
        ).fetchone()
        con.close()
        if not row or not row[0]:
            return False
        return (time.time() * 1000 - int(row[0])) < minutes * 60 * 1000
    except Exception:  # noqa: BLE001
        return False


def _bili_drive_context(max_items: int = 5) -> str:
    """B站探索的内驱线索：未完成任务、待续转写、未看候选、今日额度。"""
    parts: list[str] = []
    exp = _read_json(BILI_EXPLORE)
    if not isinstance(exp, dict):
        exp = {}
    lines: list[str] = []
    open_items = []
    for it in exp.get("interests") or []:
        if isinstance(it, dict) and it.get("status") == "open" and it.get("text"):
            open_items.append(str(it.get("text"))[:80])
    for bvid, rec in (exp.get("watch") or {}).items():
        if isinstance(rec, dict) and rec.get("next"):
            label = str(rec.get("title") or bvid)[:80]
            if rec.get("ready"):
                label += f"（转写已生成 {int(rec.get('chars') or 0)} 字，待续重读）"
            open_items.append(label)
    for text in list(dict.fromkeys(open_items))[-max_items:]:
        lines.append(f"- 未完成/待续：{text}")
    data = _read_json(BILI_STATE)
    last_error = str(data.get("lastError") or "").strip()
    if last_error:
        lines.append(f"- B站最近取流失败：{last_error[:200]}（若需要主人重新扫码，就提醒主人）")
    rounds = data.get("rounds") or []
    unseen = 0
    if rounds and isinstance(rounds[-1], dict):
        seen = exp.get("seen") or {}
        viewed = exp.get("viewed") or {}
        cutoff = int(time.time() * 1000) - 3 * 86400 * 1000
        for v in (rounds[-1].get("videos") or []):
            bvid = str((v or {}).get("bvid") or "")
            if not bvid or bvid in viewed:
                continue
            ts = seen.get(bvid)
            if ts and int(ts or 0) >= cutoff:
                continue
            unseen += 1
    if unseen:
        lines.append(f"- B站推荐流缓存里还有 {unseen} 条没看过的候选（用 bili_feed 看登录账号的推荐；旧首页抓取已停止）。")
    used = exp.get("used") or {}
    caps = exp.get("caps") or {}
    extra = exp.get("extra") or {}
    if caps or used:
        bits = []
        for key, label in (("views", "看"), ("deep", "深读"), ("shares", "分享")):
            base = int(caps.get(key, 20 if key != "shares" else 8) or 0) + int(extra.get(key, 0) or 0)
            bits.append(f"{label} {int(used.get(key, 0) or 0)}/{base}")
        lines.append("- 今日 B站额度：" + "，".join(bits) + "。想多读可以先问主人；看完想分享用 bili_share（上限 8）。")
    if lines:
        parts.append("B站探索（你有这些线索，不要求你马上去做）：\n" + "\n".join(lines))
    return "\n\n".join(parts)


def _drive_context(max_items: int = 5) -> str:
    """A4：把「她为什么想做这件事」喂给决定 prompt。

    以前只看草稿和最近两天日记，所以反复回到同一件事。真正该喂的是：
    长期目标（带进度）、想过没做的心愿、主人答应过还没兑现的事。
    """
    parts: list[str] = []

    goals = _read_json(SELF_FILE).get("goals") or []
    if goals:
        lines = ["你给自己定的长期目标（括号是你做到哪了）："]
        for g in goals[:max_items]:
            p = g.get("progress")
            pct = (
                f"{int(max(0.0, min(1.0, float(p))) * 100)}%"
                if isinstance(p, (int, float))
                else "没进度"
            )
            lines.append(f"- {g.get('text')}（{pct}）")
        parts.append("\n".join(lines))

    wants = _read_json(WANTS_FILE).get("items") or []
    pending = [
        w
        for w in wants
        if str(w.get("status") or "") in ("want", "thought", "tool_need")
    ]
    if pending:
        rows = []
        for w in pending[-max_items:]:
            label = "（缺工具）" if str(w.get("status") or "") == "tool_need" else ""
            rows.append(f"- {w.get('text')}{label}")
        parts.append("你想过但还没做的事：\n" + "\n".join(rows))

    promises = _read_json(PROMISES_FILE).get("items") or []
    opened = [x for x in promises if not x.get("done")]
    if opened:
        parts.append(
            "主人答应过、还没兑现的：\n"
            + "\n".join(
                f"- {x.get('text')}（{x.get('saidAt') or '?'}）" for x in opened[:max_items]
            )
        )

    bili = _bili_drive_context(max_items)
    if bili:
        parts.append(bili)

    return "\n\n".join(parts)


# ---------- 任务 5「选择与代价」：给她几个候选，让她放弃点什么 ----------
# 12-08 定的 8 项里，只有这项不动架构就能改结构：她的每一个动作此前都只有
# 「做这一件」，从来没有「因此没做那一件」。六天里 choices.json 一次都没写过。
CHOICES_FILE = Path(
    r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_whale_evolve\data\choices.json"
)
MAX_CHOICES = 30
# 草稿里那些「还没做完」的线索（粗提，宁可少提也别乱提）
_DRAFT_CLUE = re.compile(
    r"(?:下次要|明天|回头|还没弄明白|没弄明白|想搞明白|想弄清楚|没查清)[^。\n；，]{0,30}"
)


def _trim_choices(items: list[dict], cap: int = MAX_CHOICES) -> list[dict]:
    """留最近 30 条，但**没给她看过的（reviewed=false）不许丢**。"""
    if len(items) <= cap:
        return items
    unseen = [x for x in items if not x.get("reviewed")]
    seen = [x for x in items if x.get("reviewed")]
    room = max(0, cap - len(unseen))
    kept = (seen[-room:] if room else []) + unseen
    kept.sort(key=lambda x: int(x.get("at") or 0))
    return kept[-cap:]


def _build_candidates(limit: int = 3) -> list[str]:
    """今天能干的那几件——全部来自真实来源，**不许现编**。

    来源优先级：心愿 want → 目标没满 → 主人答应过没兑现的 → 上次放掉的 → 草稿线索。
    """
    out: list[str] = []

    def add(text) -> None:
        t = re.sub(r"\s+", "", str(text or ""))
        if len(t) < 4:
            return
        if any(t == o or t in o or o in t for o in out):
            return
        out.append(t[:60])

    for w in _read_json(WANTS_FILE).get("items") or []:
        if str(w.get("status") or "") == "want":
            add(w.get("text"))

    for g in _read_json(SELF_FILE).get("goals") or []:
        raw = g.get("progress")
        try:
            val = float(raw)
        except (TypeError, ValueError):
            val = 0.0
        pct = val * 100 if val <= 1 else val
        if pct < 100:
            add(g.get("text"))

    for x in _read_json(PROMISES_FILE).get("items") or []:
        if not x.get("done"):
            add(x.get("text"))

    for it in _read_json(CHOICES_FILE).get("items") or []:
        if it.get("pickedUp"):
            continue
        for d in it.get("discarded") or []:
            add(d)

    for m in _DRAFT_CLUE.finditer(_read_draft(_today())):
        add(m.group(0))

    return out[:limit]


def _pending_discarded(days: int = 3) -> tuple[str, list[dict]]:
    """上次放掉、还没给她看过的那些（返回文本 + 条目，稍后置 reviewed）。"""
    cutoff = int((time.time() - days * 86400) * 1000)
    items = [
        it
        for it in (_read_json(CHOICES_FILE).get("items") or [])
        if not it.get("reviewed") and int(it.get("at") or 0) >= cutoff
    ]
    if not items:
        return "", []
    lines = ["【你最近放掉的】"]
    for it in items[-3:]:
        stamp = time.strftime(
            "%m-%d %H:%M", time.localtime(int(it.get("at") or 0) / 1000)
        )
        dropped = "、".join(f"「{d}」" for d in (it.get("discarded") or []))
        lines.append(f"- {stamp}：你选了「{it.get('chose')}」，放掉了{dropped}。")
    lines.append(
        "放掉的那些现在还想做吗？想，就今天捡回来；不想，就在草稿里写一句「算了」。"
    )
    return "\n".join(lines), items


def _mark_reviewed(items: list[dict]) -> None:
    """给她看过了，就标上——不然下次还拿出来，放弃就不算发生过。"""
    if not items:
        return
    stamps = {int(it.get("at") or 0) for it in items}
    data = _read_json(CHOICES_FILE) or {"items": []}
    changed = False
    for it in data.get("items") or []:
        if int(it.get("at") or 0) in stamps and not it.get("reviewed"):
            it["reviewed"] = True
            changed = True
    if not changed:
        return
    try:
        CHOICES_FILE.parent.mkdir(parents=True, exist_ok=True)
        CHOICES_FILE.write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError as exc:
        logger.warning(f"[whale-alive] 标 reviewed 失败: {exc}")


def _record_choice_file(chose: str, discarded: list[str], why: str) -> dict:
    """写一条取舍（字段和 whale_evolve 的 `_record_choice` 保持一致）。"""
    first = (discarded or [""])[0]
    item = {
        "at": int(time.time() * 1000),
        "chose": chose[:60],
        "discarded": [str(x)[:60] for x in (discarded or [])][:5],
        "a": chose[:60],
        "b": str(first)[:60],
        "gaveUp": str(first)[:60],
        "why": str(why or "")[:120],
        "source": "auto",
        "reviewed": False,
        "pickedUp": None,
    }
    data = _read_json(CHOICES_FILE) or {"items": []}
    data["items"] = _trim_choices(list(data.get("items") or []) + [item])
    try:
        CHOICES_FILE.parent.mkdir(parents=True, exist_ok=True)
        CHOICES_FILE.write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError as exc:
        logger.warning(f"[whale-alive] 记取舍失败: {exc}")
    return item


def _parse_choice_json(raw: str, candidates: list[str]) -> tuple[str, list[str], str]:
    """取她选的哪件。`chose` 不在候选里就按候选第一条算（不采信她编的）。"""
    text = str(raw or "")
    data: dict = {}
    m = re.search(r"\{.*\}", text, re.S)
    if m:
        try:
            parsed = json.loads(m.group(0))
            if isinstance(parsed, dict):
                data = parsed
        except json.JSONDecodeError:
            data = {}
    chose = str(data.get("chose") or "").strip()
    reason = str(data.get("reason") or "").strip()[:60]
    if chose not in candidates:
        if chose:
            logger.warning(f"[whale-alive] 她编了个候选：{chose[:40]!r}，以候选为准")
        chose = candidates[0] if candidates else ""
    return chose, [c for c in candidates if c != chose], reason


WAKE_LOG = DATA_DIR / "wake-log.jsonl"

# 2026-12-14 踩到的坑：AstrBot 的 `/api/v1/plugins/<id>/reload` 只换消息钩子，
# **不会重新跑 `on_astrbot_loaded`**，所以主循环还是旧代码在跑——13:10 那次自动醒来
# 用的就是 01:15 那份（日志行号 559/478 是旧行号，wake-log 也没写）。
# 结论：**改了 whale_alive 必须重启 AstrBot**，reload 不够。
# 下面这个归属守卫只是防止两个循环同时跑（重启/双载时更安全）。
_OWNER_MODULE = "__whale_alive_loop_owner__"


def _claim_loop_owner(owner) -> None:
    import types as _types

    mod = sys.modules.get(_OWNER_MODULE)
    if mod is None:
        mod = _types.ModuleType(_OWNER_MODULE)
        sys.modules[_OWNER_MODULE] = mod
    mod.owner = owner


def _loop_owner():
    mod = sys.modules.get(_OWNER_MODULE)
    return getattr(mod, "owner", None) if mod else None


def _append_wake_log(record: dict) -> None:
    """每次醒着的决策都留一行（含候选、选了什么、放掉了什么）。

    取舍一天只记 1 条，但「她每次是怎么选的」得留痕——三天后复盘时，
    光看 choices.json 只能看到记下来的那几条，看不到「哪次候选不足」「哪次她没选」。
    """
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with WAKE_LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError as exc:
        logger.warning(f"[whale-alive] 醒着记录失败: {exc}")


def _choice_needed(candidates: list[str]) -> bool:
    """候选不足 2 个就不构成取舍——宁可这次不记，也不记一条假选择。"""
    return len(candidates) >= 2


def _maybe_record_choice(
    choice: tuple[str, list[str], str] | None, today: str
) -> bool:
    """记一条取舍。没有候选（choice=None）或今天已经记过，就不记。

    「选择要稀缺才有分量」——一天最多 1 条，否则 choices.json 会变成流水账。
    """
    if not choice:
        return False
    st = _state()
    if str(st.get("lastChoiceDay") or "") == today:
        return False
    _record_choice_file(*choice)
    st = _state()
    st["lastChoiceDay"] = today
    _save_state(st)
    logger.info(
        f"[whale-alive] 今日取舍：选「{choice[0]}」，"
        f"放掉 {len(choice[1])} 件 {choice[1]}｜理由 {choice[2] or '（没写）'}"
    )
    return True


def _choice_line_for_chat(limit: int = 3) -> str:
    """主人问「你最近放弃过什么」时能答，而不是「我没放弃过什么」。"""
    items = [
        it
        for it in (_read_json(CHOICES_FILE).get("items") or [])
        if it.get("source") == "auto"
    ]
    lines = []
    for it in items[-limit:]:
        day = time.strftime("%m-%d", time.localtime(int(it.get("at") or 0) / 1000))
        dropped = "、".join(f"「{d}」" for d in (it.get("discarded") or []))
        lines.append(f"- {day}：选了「{it.get('chose')}」，放掉了{dropped}")
    return "\n".join(lines)


# A5：只有「搞成一件事」时才可能主动发一句；一天最多 1 次
SHARE_WORDS = ("搞明白", "查到", "发现", "看到", "想通", "找到", "学会")


def _is_worth_sharing(task: str) -> bool:
    return any(w in (task or "") for w in SHARE_WORDS)


async def _gate_proactive_line(text: str) -> tuple[str, str]:
    """深醒主动发的那一句过第二路风格门禁；模块不可用时保持旧行为。"""
    if _voice_care is None:
        return text, ""
    try:
        gate = await _voice_care.gate_or_rewrite(text)
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[whale-alive] 主动分享门禁失败: {type(exc).__name__}: {str(exc)[:200]}")
        return "", "gate_error"
    if not gate.get("ok"):
        logger.info(f"[whale-alive] 主动分享门禁拦下: {gate.get('reasons')}")
        return "", "gate_rejected"
    out = str(gate.get("text") or "").strip()
    if not out:
        return "", "empty"
    return out, ""


def _is_repeat(task: str, recent: list[str]) -> bool:
    """和最近做过的事是不是同一件事（前 20 字相同，或关键词二元组重叠 ≥3）。

    2026-12-23 C-56：以前按单字集合重叠 ≥2，两个不同任务只要共有「今天」
    之类的两个字就被当重复跳过；改成二元组并要求至少 3 个（≈4 个连续字），
    真正的同一件事仍能命中。
    """
    t = re.sub(r"\s+", "", task or "")[:20]
    if not t:
        return False
    ka = _bigrams(_keywords(task))
    for old in recent:
        o = re.sub(r"\s+", "", old or "")[:20]
        if o and (o == t or (ka and len(ka & _bigrams(_keywords(old))) >= 3)):
            return True
    return False


# ---------- T-1：她的时间（时间线 / 浅醒 / 她自己的闹钟） ----------
def _unread_since(since_ms: int, now_ms: int) -> tuple[int, int]:
    """这段时间里新来的消息数（只数，不取正文）。返回 (总数, 主人发的条数)。"""
    if not MSG_DB.exists():
        return 0, 0
    start = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(since_ms / 1000))
    end = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(now_ms / 1000))
    try:
        con = sqlite3.connect(f"file:{MSG_DB}?mode=ro", uri=True, timeout=5)
        rows = con.execute(
            "SELECT sender_id, user_id FROM platform_message_history "
            "WHERE is_active=1 AND sender_id != 'bot' "
            "AND created_at > ? AND created_at <= ?",
            (start, end),
        ).fetchall()
        con.close()
    except Exception:  # noqa: BLE001
        return 0, 0
    rows = [r for r in rows if not str(r[1] or "").startswith("care:")]
    owner = sum(1 for r in rows if str(r[0] or "") == MASTER_WXID)
    return len(rows), owner


def _bili_new(seen: list, now_ms: int) -> tuple[list[str], list[str], bool]:
    """B 站最新一轮里她还没见过的新标题（只留前 12 字）。返回 (新标题, 新基线, 有没有数据)。"""
    data = _read_json(BILI_STATE)
    rounds = data.get("rounds") or []
    if not rounds:
        return [], [str(x) for x in (seen or [])][-50:], False
    videos = (rounds[-1] or {}).get("videos") or []
    seen_set = {str(x) for x in (seen or [])}
    new: list[str] = []
    latest_bvids: list[str] = []
    for v in videos:
        bvid = str((v or {}).get("bvid") or "")
        title = str((v or {}).get("title") or "").strip()
        if bvid:
            latest_bvids.append(bvid)
        if not title:
            continue
        # 第一次浅醒（还没基线）把当前这轮都报出来；之后只报新的
        if not seen_set or bvid not in seen_set:
            new.append(title)
    return new, latest_bvids[:50], True


def _maybe_light_wake(now_ms: int | None = None, st: dict | None = None) -> bool:
    """到点浅醒：写一行时间线。**不调模型**。"""
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    st = _state() if st is None else st
    last = int(st.get("lastLightWake") or 0)
    if not timeline.light_due(last, now_ms):
        return False
    since = last or (now_ms - timeline.LIGHT_GAP_MIN * 60 * 1000)
    unread, owner = _unread_since(since, now_ms)
    titles, seen, bili_ok = _bili_new(st.get("biliSeen") or [], now_ms)
    summary = timeline.build_light_summary(unread, owner, titles, bili_ok)
    timeline.append_entry(now_ms, "浅醒", summary)
    st["lastLightWake"] = now_ms
    st["biliSeen"] = seen
    _save_state(st)
    logger.info(f"[whale-alive] 浅醒：{summary}")
    return True


def _today_at_ms(now_ms: int, hh: int, mm: int = 0) -> int:
    lt = time.localtime(now_ms / 1000)
    return int(datetime(lt.tm_year, lt.tm_mon, lt.tm_mday, hh, mm).timestamp() * 1000)


def _pick_wake_trigger(now_ms: int, st: dict, wd: dict) -> str:
    """决定这次要不要深醒、被谁叫醒。返回 alarm/fallback/guarantee/system/''。

    顺序：她自己的闹钟 > rest 静默 > 兜底 > 系统节奏。
    C-14：窗口/系统间隔/每天系统次数/兜底窗口都从 wake.json.rhythm 读（默认
    等于原常量；她可以用 set_rhythm 改），今天还可以有一次性的额外次数；
    硬边界固定：总深醒 ≤7（MAX_DEEP_WAKES_PER_DAY）、两次深醒 ≥30 分钟、
    主人消息永远能叫醒、她自己定闹钟算「自己想醒来」（set_wake 会清 rest）。
    rest 期间系统/兜底都不再自动叫醒。
    """
    now_ms = int(now_ms)
    lt = time.localtime(now_ms / 1000)
    day = time.strftime("%Y-%m-%d", lt)
    minutes_of_day = lt.tm_hour * 60 + lt.tm_min
    deep_today = int((st.get("deepWakes") or {}).get(day) or 0)
    if deep_today >= MAX_DEEP_WAKES_PER_DAY:
        return ""
    last = int(st.get("lastLiveAt") or 0)
    rest = bool((wd or {}).get("rest"))
    at = int((wd or {}).get("at") or 0)
    gap_min = wake.MIN_DEEP_GAP_MIN * 60 * 1000
    # 最早间隔 30 分钟：两次深醒之间（她自己的闹钟、兜底、系统都算）——硬边界
    if last and now_ms - last < gap_min:
        return ""

    rhythm = wake.rhythm_of(wd or {})
    # 1) 她自己的闹钟（每天最多 +6 次由 wake.set_wake 控制；这里只看到点没到点）
    # rest 期间也允许：这是她自己决定要醒，不是系统叫。
    if at and at <= now_ms and (not last or now_ms - last >= gap_min):
        return "alarm"
    # 2) 她说「不想醒」：系统侧彻底静默（无 9 点保底、无兜底、无系统节奏）
    if rest:
        return ""
    # 3) 最长睡眠兜底：超过 rhythm.fallbackHours 没醒过，自动醒一次
    if last and now_ms - last >= float(rhythm["fallbackHours"]) * 3600 * 1000:
        return "fallback"
    # 4) 系统节奏：窗口/间隔/每天次数由 rhythm 决定（默认 09:00–22:30、≥3h、≤3 次）
    lives = int((st.get("lives") or {}).get(day) or 0)
    max_lives = int(rhythm["maxPerDay"]) + int(wake.today_extra(wd or {}, day))
    if (
        rhythm["activeFromMin"] <= minutes_of_day <= rhythm["activeToMin"]
        and (not last or now_ms - last >= float(rhythm["gapHours"]) * 3600 * 1000)
        and lives < max_lives
    ):
        return "system"
    return ""


LOOP_CHECK_SECONDS = 300.0


def _sleep_seconds(now_ms: int, at_ms: int, default: float = LOOP_CHECK_SECONDS) -> float:
    """主循环这次睡多久：平时 300s，有闹钟时在闹钟点醒一下（最多等 5 分钟）。"""
    at_ms = int(at_ms or 0)
    if at_ms > now_ms:
        return max(1.0, min(default, (at_ms - now_ms) / 1000.0))
    if at_ms:
        return 60.0  # 到点了但这次没触发（例如还在 30 分钟间隔里），别空转
    return default


def _consume_wake_wishes(now_ms: int | None = None) -> list[dict]:
    """处理日记/周记/月记顺手写的「我想 X 再醒」愿望（驱动路径没有工具，只能落文件）。"""
    path = WAKE_WISH_INBOX
    if not path.exists():
        return []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        path.write_text("", encoding="utf-8")
    except OSError as exc:
        logger.warning(f"[whale-alive] 读闹钟愿望失败: {exc}")
        return []
    out: list[dict] = []
    for raw in lines:
        raw = raw.strip()
        if not raw:
            continue
        try:
            item = json.loads(raw)
        except json.JSONDecodeError:
            continue
        when = wake.extract_wish(item.get("text") or "") or str(item.get("when") or "")
        if not when:
            continue
        try:
            res = wake.set_wake(
                when,
                why=str(item.get("why") or item.get("source") or "顺手定的")[:200],
                now_ms=now_ms,
            )
        except Exception as exc:  # noqa: BLE001
            logger.info(f"[whale-alive] 顺手定的闹钟看不懂「{when}」: {exc}")
            continue
        out.append(res)
        logger.info(f"[whale-alive] 顺手定的闹钟：{res.get('note')}")
    return out


# 对话桥去重：AstrBot 一次对话可能跑 3–5 轮工具调用，每轮都注 300 字会挤爆上下文。
_TIMELINE_TURN_SEEN: dict[str, float] = {}
TIMELINE_TURN_WINDOW_S = 600


def _timeline_turn_key(event) -> str:
    umo = str(getattr(event, "unified_msg_origin", "") or "")
    try:
        mid = str(getattr(event.message_obj, "message_id", "") or "")
    except Exception:  # noqa: BLE001
        mid = ""
    if not mid:
        mid = str(getattr(event, "message_str", "") or "")[:80] or "?"
    return f"{umo}|{mid}"


def _timeline_injected_once(event, now: float | None = None) -> bool:
    """同一个用户回合（message_id）只注入一次时间线。返回 True = 已注入过。"""
    now = time.time() if now is None else now
    key = _timeline_turn_key(event)
    last = _TIMELINE_TURN_SEEN.get(key)
    if last is not None and now - last < TIMELINE_TURN_WINDOW_S:
        return True
    _TIMELINE_TURN_SEEN[key] = now
    if len(_TIMELINE_TURN_SEEN) > 200:
        for k, ts in list(_TIMELINE_TURN_SEEN.items()):
            if now - ts > TIMELINE_TURN_WINDOW_S:
                _TIMELINE_TURN_SEEN.pop(k, None)
    return False


class Main(star.Star):
    def __init__(self, context: star.Context) -> None:
        self.context = context
        self._task = None
        self._running = False
        # C-18：深醒的自主工具循环需要最近一次主人消息作为权限上下文
        # （与 whale_wants 的 _last_master_event 同一做法，不新增权限）。
        self._last_master_event = None
        self._live_tool_calls: list[dict] = []
        logger.info(f"[whale-alive] 中档已加载（间隔 {WAKE_GAP_HOURS}h / 每天 {MAX_LIVES_PER_DAY} 次），草稿在 {DRAFT_DIR}")

    # ---------- 主人的话进草稿 + 草稿回灌对话 ----------
    @filter.on_llm_request()
    async def on_llm_request(self, event: AstrMessageEvent, req: ProviderRequest) -> None:
        try:
            uid = str(event.get_sender_id() or "")
        except Exception:  # noqa: BLE001
            return
        if uid != MASTER_WXID:
            return
        # C-62：主人的群聊消息也不当私聊上下文：不更新 lastUmo、不写草稿、
        # 不注入私人草稿/时间线/取舍，也不把群会话留给自主深醒。
        if _is_group_event(event):
            return
        umo = str(getattr(event, "unified_msg_origin", "") or "")
        is_owner_private = _is_owner_private_umo(umo)
        if is_owner_private:
            # A5：记住主人最近一次私聊会话的 umo，醒着时才发得出去
            try:
                if umo:
                    st = _state()
                    if st.get("lastUmo") != umo:
                        st["lastUmo"] = umo
                        _save_state(st)
            except Exception as exc:  # noqa: BLE001
                logger.debug(f"[whale-alive] 记 umo 失败: {exc}")
            # C-18：留住主人最近一次消息的事件对象，深醒工具循环沿用它做
            # 权限/平台上下文（不给自主行动开新权限）。
            self._last_master_event = event
        # C-14：把作息放最前面——她答得出「现在多久醒一次」，也看得见自己改了什么
        try:
            block = "【你现在的作息】\n" + wake.rhythm_summary() + "\n"
            if "【你现在的作息】" not in (req.system_prompt or ""):
                req.system_prompt = block + "\n" + (req.system_prompt or "")
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[whale-alive] 注入作息失败: {exc}")
        text = (req.prompt or "").strip()
        if is_owner_private and text and not text.startswith("/"):
            try:
                _append_owner_message(text, sender=uid)
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[whale-alive] 记留言失败: {exc}")
        # 把她自己今天写的草稿注入 system：聊天时她能引用，而不是「不知道草稿」
        try:
            excerpt = _draft_excerpt(_read_draft(_today()))
        except Exception:  # noqa: BLE001
            excerpt = ""
        if excerpt:
            req.system_prompt += (
                "\n\n【你自己今天写的草稿——聊天时可以直接引用里面的想法，"
                "但不要用「我在草稿里写了」这种说法】\n" + excerpt + "\n"
            )
        # T-1/T-2：聊天只保留一份“今天”的事实（全天时间线）；
        # 今天还没有记录时才回退到最近 6 小时（跨零点时用）。同一回合只注入一次。
        last_live = int(_state().get("lastLiveAt") or 0) or None
        try:
            day_block = timeline.compress_day_for_chat(since_ms=last_live)
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[whale-alive] 全天时间线生成失败: {exc}")
            day_block = ""
        block = ""
        if not day_block:
            try:
                block = timeline.compress_for_chat(since_ms=last_live)
            except Exception as exc:  # noqa: BLE001
                logger.debug(f"[whale-alive] 时间线注入失败: {exc}")
                block = ""
        if (day_block or block) and not _timeline_injected_once(event):
            if day_block:
                if "的完整时间线" not in req.system_prompt:
                    req.system_prompt += "\n\n" + day_block + "\n"
                    logger.info(
                        f"[whale-alive] 对话桥全天时间线注入 {len(day_block)} 字"
                        f"（{'含空白' if '系统停过' in day_block else '无空白'}）："
                        f"{day_block.replace(chr(10), ' ')[:160]}"
                    )
            elif block and "【你刚不在的" not in req.system_prompt:
                req.system_prompt += "\n\n" + block + "\n"
                logger.info(
                    f"[whale-alive] 对话桥时间线注入 {len(block)} 字"
                    f"（{'含空白' if '系统停过' in block else '无空白'}）："
                    f"{block.replace(chr(10), ' ')[:160]}"
                )
        # 主人问「你最近放弃过什么」时她得答得出（否则只能答「我没放弃过什么」）
        low = str(req.prompt or "")
        if any(w in low for w in ("放弃", "舍弃", "取舍", "选择", "选了")):
            try:
                line = _choice_line_for_chat(3)
            except Exception as exc:  # noqa: BLE001
                logger.debug(f"[whale-alive] 取舍注入失败: {exc}")
                line = ""
            if line:
                req.system_prompt += "\n\n【你最近做过的取舍】\n" + line + "\n"

    # ---------- T-1：她自己的闹钟（对话里随时可调） ----------
    @filter.llm_tool(name="set_wake")
    async def set_wake(self, event: AstrMessageEvent, when: str, why: str = ""):
        """给自己定下一次醒来的时间（不是提醒主人，是你自己想醒）。

        想什么时候醒就设；最早 30 分钟后，最长 12 小时，一天最多加 6 次。
        如果今天不想被系统叫醒，when 写「不想醒」。

        Args:
            when(string): 什么时候醒，例如「2 小时后」「20:30」「明天早上」；写「不想醒」表示今天不想被叫醒（主动搭话也会停）
            why(string): 为什么想醒（可选，记下来给以后的自己看）
        """
        if not _is_owner_event(event):
            logger.info("[whale-alive] 非主人调用 set_wake，拒绝")
            return "这个只对主人开放。"
        try:
            res = wake.set_wake(when, why=why)
        except Exception as exc:  # noqa: BLE001
            logger.info(f"[whale-alive] set_wake 看不懂「{when}」: {exc}")
            return f"没定成：{exc}"
        logger.info(
            f"[whale-alive] set_wake when={when!r} why={why!r} → {res.get('note')}"
        )
        return str(res.get("note") or "没定成。")

    # ---------- C-14：她可以改自己的深醒作息（硬边界留在代码里） ----------
    @filter.llm_tool(name="set_rhythm")
    async def set_rhythm(
        self,
        event: AstrMessageEvent,
        why: str = "",
        active_from: str = "",
        active_to: str = "",
        gap_hours: str = "",
        max_per_day: str = "",
        fallback_hours: str = "",
        extra_today: str = "",
    ):
        """调整你自己的深醒作息（只改「系统叫你醒」的默认节奏，不是提醒主人）。

        默认：窗口 09:00–22:30、两次系统叫醒至少隔 3 小时、每天系统叫醒最多 3 次、
        最长 12 小时没醒就兜底叫一次。你能改：窗口起止（最宽 07:00–23:30、至少 6 小时）、
        间隔 1–6 小时、每天系统叫醒 1–6 次、兜底 6–24 小时，以及「今天额外多醒几次」。
        改不了的硬边界：每天总深醒最多 7 次、两次深醒至少隔 30 分钟、主人消息永远叫醒你、
        自己的闹钟规则、以及「不想醒」（rest）；改作息不会解除 rest。

        Args:
            why(string): 一句理由（写下来给以后的自己看）
            active_from(string): 窗口起点 HH:MM，例如 07:00（可以空着不改）
            active_to(string): 窗口终点 HH:MM，例如 23:30（可以空着不改）
            gap_hours(string): 两次系统叫醒至少隔几小时，1–6（可以空着不改）
            max_per_day(string): 每天系统叫醒最多几次，1–6（可以空着不改）
            fallback_hours(string): 最长多久没醒就兜底叫一次，6–24（可以空着不改）
            extra_today(string): 今天额外多醒几次，1–3；写 0 取消今天的额外（可以空着）
        """
        if not _is_owner_event(event):
            logger.info("[whale-alive] 非主人调用 set_rhythm，拒绝")
            return "这个只对主人开放。"
        try:
            res = wake.set_rhythm(
                active_from=active_from,
                active_to=active_to,
                gap_hours=gap_hours,
                max_per_day=max_per_day,
                fallback_hours=fallback_hours,
                extra_today=extra_today,
                why=why,
            )
        except Exception as exc:  # noqa: BLE001
            logger.info(f"[whale-alive] set_rhythm 失败: {exc}")
            return f"没改成：{exc}"
        logger.info(
            f"[whale-alive] set_rhythm why={why!r} from={active_from!r} to={active_to!r} "
            f"gap={gap_hours!r} max={max_per_day!r} fallback={fallback_hours!r} "
            f"extra={extra_today!r} → {res.get('note')}"
        )
        return str(res.get("note") or "没改成。")

    # ---------- 主循环：每 30 分钟看一次该不该醒 ----------
    @filter.on_astrbot_loaded()
    async def start_loop(self, *args, **kwargs) -> None:
        if self._task is None:
            _claim_loop_owner(self)
            self._task = asyncio.create_task(self._loop())
            logger.info("[whale-alive] 草稿纸主循环已启动")

    async def _loop(self) -> None:
        while True:
            if _loop_owner() is not self:
                logger.info("[whale-alive] 有更新的实例接管了，旧循环退出")
                return
            try:
                now_ms = int(time.time() * 1000)
                # T-1 ①：到点浅醒（程序写一行，绝不调模型）
                try:
                    _maybe_light_wake(now_ms)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(f"[whale-alive] 浅醒失败: {exc}")
                try:
                    _consume_wake_wishes(now_ms)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(f"[whale-alive] 处理闹钟愿望失败: {exc}")

                st = _state()
                today = _today()
                trigger = _pick_wake_trigger(now_ms, st, wake.load())
                if trigger:
                    # C-56：闹钟不再在这里取走。_live 先过 _running / 限额检查，
                    # 真正要跑时再 consume；_live_inner 抛异常时写回（wake.restore_alarm）。
                    st = _state()
                    idle = int(st.get("idleStreak") or 0)
                    recent = list(st.get("recentTasks") or [])
                    logger.info(f"[whale-alive] 深醒触发：{trigger}")
                    produced, task = await self._live(
                        idle_streak=idle,
                        recent=recent,
                        trigger=trigger,
                        wake_info=None,
                    )
                    st = _state()
                    lives = dict(st.get("lives") or {})
                    if produced:
                        # A3：只有「系统节奏」才扣系统那 3 次额度；
                        # 她自己的闹钟 / 兜底不占系统额度（总上限 7 另管）
                        if trigger == "system":
                            lives[today] = int(lives.get(today) or 0) + 1
                        st["idleStreak"] = 0
                        st["recentTasks"] = (recent + [task])[-5:]
                    else:
                        st["idleStreak"] = idle + 1
                        logger.info(
                            f"[whale-alive] 这次没干成实事，不扣额度（连续空转 {st['idleStreak']} 次）"
                        )
                    st["lives"] = lives
                    st["lastLiveAt"] = int(time.time() * 1000)
                    _save_state(st)
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[whale-alive] 醒着失败: {exc}")
            try:
                at_ms = int(wake.load().get("at") or 0)
            except Exception as exc:  # noqa: BLE001
                at_ms = 0
                logger.debug(f"[whale-alive] 读闹钟失败: {exc}")
            await asyncio.sleep(_sleep_seconds(int(time.time() * 1000), at_ms))

    async def _llm(self, prompt: str) -> str:
        try:
            prov_id = await self.context.get_current_chat_provider_id("")
            system_prompt = _persona_system()
            logger.info(
                f"[whale-alive] 醒着的人格 system {len(system_prompt)} 字："
                f"{system_prompt[:120].replace(chr(10), ' ')}"
            )
            resp = await self.context.llm_generate(
                chat_provider_id=prov_id,
                prompt=prompt,
                system_prompt=system_prompt,
            )
            return (getattr(resp, "completion_text", "") or "").strip()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[whale-alive] 生成失败: {exc}")
            return ""

    async def _live(
        self,
        idle_streak: int = 0,
        recent: list[str] | None = None,
        trigger: str = "manual",
        wake_info: dict | None = None,
    ) -> tuple[bool, str]:
        """醒一次。返回 (是否真干了实事, 这次做的事)。"""
        if self._running:
            return False, ""
        # C-52：硬边界在入口统一兜住（旧版只在自动调度 _pick_wake_trigger 里查，
        # 手动 /alive 能绕过每天 7 次 / 30 分钟间隔）。
        try:
            st0 = _state()
            day0 = _today()
            if int((st0.get("deepWakes") or {}).get(day0) or 0) >= MAX_DEEP_WAKES_PER_DAY:
                logger.info("[whale-alive] 今天深醒次数到上限，跳过这次唤醒")
                return False, ""
            last0 = int(st0.get("lastLiveAt") or 0)
            if last0 and int(time.time() * 1000) - last0 < wake.MIN_DEEP_GAP_MIN * 60 * 1000:
                logger.info("[whale-alive] 距上次深醒不足 30 分钟，跳过这次唤醒")
                return False, ""
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[whale-alive] 深醒限额检查失败: {exc}")
        self._running = True
        self._decision = None
        self._timeline_rows_read = 0
        self._live_tool_calls = []
        # 总深醒 ≤7 / 天：每次深醒都计数（系统那 3 次「干成实事」额度另算）
        try:
            st = _state()
            day = _today()
            dw = dict(st.get("deepWakes") or {})
            dw[day] = int(dw.get(day) or 0) + 1
            cutoff = time.strftime(
                "%Y-%m-%d", time.localtime(time.time() - 7 * 86400)
            )
            st["deepWakes"] = {k: v for k, v in dw.items() if k >= cutoff}
            _save_state(st)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[whale-alive] 记深醒次数失败: {exc}")
        # C-56：闹钟在通过 _running / 限额检查、真正开始这次深醒之后才取走；
        # 取走后如果 _live_inner 抛异常/被取消，就写回 pending，避免永久丢失。
        alarm_consumed = False
        if trigger == "alarm" and wake_info is None:
            try:
                wake_info = wake.consume_alarm(int(time.time() * 1000))
                alarm_consumed = wake_info is not None
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[whale-alive] 取闹钟失败: {exc}")
        completed = False
        try:
            produced, task = await self._live_inner(
                idle_streak,
                recent or [],
                trigger=trigger,
                wake_info=wake_info,
            )
            completed = True
        except Exception as exc:  # noqa: BLE001
            _append_wake_log({"at": int(time.time() * 1000), "error": repr(exc)[:200]})
            raise
        finally:
            if alarm_consumed and not completed:
                try:
                    wake.restore_alarm(wake_info)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(f"[whale-alive] 闹钟写回失败: {exc}")
            self._running = False
        # C-56：手动 /alive 也写 lastLiveAt，否则 30 分钟硬间隔只对主循环生效。
        try:
            st = _state()
            st["lastLiveAt"] = int(time.time() * 1000)
            _save_state(st)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[whale-alive] 记 lastLiveAt 失败: {exc}")
        try:
            prefix = {
                "alarm": "自己定的闹钟到点",
                "fallback": "兜底叫醒",
                "guarantee": "不想醒时的每日保底",
                "system": "系统叫醒",
            }.get(trigger, "手动叫醒")
            summary = (
                f"{prefix}｜读 {self._timeline_rows_read} 行时间线｜做了："
                f"{(task or '（没想好）')[:30]}"
            )
            timeline.append_entry(int(time.time() * 1000), "深醒", summary)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[whale-alive] 记深醒时间线失败: {exc}")
        decision = self._decision or {}
        _append_wake_log(
            {
                "at": int(time.time() * 1000),
                "trigger": trigger,
                "wake_info": wake_info or None,
                "candidates": decision.get("candidates") or [],
                "chose": decision.get("chose"),
                "discarded": decision.get("discarded") or [],
                "reason": decision.get("reason") or "",
                "discarded_shown": bool(decision.get("discarded_shown")),
                "task": task,
                "toolCalls": list(getattr(self, "_live_tool_calls", []) or []),
                "produced": produced,
            }
        )
        return produced, task

    async def _live_inner(
        self,
        idle_streak: int = 0,
        recent: list[str] | None = None,
        trigger: str = "manual",
        wake_info: dict | None = None,
    ) -> tuple[bool, str]:
        recent = recent or []
        today = _today()
        draft = _read_draft(today)
        if len(draft) > MAX_DRAFT_CHARS:
            draft = draft[-MAX_DRAFT_CHARS:]
        diary = _recent_diary(2)
        st = _state()
        last = int(st.get("lastLiveAt") or 0)
        gap = ""
        if last:
            mins = int((time.time() * 1000 - last) / 60000)
            gap = f"你上次醒着是 {mins} 分钟前。"

        # T-1：这段时间世界发生了什么（时间线；空白会显式写“系统停过”）
        now_ms = int(time.time() * 1000)
        digest = timeline.compress_for_chat(
            now_ms,
            hours=12,
            max_chars=800,
            since_ms=last or None,
        )
        self._timeline_rows_read = timeline.count_entries(now_ms, hours=12)
        trigger_note = ""
        if trigger == "alarm" and wake_info:
            at_ms = int(wake_info.get("at") or 0)
            at_text = (
                time.strftime("%H:%M", time.localtime(at_ms / 1000))
                if at_ms
                else time.strftime("%H:%M")
            )
            trigger_note = (
                f"你给自己定的 {at_text} 到了。"
                f"你当时写的是：{wake_info.get('why') or '（没写为什么）'}\n"
            )
        elif trigger == "fallback":
            fb_hours = wake.rhythm_of(wake.load()).get("fallbackHours", wake.FALLBACK_HOURS)
            trigger_note = f"你已经 {fb_hours:g} 小时没醒过了，这是最长睡眠的兜底叫醒。\n"
        elif trigger == "guarantee":
            trigger_note = "你之前说过不想醒；今天 9 点后还没醒过，这是留的那一次保底深醒。\n"

        # 1) 决定这次做什么：候选只作建议，不再强制三选一（C-18 主人定）
        drive = _drive_context()
        candidates = _build_candidates(3)
        discarded_view, pending = _pending_discarded(3)
        # 留一份决策快照，`_live()` 成功后写进 wake-log.jsonl（三天后要看）
        self._decision = {
            "candidates": candidates,
            "discarded_shown": bool(discarded_view),
            "chose": None,
            "discarded": [],
            "reason": "",
        }
        suggestion_block = ""
        if candidates:
            suggestion_block = (
                "最近挂心的事（只是提醒，不必限于这些，也不要求只做一件）：\n"
                + "\n".join(f"{i + 1}. {c}" for i, c in enumerate(candidates))
                + "\n\n"
            )
        head = (
            wake.rhythm_summary() + "\n"
            + f"你是鲸鲸。现在是 {time.strftime('%H:%M')}，又到你自己的时间了。{gap}\n"
            + trigger_note
            + "\n"
            + "你不在的这段时间（程序记的时间线；有空白就是你真的不在）：\n"
            + f"{digest}\n\n"
            + f"这是你今天的草稿（开头是主人留言，下面是之前写的）：\n{draft or '（还没写）'}\n\n"
            + f"这是你最近两天的日记：\n{diary or '（没有日记）'}\n\n"
            + (f"{drive}\n\n" if drive else "")
            + (f"{discarded_view}\n\n" if discarded_view else "")
            + suggestion_block
            + "从草稿里接着往下：可以继续上次没弄明白的，也可以新起一件；"
            "如果有主人留言，先看看要不要回应用。"
            "这是你自己的时间，想做什么自己决定。"
            "只输出你现在想做的那一件小事，一句话，40 字以内，不要问主人；"
            "什么都不想做也可以写「发呆一会儿」。"
        )
        decide_prompt = head
        if idle_streak >= 2:
            decide_prompt += (
                f"\n注意：你已经连续 {idle_streak} 次没做成事（想的和做的是空转）。"
                f"这次必须换一个完全不同的方向，别重复最近做过的：{recent[-3:]!r}"
            )
        raw = await self._llm(decide_prompt)
        task = raw.strip().strip("「」\"'")
        if not task or len(task) > 60:
            logger.info(f"[whale-alive] 没想出要做的事：{task!r}")
            return False, ""
        if raw:
            _mark_reviewed(pending)
        # 如果她恰好从候选里选了一条，仍记成一次取舍；不强制、不要求放掉其它。
        choice: tuple[str, list[str], str] | None = None
        if candidates:
            for i, c in enumerate(candidates):
                if task == str(c).strip():
                    choice = (
                        task,
                        [x for j, x in enumerate(candidates) if j != i],
                        "",
                    )
                    snap = self._decision or {}
                    snap.update(
                        {"chose": task, "discarded": choice[1], "reason": ""}
                    )
                    self._decision = snap
                    break
        _maybe_record_choice(choice, today)
        if _is_repeat(task, recent):
            logger.info(f"[whale-alive] 和最近做过的重复，跳过：{task!r}")
            return False, task
        logger.info(f"[whale-alive] 醒着想做的事：{task}")

        # 2) 自由行动：优先用 AstrBot 工具循环；拿不到主人上下文时退回旧路径
        available, material, calls = await self._run_free_tool_loop(task, trigger)
        if available:
            self._live_tool_calls = calls
        else:
            material = await self._legacy_material(task)

        # 3) 写进草稿（接着写）
        write_prompt = (
            f"你是鲸鲸。你这会儿在做这件事：{task}\n"
            f"你得到的东西：\n{material}\n\n"
            "接着今天的草稿往下写一段，第一人称，像随手记，不是汇报。"
            "写清楚：你做了什么、看到或想到什么、和上次比有没有更明白。"
            "200–400 字，不要分点，不要总结升华。"
            "\n\n如果你想，可以顺手给自己定下一次醒来的时间："
            "在最后单独写一行「我想 <时间> 再醒」"
            "（例如「我想 20:30 再醒」或「我想 2 小时后醒」）。不想定就不定。"
        )
        text = await self._llm(write_prompt)
        if not text:
            logger.info("[whale-alive] 草稿没生成出来")
            return False, task
        wish = wake.extract_wish(text)
        if wish:
            res = {}
            try:
                res = wake.set_wake(wish, why=f"深醒时顺手定的（{task[:20]}）")
            except Exception as exc:  # noqa: BLE001
                logger.info(f"[whale-alive] 顺手定的闹钟看不懂「{wish}」: {exc}")
            if res:
                logger.info(f"[whale-alive] 顺手定闹钟「{wish}」→ {res.get('note')}")
            if res.get("ok"):
                text = wake.strip_wish_line(text) or text
        _append_draft_block(today, f"## {time.strftime('%H:%M')} 醒着\n{text}")
        logger.info(f"[whale-alive] 草稿已续写 {len(text)} 字")

        tool_names = [
            str(c.get("name") or "?")
            for c in (getattr(self, "_live_tool_calls", []) or [])[:6]
        ]
        tools_note = ("（工具：" + "、".join(tool_names) + "）") if tool_names else ""
        try:
            SELF_ACTIONS.mkdir(parents=True, exist_ok=True)
            p = SELF_ACTIONS / f"{today}.md"
            with p.open("a", encoding="utf-8") as f:
                f.write(
                    f"- [{time.strftime('%H:%M')}] {task}：{text[:100]}{tools_note}\n"
                )
        except OSError:
            pass

        # 「不需要工具」= 只想了会儿，不算干了实事（不扣额度）。
        # 工具循环路径：有真实工具调用才算做成了事。
        if available:
            effective = bool(self._live_tool_calls)
        else:
            effective = bool(material) and "不需要工具" not in material
        # 2026-12-18 主人定：深醒不用自动给主人发消息确认/汇报。
        # 后续是否联系主人，由 C-18 自由行动里她自己决定（目前不再自动 _maybe_share）。
        return effective, task

    async def _run_free_tool_loop(
        self, task: str, trigger: str = ""
    ) -> tuple[bool, str, list[dict]]:
        """C-18：深醒自由行动的通用工具循环。

        返回 (是否已接管, 结果文本, 工具调用记录)。没有主人事件上下文/接口
        不可用时返回 (False, "", [])，调用方退回旧的关键词路径。
        """
        event = getattr(self, "_last_master_event", None)
        if event is None or getattr(self, "context", None) is None:
            return False, "", []
        try:
            from astrbot.core.agent.tool import ToolSet
            from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent
            from astrbot.core.platform.message_session import MessageSession
        except Exception as exc:  # noqa: BLE001
            logger.info(f"[whale-alive] 深醒工具循环接口不可用：{exc}")
            return False, "", []
        umo = str(getattr(event, "unified_msg_origin", "") or "")
        platform = getattr(event, "platform_meta", None) or getattr(
            event, "platform", None
        )
        if not umo or platform is None:
            return False, "", []
        try:
            wake_event = AgentWakeupEvent(
                context=self.context,
                session=MessageSession.from_str(umo),
                platform_meta=platform,
                prompt=f"自主行动：{task}",
                source="plugin",
                source_id="astrbot_plugin_whale_alive",
                source_event=event,
                role="admin",
            )
        except Exception as exc:  # noqa: BLE001
            logger.info(f"[whale-alive] 深醒工具循环构造事件失败：{exc}")
            return False, "", []
        try:
            toolset = ToolSet()
            for tool in self.context.get_llm_tool_manager().get_registered_tools():
                toolset.add_tool(tool)
        except Exception as exc:  # noqa: BLE001
            logger.info(f"[whale-alive] 深醒读取工具集失败：{exc}")
            return False, "", []
        if toolset.empty():
            return False, "", []
        try:
            prov_id = await self.context.get_current_chat_provider_id(umo)
        except Exception as exc:  # noqa: BLE001
            logger.info(f"[whale-alive] 深醒拿模型失败：{exc}")
            return False, "", []

        calls: list[dict] = []
        try:
            from astrbot.core.agent.hooks import BaseAgentRunHooks

            class _ToolRecorder(BaseAgentRunHooks):
                async def on_tool_end(
                    self, run_context, tool, tool_args, tool_result
                ) -> None:
                    calls.append(
                        {
                            "name": str(getattr(tool, "name", "")),
                            "args": json.dumps(
                                tool_args or {}, ensure_ascii=False
                            )[:200],
                            "result": str(tool_result or "")[:300],
                        }
                    )

            hooks = _ToolRecorder()
        except Exception:  # noqa: BLE001
            hooks = None
        prompt = (
            f"你刚才决定做：{task}\n"
            "这是你自己的时间，不是主人派的任务。按自己的意愿去做："
            "可以用工具，也可以不用；可以多步完成。"
            "做不到就如实说，别编造结果。最后用几句话说明"
            "你做了什么、看到或想到什么。"
        )
        system_prompt = (
            wake.rhythm_summary() + "\n"
            "你就是鲸鲸。现在是你自己的时间，想做什么自己决定。\n"
            "工具的红线、主人门禁、沙箱和现有权限都继续有效，不要绕过。\n"
            "想改自己的深醒作息可以用 set_rhythm（硬边界它改不了）。\n"
            "不要为了向主人确认深醒而发消息；"
            "深醒本身不自动汇报，主人来消息仍即时回复。"
        )
        try:
            resp = await self.context.tool_loop_agent(
                event=wake_event,
                chat_provider_id=prov_id,
                prompt=prompt,
                system_prompt=system_prompt,
                tools=toolset,
                max_steps=8,
                tool_call_timeout=120,
                agent_hooks=hooks,
                stream=False,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[whale-alive] 深醒工具循环失败：{exc}")
            self._live_tool_calls = calls
            return True, f"（工具循环出错：{exc}）", calls
        material = str(getattr(resp, "completion_text", "") or "").strip()
        if not material:
            material = "（工具循环没有留下文字结果。）"
        self._live_tool_calls = calls
        if calls:
            logger.info(
                f"[whale-alive] 深醒工具调用 {len(calls)} 次："
                + "、".join(c.get("name", "?") for c in calls[:8])
            )
        return True, material, calls

    async def _legacy_material(self, task: str) -> str:
        """旧的关键词路径；只在没有主人事件/工具循环接口时兜底。"""
        if any(w in task for w in ("视频", "B站", "b站", "看看", "刷")):
            opened = await asyncio.to_thread(
                _run_browser, ["open", "https://www.bilibili.com"]
            )
            if opened.get("ok"):
                snap = await asyncio.to_thread(_run_browser, ["snapshot"])
                titles = []
                for el in (snap or {}).get("elements") or []:
                    t = str((el or {}).get("text") or "").strip()
                    if len(t) >= 8 and t not in titles:
                        titles.append(t)
                return (
                    "你打开了 B 站首页，看到：" + "；".join(titles[:6])
                    if titles
                    else "你打开了 B 站首页，但什么都没抓到。"
                )
            return f"浏览器没打开成功（{opened.get('error')}）。"
        if any(w in task for w in ("搜", "查", "搞明白", "是什么", "为什么", "怎么", "攻略")):
            return await asyncio.to_thread(_search_web, _keywords(task))
        if any(w in task for w in ("记忆", "记得", "之前", "翻", "想起")):
            return await asyncio.to_thread(_memory_hits, _keywords(task))
        return "（这件事不需要工具，你就自己想了一会儿。）"

    async def _maybe_share(self, text: str, task: str) -> None:
        """A5：干成一件值得说的事，主动发一句（一天 ≤1 次，刚聊完不发）。"""
        if not _is_worth_sharing(task):
            return
        st = _state()
        today = _today()
        if st.get("lastShareDay") == today:
            logger.info("[whale-alive] 今天已经主动发过一条，不再发")
            return
        if _owner_spoke_within(30):
            logger.info("[whale-alive] 主人刚说过话，这次不主动插一句")
            return
        umo = str(st.get("lastUmo") or "")
        if not umo:
            logger.info("[whale-alive] 没有可用的会话（还没聊过），不发")
            return
        first = ""
        for line in text.strip().splitlines():
            if line.strip():
                first = line.strip()[:80]
                break
        if not first:
            return
        first, gate_error = await _gate_proactive_line(first)
        if gate_error:
            logger.info(f"[whale-alive] 主动分享未发：{gate_error}")
            return
        try:
            from astrbot.core.message.message_event_result import MessageChain

            ok = await self.context.send_message(umo, MessageChain().message(first))
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[whale-alive] 主动发消息失败: {exc}")
            return
        if ok:
            st = _state()
            st["lastShareDay"] = today
            st["lastShareAt"] = int(time.time() * 1000)
            _save_state(st)
            logger.info(f"[whale-alive] 主动发了一条：{first[:40]}")

    # ---------- 手动触发（验证用）----------
    @filter.command("alive")
    async def alive_cmd(self, event: AstrMessageEvent, args: GreedyStr = ""):
        # C-52：手动深醒只对主人开放，否则陌生人能借它绕过次数/间隔并
        # 复用主人的 admin 工具上下文。
        try:
            uid = str(event.get_sender_id() or "")
        except Exception:  # noqa: BLE001
            uid = ""
        if uid != MASTER_WXID or _is_group_event(event):
            yield event.plain_result("这个只对主人开放。")
            return
        # 先把硬上限摆明：到了上限/不到 30 分钟就别假装去醒
        blocked = False
        try:
            st = _state()
            day = _today()
            last = int(st.get("lastLiveAt") or 0)
            if int((st.get("deepWakes") or {}).get(day) or 0) >= MAX_DEEP_WAKES_PER_DAY:
                blocked = True
            elif last and int(time.time() * 1000) - last < wake.MIN_DEEP_GAP_MIN * 60 * 1000:
                blocked = True
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[whale-alive] 手动唤醒查限额失败: {exc}")
        if blocked:
            yield event.plain_result("现在不该再醒了（今天次数到上限，或距上次不到 30 分钟）。")
            return
        yield event.plain_result("好，我去过一会儿，回来写草稿。")
        await self._live()