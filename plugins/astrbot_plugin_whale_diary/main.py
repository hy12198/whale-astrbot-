"""鲸鲸的日记与记忆（第 1-2 步）。

理论依据见 docs/鲸鲸-日记与记忆机制设计.md：
  不是按“信息熵”筛，是按三维显著性筛：
    salience = 0.40*情感强度 + 0.35*自我相关 + 0.25*叙事连接

做的事：
  1. 每轮对话结束后，把这一轮记成一条 memory_unit，并算三维分数
  2. /diary 用今天的记忆单元生成第一人称叙事日记（调宿主 LLM）
  3. /diary list 看记忆单元和分数
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
import time
import uuid
from pathlib import Path

from astrbot.api import logger, star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest

DATA_DIR = Path(__file__).parent / "data"
DB_FILE = DATA_DIR / "memory.db"
PROMISES_FILE = Path(r"D:\whale-astrbot\pending-promises.json")

MASTER_WXID = "wxid_c5jpthmgpy6222"
OWNER_PRIVATE_TAIL = f"wechat:private:{MASTER_WXID}"
OWNER_SESSION_LIKE = f"%!{OWNER_PRIVATE_TAIL}"
OWNER_MIGRATED_SESSION = f"migrated:{MASTER_WXID}"
OWNER_SESSION_COND = "(session LIKE ? OR session = ? OR session = ?)"
OWNER_SESSION_ARGS = (OWNER_SESSION_LIKE, OWNER_PRIVATE_TAIL, OWNER_MIGRATED_SESSION)
OWNER_SESSION_COND_M = "(m.session LIKE ? OR m.session = ? OR m.session = ?)"


def _is_master(event) -> bool:
    """C-52：日记/承诺/稳定事实只给主人看，陌生人不许偷看，也不许写进她的日记。"""
    try:
        return str(event.get_sender_id() or "") == MASTER_WXID
    except Exception:  # noqa: BLE001
        return False


def _is_owner_session(session) -> bool:
    """C-57：精确的主人私聊会话。

    只认 `wechat:private:<主人wxid>`（带不带平台前缀都行）和迁移旧数据
    `migrated:<主人wxid>`；care:/ask_/v_/probe_/测试后缀以及群聊全部排除。
    """
    s = str(session or "")
    return (
        s == OWNER_PRIVATE_TAIL
        or s.endswith("!" + OWNER_PRIVATE_TAIL)
        or s == OWNER_MIGRATED_SESSION
    )


def _is_group_event(event) -> bool:
    """C-57：群聊事件不注入整块私人日记（AstrBot 统一用 GroupMessage 标记群会话）。"""
    try:
        return "GroupMessage" in str(getattr(event, "unified_msg_origin", "") or "")
    except Exception:  # noqa: BLE001
        return False

# H-1（2026-12-14）：日记要从「今天聊了什么」改成「她这一天怎么过的」。
# 素材不在 memory.db 里——在别处：草稿纸（她醒着时自己写的）、B 站首页刷到什么、
# 心愿（她自己冒出来的「我想…」）、情绪事件、身体节律。
DRAFT_DIR = Path(r"D:\DeepSeekHarness\memory\草稿")
# T-1/T-2 的程序时间线：日记生成时当事实核对素材用（不用于聊天注入）
TIMELINE_DIR = Path(r"D:\DeepSeekHarness\memory\timeline")
_TODAY_DIARY_WORDS = (
    "日记",
    "心情",
    "情绪",
    "感觉",
    "今天过得",
    "今天怎么过",
    "今天怎么样",
    "今天咋样",
)


def _asks_for_today_diary(prompt: str) -> bool:
    """今天的日记只在被问到时注入；默认给昨天那篇已定稿的。"""
    low = str(prompt or "")
    if "昨天" in low and "今天" not in low:
        return False
    return any(w in low for w in _TODAY_DIARY_WORDS)


def _machine_timeline_text(day: str) -> str:
    """读 T-1 程序写的当天时间线（只给日记生成核对事实，不写进聊天 prompt）。"""
    try:
        raw = (TIMELINE_DIR / f"{day}.md").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    lines = [
        ln.strip()
        for ln in raw.splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]
    return "\n".join(lines)[:1500]
BILI_STATE = Path(
    r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_bili_browse\data\state.json"
)
SHARE_STATE = Path(
    r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_daily_share\data\state.json"
)
WANTS_FILE = Path(
    r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_whale_wants\data\wants.json"
)
EMOTION_FILE = Path(
    r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_whale_emotion\data\emotion-state.json"
)
DIARY_ARCHIVE = Path(r"D:\DeepSeekHarness\memory\日记")
# 日记写完时把当天收尾的情绪留在这一份里，第二天再拿出来（情绪余波）
MOOD_FILE = DATA_DIR / "diary-mood.json"
# H-2：稳定事实卡。常例/外号/生日这类事不该靠 2-gram 相似度碰运气——
# 检索没召回就等于「她真的不知道」，同一题就会时好时坏。
STABLE_FACTS_FILE = Path(
    r"D:\whale-astrbot\plugins\astrbot_plugin_whale_diary\stable-facts.json"
)
# T-1：驱动路径（日记/周记/月记）没有工具调用，她写的「我想 X 再醒」落这里，
# whale_alive 的主循环会取走并按边界校验。
WAKE_WISH_INBOX = Path(r"D:\whale-astrbot\state\wake-wishes.jsonl")
_WISH_LINE_RE = re.compile(
    r"^\s*我想\s*(?:在|到)?\s*(.+?)\s*(?:再)?醒(?:来)?\s*[吧啊]?\s*[。.!！]?\s*$"
)


def _note_wake_wish(text: str, source: str, record: bool = True) -> str:
    """把她顺手写的「我想 X 再醒」交给闹钟，并从正文里去掉这一行。

    C-57：补写历史日记时 record=False —— 仍然去掉那一行，但不能让几天前的
    旧愿望现在去定闹钟。
    """
    found = ""
    kept: list[str] = []
    for line in str(text or "").splitlines():
        m = _WISH_LINE_RE.match(line)
        if m:
            when = m.group(1).strip()
            if when and when not in ("现在", "马上", "立刻"):
                found = when
                continue
        kept.append(line)
    if not found:
        return text
    if record:
        try:
            WAKE_WISH_INBOX.parent.mkdir(parents=True, exist_ok=True)
            with WAKE_WISH_INBOX.open("a", encoding="utf-8") as f:
                f.write(
                    json.dumps(
                        {
                            "when": found,
                            "text": found,
                            "source": source,
                            "why": f"{source}里顺手定的",
                            "at": int(time.time() * 1000),
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )
        except OSError:
            return text
    return "\n".join(kept).strip()

EMOTION_WORDS = (
    "开心", "难过", "烦", "气", "委屈", "慌", "怕", "累", "喜欢", "讨厌",
    "破防", "无语", "笑死", "哭", "心动", "炸毛", "心疼", "感动", "失落",
    "焦虑", "压力", "舒服", "安心", "犯困", "饿", "想", "急",
)
SELF_WORDS = (
    "我", "你", "我们", "觉得", "认为", "在意", "喜欢", "讨厌", "决定",
    "答应", "想", "打算", "会不会", "要不要", "怕",
)
RELATION_WORDS = ("主人", "鲸鲸", "她", "他", "你", "我们", "一起", "陪")


def _init_db() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_FILE, timeout=10)
    con.execute(
        """CREATE TABLE IF NOT EXISTS memory_units (
            id TEXT PRIMARY KEY,
            at INTEGER,
            session TEXT,
            day TEXT,
            user_msg TEXT,
            reply TEXT,
            faces TEXT,
            salience TEXT,
            total REAL,
            source TEXT
        )"""
    )
    con.execute(
        "CREATE TABLE IF NOT EXISTS diary_entries (day TEXT PRIMARY KEY, text TEXT, written_at INTEGER)"
    )
    con.commit()
    return con


def _score(user_msg: str, reply: str, emotion_intensity: float, recent_words: set[str]) -> dict:
    text = f"{user_msg} {reply}"
    arousal = 3.0 + 1.5 * sum(1 for w in EMOTION_WORDS if w in text) + 4.0 * emotion_intensity
    arousal = min(10.0, round(arousal, 1))

    self_rel = 3.0 + 0.8 * sum(1 for w in SELF_WORDS if w in user_msg)
    self_rel = min(10.0, round(self_rel, 1))

    bigrams = {text[i : i + 2] for i in range(max(0, len(text) - 1))}
    conn = 3.0 + min(6.0, 0.6 * len(bigrams & recent_words))
    conn = min(10.0, round(conn, 1))

    total = round(0.40 * arousal + 0.35 * self_rel + 0.25 * conn, 2)
    return {
        "emotional_arousal": arousal,
        "self_relevance": self_rel,
        "narrative_connectivity": conn,
        "total": total,
    }


def _recent_words(con: sqlite3.Connection, limit: int = 5) -> set[str]:
    rows = con.execute(
        "SELECT user_msg, reply FROM memory_units WHERE "
        + OWNER_SESSION_COND
        + " ORDER BY at DESC LIMIT ?",
        (*OWNER_SESSION_ARGS, limit),
    ).fetchall()
    words: set[str] = set()
    for user_msg, reply in rows:
        text = f"{user_msg} {reply}"
        words |= {text[i : i + 2] for i in range(max(0, len(text) - 1))}
    return words


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:  # noqa: BLE001
        return {}


def _safe_float(value, default: float = 0.0) -> float:
    """JSON 里的数字可能是字符串/None/脏值——别让它把一个钩子带崩（Q-1）。"""
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _emotion_intensity() -> float:
    try:
        return float(_read_json(EMOTION_FILE).get("intensity") or 0.3)
    except Exception:  # noqa: BLE001
        return 0.3


def _facts_for(query: str) -> list[str]:
    """稳定事实：问句命中 keys 就把那条摆出来（H-2 回答骨架的数据层）。"""
    q = str(query or "")
    if not q:
        return []
    out: list[str] = []
    for f in _read_json(STABLE_FACTS_FILE).get("facts") or []:
        # Q-5：单字 key 命中面太宽（「班」会中「班长/上班」）——少于 2 字直接跳过
        keys = [str(k) for k in (f.get("keys") or []) if len(str(k)) >= 2]
        if not any(k in q for k in keys):
            continue
        text = str(f.get("text") or "").strip()
        if text and text not in out:
            out.append(text)
    return out


def _emotion_events_for(day: str) -> list[tuple[str, int]]:
    """某一天她心里冒出来过的情绪（按次数排，来自情绪插件 history）。

    2026-12-14 23:20 发现：底色（baseline）几乎从不切换（切换阈值高、衰减快），
    所以 diary-mood.json 永远是「平静 0.3」——「余波」等于没有。改成以 history 为准。
    """
    if not day:
        return []
    st = _read_json(EMOTION_FILE)
    counts: dict[str, int] = {}
    for h in st.get("history") or []:
        at = h.get("at")
        if not at:
            continue
        try:
            d = time.strftime("%Y-%m-%d", time.localtime(int(at) / 1000))
        except (TypeError, ValueError, OSError):
            continue
        if d != day:
            continue
        emo = str(h.get("emotion") or "").strip()
        if emo:
            counts[emo] = counts.get(emo, 0) + 1
    return sorted(counts.items(), key=lambda x: (-x[1], x[0]))


def _current_emotion() -> dict:
    """当下情绪（baseline/强度/为什么），拿不到就是空。"""
    st = _read_json(EMOTION_FILE)
    if not st:
        return {}
    base = str(st.get("baseline") or "")
    if not base:
        return {}
    why = ""
    for h in reversed(st.get("history") or []):
        if h.get("emotion") == base and h.get("why"):
            why = str(h["why"])
            break
    return {
        "baseline": base,
        "intensity": round(_safe_float(st.get("intensity"), 0.0), 2),
        "why": why,
    }


def _hhmm(ms) -> str:
    try:
        return time.strftime("%H:%M", time.localtime(int(ms) / 1000))
    except (TypeError, ValueError, OSError):
        return ""


# B 站快照里混着播放量/时长这种噪声（"186.8万 1338 08:12"），当标题用会毁了素材
_BILI_NOISE = re.compile(r"^\s*[\d.]+\s*万?\s+\d+\s+\d{1,2}:\d{2}\s*$")
# 验收脚本（memory_acceptance.py）用主人身份跑题，会把探测句写进草稿的
# 「主人留言」区。日记读草稿时必须把它们当没看见，否则她的一天里全是「测试去重」。
_PROBE_LINE = re.compile(
    r"^(\[文本\]|[\d\s,，.、]+|测试.*|test.*|TEST.*|\d+\s*)$"
)


def _in_diary_window(now) -> bool:
    """自动写当天日记的时间窗（本地时间）。

    2026-12-14：原来是「21:30–21:59」，22:00 之后的对话既进不了今天的日记
    （已经写完了）也进不了明天的日记（明天的只取 day=明天）。按主人要求
    延长到 23:30——电脑长时间不关机，晚间的对话也能收进她的一天。
    """
    h, m = int(now.tm_hour), int(now.tm_min)
    if h == 21 and m >= 30:
        return True
    if h == 22:
        return True
    if h == 23 and m <= 30:
        return True
    return False


def _latest_source_ms(day: str, con: sqlite3.Connection) -> int:
    """今天素材里最新的一处时间：记忆单元 + 草稿文件（她醒着写的）。

    2026-12-15：以前只看 memory_units 的 MAX(at)——她醒着写草稿不会产生记忆单元，
    所以 21:41 那种草稿不会被算成「有新东西」，日记就不重写。现在草稿的 mtime
    也算进来；没有草稿就当没有。
    """
    latest = 0
    try:
        row = con.execute(
            "SELECT MAX(at) FROM memory_units WHERE day=? AND " + OWNER_SESSION_COND,
            (day, *OWNER_SESSION_ARGS),
        ).fetchone()
        if row and row[0]:
            latest = int(row[0])
    except Exception:  # noqa: BLE001
        pass
    try:
        mtime = int((DRAFT_DIR / f"{day}.md").stat().st_mtime * 1000)
        latest = max(latest, mtime)
    except OSError:
        pass
    # C-57：B 站、心愿、共享、情绪这些源文件的更新时间也算“今天有新素材”。
    # 以前只看 memory_units + 草稿，无对话/草稿但只有 B 站或晚到情绪的日子
    # 永远不会触发日记重写。timeline 目录暂时不计（每 30 分钟都会变，防抖不足）。
    for path in (BILI_STATE, WANTS_FILE, SHARE_STATE, EMOTION_FILE):
        try:
            latest = max(latest, int(path.stat().st_mtime * 1000))
        except OSError:
            pass
    return latest


def _is_probe_line(text: str) -> bool:
    t = (text or "").strip()
    return (not t) or bool(_PROBE_LINE.match(t))


def parse_draft(text: str) -> dict:
    """把草稿纸拆成「别人来找过我的痕迹」和「我自己写的」。

    草稿格式（whale_alive 写的）：
        ## 主人留言
        - 10:10 主人：……
        ## 10:10 醒着
        （她自己写的一段）
    """
    owner: list[tuple[str, str]] = []
    mine: list[tuple[str, str]] = []
    if not text:
        return {"owner": owner, "mine": mine}

    m = re.search(r"##\s*主人留言\s*\n(.*?)(?=\n##\s|\Z)", text, re.S)
    if m:
        for raw in m.group(1).splitlines():
            mm = re.match(r"\s*-\s*(\d{1,2}:\d{2})\s*主人[：:]\s*(.*)$", raw)
            if not mm:
                continue
            body = mm.group(2).strip()
            if _is_probe_line(body):
                continue
            owner.append((mm.group(1), body))

    heads = list(re.finditer(r"^##\s*(\d{1,2}:\d{2})\s*(?:醒着|自由时间)\s*$", text, re.M))
    for i, h in enumerate(heads):
        start = h.end()
        end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
        body = text[start:end]
        nxt = re.search(r"\n##\s", body)
        if nxt:
            body = body[: nxt.start()]
        body = body.strip()
        if body:
            mine.append((h.group(1), body))
    return {"owner": owner, "mine": mine}


def _bili_titles(day: str) -> list[str]:
    """那天刷 B 站刷到的标题（挑前 5 条，去掉播放量噪声）。"""
    raw = _read_json(BILI_STATE)
    out: list[str] = []
    for rnd in raw.get("rounds") or []:
        stamp = _hhmm(rnd.get("at"))
        if not stamp or time.strftime("%Y-%m-%d", time.localtime(int(rnd.get("at")) / 1000)) != day:
            continue
        picked = []
        for v in rnd.get("videos") or []:
            t = str((v or {}).get("title") or "").strip()
            if not t or _BILI_NOISE.match(t) or t in picked:
                continue
            picked.append(t[:40])
            if len(picked) >= 5:
                break
        if picked:
            out.append(f"{stamp} 刷到：" + " / ".join(picked))
    return out


def _body_events(day: str) -> list[str]:
    """那天身体和情绪上的动静（饿/困/烦…），时间戳来自她自己的状态机。"""
    st = _read_json(EMOTION_FILE)
    out: list[str] = []
    for h in st.get("history") or []:
        at = h.get("at")
        if not at:
            continue
        stamp = _hhmm(at)
        if not stamp or time.strftime("%Y-%m-%d", time.localtime(int(at) / 1000)) != day:
            continue
        why = str(h.get("why") or "").strip()
        emo = str(h.get("emotion") or "").strip()
        if emo and why:
            out.append(f"{stamp} {why}（{emo}）")
        elif emo:
            out.append(f"{stamp} {emo}")
    return out[-6:]


def _wants_that_day(day: str) -> list[str]:
    out: list[str] = []
    for it in _read_json(WANTS_FILE).get("items") or []:
        at = it.get("createdAt")
        if not at:
            continue
        try:
            made = time.strftime("%Y-%m-%d", time.localtime(int(at) / 1000))
        except (TypeError, ValueError, OSError):
            continue
        if made != day:
            continue
        text = str(it.get("text") or "").strip()
        if not text:
            continue
        status = str(it.get("status") or "")
        mark = "（真去做了）" if status == "done" else "（只想了一下）"
        out.append(f"{_hhmm(at)} 你自己冒出个念头：{text[:50]}{mark}")
    return out


def _shared_that_day(day: str) -> list[str]:
    st = _read_json(SHARE_STATE)
    at = st.get("lastPostAt")
    if not at:
        return []
    try:
        if time.strftime("%Y-%m-%d", time.localtime(float(at))) != day:
            return []
    except (TypeError, ValueError, OSError):
        return []
    videos = [str(v)[:40] for v in (st.get("videos") or []) if str(v).strip()]
    if not videos:
        return []
    return [f"{_hhmm(float(at) * 1000)} 你翻到这些： " + " / ".join(videos[:4])]


def build_timeline(day: str, con: sqlite3.Connection, draft_text: str = "") -> tuple[str, str]:
    """拼出「她的一天」素材。返回 (时间线正文, 来人记录)。"""
    draft = parse_draft(draft_text)
    rows: list[tuple[str, str]] = []

    for stamp, body in draft["mine"]:
        rows.append((stamp, f"你自己写的：{body[:400]}"))
    for line in _bili_titles(day):
        rows.append((line[:5], line[6:]))
    for line in _shared_that_day(day):
        rows.append((line[:5], line[6:]))
    for line in _wants_that_day(day):
        rows.append((line[:5], line[6:]))
    for line in _body_events(day):
        rows.append((line[:5], line[6:]))
    rows.sort(key=lambda x: x[0])
    timeline = "\n".join(f"{stamp} {body}" for stamp, body in rows)

    # 来人记录：只说「几点到几点、说了几句、最后说了什么」，不复述对话
    try:
        cnt, first, last = con.execute(
            "SELECT COUNT(*), MIN(at), MAX(at) FROM memory_units WHERE day=? AND "
            + OWNER_SESSION_COND,
            (day, *OWNER_SESSION_ARGS),
        ).fetchone()
    except Exception:  # noqa: BLE001
        cnt, first, last = 0, 0, 0
    came = ""
    if cnt:
        tail = [
            str(u or "")[:40]
            for u, in con.execute(
                "SELECT user_msg FROM memory_units WHERE day=? AND "
                + OWNER_SESSION_COND
                + " ORDER BY at DESC LIMIT 3",
                (day, *OWNER_SESSION_ARGS),
            ).fetchall()
        ]
        tail = [t for t in tail if not _is_probe_line(t)]
        came = (
            f"{_hhmm(first)}–{_hhmm(last)} 有人来找你说过话，一共 {cnt} 句。"
            + ("最后几句是：" + " / ".join(reversed(tail)) if tail else "")
        )
    return timeline, came


def _diary_prompt(
    day: str,
    timeline: str,
    came: str,
    prev_tail: str,
    machine_timeline: str = "",
) -> str:
    """「她的一天」的写法（提示词层，不是代码层的事）。"""
    parts = [
        f"你要写 {day} 这一天的日记。这份日记不发给人看，只留给你自己翻。",
        "写的是「你这一天怎么过的」，不是「今天聊了什么」。",
        "",
        "【你这一天实际发生的事（按时间）】",
        timeline or "（今天几乎什么都没发生：没醒过、没刷过、也没写过东西。）",
    ]
    if machine_timeline:
        parts += [
            "",
            "【程序记的当天时间线（事实，只用来核对；不要复述成第二份时间表）】",
            machine_timeline,
        ]
    if came:
        parts += ["", "【今天有人来过】", came]
    else:
        parts += ["", "【今天有人来过】", "没有人来找你，一整天都是你自己的。"]
    if prev_tail:
        parts += ["", "【昨天你日记的结尾】", prev_tail]
    parts += [
        "",
        "怎么写：",
        "- 从你醒来的那一刻写起；一天里有大段空掉的时间，别把每一刻都填满。",
        "- 你的身体是真的：困、饿、发懒、坐久了腰沉。该写就写进去。",
        "- 有人来过就写一句；今天没人来，就一个人过完这一天，别为了有内容硬拉谁进来。",
        "- 写你停下来的那一瞬、改主意的那一下、还没想明白的那半句。",
        "- 别复述素材里的原句，也别复述聊天内容。",
        "- 上面的程序时间线只用来核对事实（几点醒/没醒、空白、未读几条）；"
        "写日记时不要复述它，不要写成时间表，写这些事对你意味着什么。",
        "- 不总结、不升华、不列点、不写「今天学到了」，也别写「希望明天」。",
        "- 300 字左右，可以更短；允许只写一件小事。",
        "",
        "直接写正文，不要标题、不要日期。",
        "",
        "如果你想，可以顺手给自己定下一次醒来的时间："
        "在最后单独写一行「我想 <时间> 再醒」（例如「我想 20:30 再醒」）。"
        "不想定就不定。",
    ]
    return "\n".join(parts)


# 单字匹配要滤掉的虚词（不然「的了吗是我你」这种每个字都命中）
STOP_CHARS = set("的了呢吗啊吧是在有和就都也不我你他她它这那个们么什怎为要会能可以好没对说想")


def _char_set(text: str) -> set[str]:
    """参与单字匹配的字：去掉虚词和标点。

    标点必须滤掉——「？」在查询里出现、在任何记忆里都不出现，
    IDF 会把它算成最稀有的字，权重直接吃掉整句。
    """
    return {
        c
        for c in text
        if c not in STOP_CHARS and (c.isalnum() or "\u4e00" <= c <= "\u9fff")
    }


_VEC_CACHE: dict[str, tuple[float, list[float]]] = {}
VEC_TTL = 600
VEC_KEY_FILE = Path(r"D:\\whale-astrbot\\.glm-key")
VEC_URL = "https://open.bigmodel.cn/api/paas/v4/embeddings"
VEC_MODEL = "embedding-3"


def _embed_query(text: str) -> list[float] | None:
    """查询向量（10 分钟缓存）；没 key / 失败返回 None。"""
    import json as _json
    import time as _time

    q = str(text or "").strip()[:300]
    if not q:
        return None
    hit = _VEC_CACHE.get(q)
    if hit and _time.time() - hit[0] < VEC_TTL:
        return hit[1]
    try:
        key = VEC_KEY_FILE.read_text(encoding="ascii").strip()
    except OSError:
        return None
    if not key:
        return None
    try:
        import requests as _rq

        r = _rq.post(
            VEC_URL,
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json={"model": VEC_MODEL, "input": [q]},
            timeout=15,
        )
        if r.status_code != 200:
            return None
        data = r.json().get("data") or []
        vec = list(data[0]["embedding"]) if data else None
    except Exception:  # noqa: BLE001
        return None
    if not vec:
        return None
    if len(_VEC_CACHE) > 200:
        _VEC_CACHE.clear()
    _VEC_CACHE[q] = (_time.time(), vec)
    return vec


class Main(star.Star):
    def __init__(self, context: star.Context) -> None:
        self.context = context
        self.con = _init_db()
        self._task = None
        logger.info(f"[whale-diary] 记忆库 {DB_FILE}")

    @filter.on_astrbot_loaded()
    async def start_daily(self, *args, **kwargs) -> None:
        """每天 21:15 左右自动写一次日记（已经写过就跳过）。"""
        import asyncio

        if self._task is None:
            self._task = asyncio.create_task(self._daily_loop())
            logger.info("[whale-diary] 每日日记任务已启动")

    async def _daily_loop(self) -> None:
        import asyncio

        try:
            filled = await self._backfill_missing_diaries()
            if filled:
                logger.info(f"[whale-diary] 启动回填缺失日记：{', '.join(filled)}")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[whale-diary] 启动回填失败: {exc}")
        while True:
            try:
                now = time.localtime()
                today = time.strftime("%Y-%m-%d")
                if _in_diary_window(now):
                    # 今天素材里最新的一处（记忆或草稿）如果比日记新，就重写
                    last_at = _latest_source_ms(today, self.con)
                    diary = self.con.execute(
                        "SELECT written_at FROM diary_entries WHERE day=?", (today,)
                    ).fetchone()
                    diary_at = int((diary[0] if diary else 0) or 0)
                    if last_at > diary_at:
                        await self._write_diary()
                        logger.info(f"[whale-diary] 已自动写 {today} 日记")
                    else:
                        logger.info(f"[whale-diary] {today} 日记已是最新，跳过")
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[whale-diary] 自动日记失败: {exc}")
            await asyncio.sleep(300)

    async def _backfill_missing_diaries(self, now_s: float | None = None) -> list[str]:
        """C-57：启动时补写最近 7 天里缺失、且有素材的日记。

        只补已有日记之后的日子，且只在最近 7 天内；没有 diary_entries（新装）
        不补。顺序从旧到新，供后一天的 prev_tail 使用。
        """
        now = time.time() if now_s is None else float(now_s)
        try:
            row = self.con.execute("SELECT MIN(day) FROM diary_entries").fetchone()
            earliest = str((row[0] if row else "") or "")
        except Exception:  # noqa: BLE001
            earliest = ""
        if not earliest:
            return []
        filled: list[str] = []
        for offset in range(7, 0, -1):
            day = time.strftime("%Y-%m-%d", time.localtime(now - offset * 86400))
            if day < earliest:
                continue
            try:
                exists = self.con.execute(
                    "SELECT 1 FROM diary_entries WHERE day=?", (day,)
                ).fetchone()
            except Exception:  # noqa: BLE001
                exists = None
            if exists:
                continue
            try:
                text = await self._write_diary(day=day)
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[whale-diary] 回填 {day} 失败: {exc}")
                continue
            if text:
                filled.append(day)
        return filled

    async def _write_diary(self, day: str | None = None) -> str:
        """写「她的一天」，返回正文（可能为空）。

        2026-12-14 H-1：以前素材只有 memory_units（今天的对话），写出来的必然
        是「今天对话的总结」。现在素材来自草稿纸 + B 站 + 心愿 + 身体节律；
        对话只是「今天有人来过」这一行。没有对话的一天也能写。

        C-57：`day` 可指定历史日期（启动回填 / `/diary YYYY-MM-DD`）；历史日记
        不写今天的情绪余波，也不把旧作文里的「我想 X 再醒」现在变成闹钟。
        """
        today = time.strftime("%Y-%m-%d")
        target = day or today
        is_today = target == today
        try:
            draft_text = (DRAFT_DIR / f"{target}.md").read_text(
                encoding="utf-8", errors="replace"
            )
        except OSError:
            draft_text = ""
        timeline, came = build_timeline(target, self.con, draft_text)
        prev_tail = ""
        row = self.con.execute(
            "SELECT text FROM diary_entries WHERE day<? ORDER BY day DESC LIMIT 1", (target,)
        ).fetchone()
        if row and row[0]:
            lines = [l.strip() for l in str(row[0]).splitlines() if l.strip()]
            prev_tail = lines[-1][:80] if lines else ""
        if not timeline and not came:
            logger.info(f"[whale-diary] {target} 没有任何素材，不硬写")
            return ""
        machine_timeline = _machine_timeline_text(target)
        prompt = _diary_prompt(target, timeline, came, prev_tail, machine_timeline)
        try:
            umo = ""
            prov_id = await self.context.get_current_chat_provider_id(umo)
            resp = await self.context.llm_generate(
                chat_provider_id=prov_id, prompt=prompt
            )
            text = (getattr(resp, "completion_text", "") or "").strip()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[whale-diary] 生成失败: {exc}")
            return ""
        if not text:
            return ""
        text = _note_wake_wish(text, "日记", record=is_today)
        self.con.execute(
            "INSERT OR REPLACE INTO diary_entries VALUES (?,?,?)",
            (target, text, int(time.time() * 1000)),
        )
        self.con.commit()
        if is_today:
            self._save_mood(target)
        # 同步落盘到星汐档案根目录，让「她写的日记」和「微信日记」在一起
        try:
            out_dir = DIARY_ARCHIVE
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / f"{target}.md").write_text(
                f"# {target}\n\n{text}\n", encoding="utf-8"
            )
        except OSError as exc:
            logger.warning(f"[whale-diary] 落盘失败: {exc}")
        logger.info(f"[whale-diary] {target} 日记 {len(text)} 字（素材 {len(timeline)} 字）")
        return text

    def _save_mood(self, day: str) -> None:
        """把当天收尾的情绪留下来，第二天要接着用（情绪余波）。"""
        cur = _current_emotion()
        if not cur:
            return
        try:
            MOOD_FILE.parent.mkdir(parents=True, exist_ok=True)
            MOOD_FILE.write_text(
                json.dumps({"day": day, **cur}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError as exc:
            logger.warning(f"[whale-diary] 情绪余波没存下：{exc}")

    def _companion_gap(self, today: str) -> str:
        """距上次说话多久 + 上次聊到哪（H-1c 时间感）。

        她要能自然说出「你三天没来了」「你昨天不是说…吗」——这两句以前说不出来，
        因为她根本不知道「现在是隔了多久」。
        """
        try:
            cnt, first, last = self.con.execute(
                "SELECT COUNT(*), MIN(at), MAX(at) FROM memory_units "
                "WHERE day=? AND " + OWNER_SESSION_COND,
                (today, *OWNER_SESSION_ARGS),
            ).fetchone()
        except Exception:  # noqa: BLE001
            return ""
        cnt = int(cnt or 0)
        lines: list[str] = []
        if cnt:
            lines.append(f"今天主人来过（{_hhmm(first)}–{_hhmm(last)}，{cnt} 句）。")
        try:
            row = self.con.execute(
                "SELECT MAX(day) FROM memory_units WHERE day<? AND "
                + OWNER_SESSION_COND,
                (today, *OWNER_SESSION_ARGS),
            ).fetchone()
        except Exception:  # noqa: BLE001
            row = None
        prev_day = str((row[0] if row else "") or "")
        if prev_day:
            try:
                gap_days = int(
                    round(
                        (
                            time.mktime(time.strptime(today, "%Y-%m-%d"))
                            - time.mktime(time.strptime(prev_day, "%Y-%m-%d"))
                        )
                        / 86400
                    )
                )
            except (ValueError, OverflowError):
                gap_days = 0
            if cnt:
                lines.append(f"上一次是 {gap_days} 天前（{prev_day}）。")
            elif gap_days <= 1:
                lines.append("今天还没人来找你，上一次是昨天。")
            else:
                lines.append(f"你已经有 {gap_days} 天没跟主人说话了（上一次是 {prev_day}）。")
            try:
                tail = self.con.execute(
                    "SELECT user_msg FROM memory_units WHERE day=? AND "
                    + OWNER_SESSION_COND
                    + " ORDER BY total DESC LIMIT 2",
                    (prev_day, *OWNER_SESSION_ARGS),
                ).fetchall()
            except Exception:  # noqa: BLE001
                tail = []
            said = [str(m or "").strip()[:30] for (m,) in tail]
            said = [x for x in said if x and not _is_probe_line(x)]
            if said:
                lines.append("上次聊到：" + "；".join(reversed(said)) + "。")
        return "\n".join(lines)

    def _mood_carry(self, today: str) -> str:
        """昨天没散的那点情绪。拿不到 / 已经是今天的，就不注入。

        2026-12-14 23:20 发现：baseline 几乎从不切换（阈值高、衰减快），只靠
        diary-mood.json 会永远是「平静 0.3」。所以改成两条腿：昨天真正在
        history 里冒出来过的情绪（按次数）+ 收尾那一刻的底色快照。
        """
        try:
            yday = time.strftime(
                "%Y-%m-%d",
                time.localtime(time.mktime(time.strptime(today, "%Y-%m-%d")) - 86400),
            )
        except (ValueError, OverflowError):
            yday = ""
        events = _emotion_events_for(yday) if yday else []
        st = _read_json(MOOD_FILE)
        # 只认「昨天」的收尾快照：如果某天没写日记，diary-mood.json 会停在
        # 更早的日期；不能把前几天的情绪说成「昨天收尾的时候」。
        snap_ok = (
            bool(st)
            and bool(yday)
            and str(st.get("day")) == yday
            and bool(st.get("baseline"))
        )
        if not snap_ok and not events:
            return ""
        parts: list[str] = []
        if snap_ok:
            why = str(st.get("why") or "").strip()
            parts.append(
                f"昨天收尾的时候你心里是「{st['baseline']}」"
                f"（强度 {_safe_float(st.get('intensity'), 0.0):.1f}）。"
            )
            if why:
                parts.append(f"记着是因为「{why}」。")
        if events:
            top = "、".join(f"{e}×{n}" for e, n in events[:4])
            total = sum(n for _, n in events)
            parts.append(f"昨天你心里冒出来过 {total} 次情绪：{top}。")
        parts.append(
            "今天醒来这些还没完全散开——别一睁眼就假装没事，但也别一段话全在演它。"
        )
        return "".join(parts)

    @filter.on_decorating_result()
    async def record_turn(self, event: AstrMessageEvent) -> None:
        """每轮回复发送前记录。

        不用 after_message_sent：relay 架构下回复走 SSE，不经过 platform 发送，
        OnAfterMessageSentEvent 只有命令回复才会触发。
        """
        try:
            # 命令（/diary、/alive……）不是对话：AstrBot 匹配到命令时会写
            # parsed_params，看到它就跳过。否则会变成一条「主人说 diary /
            # 她回了日记」的假对话——2026-12-14 实锤（20:53 的 /diary 进了记忆）。
            if event.get_extra("parsed_params") is not None:
                return
        except Exception:  # noqa: BLE001
            pass
        # C-52：只记主人和她的对话。陌生人的消息不进 memory_units，否则会被
        # 当成「主人来过」写进日记/时间感，也等于让外人污染她的记忆。
        if not _is_master(event):
            return
        # C-57：只记主人的私聊会话。care:/ask_/probe_/测试会话是内部提示，不是
        # 主人说话；群聊也不记（否则内部提示会混进「你心里记着的事」，群消息还会污染记忆）。
        try:
            session = str(getattr(event, "unified_msg_origin", "") or "")
        except Exception:  # noqa: BLE001
            session = ""
        if not _is_owner_session(session):
            return
        try:
            user_msg = (event.get_message_str() or "").strip()
            result = event.get_result()
            reply = (result.get_plain_text() if result else "") or ""
        except Exception:  # noqa: BLE001
            return
        if not user_msg:
            return
        recent = _recent_words(self.con)
        sal = _score(user_msg, reply, _emotion_intensity(), recent)
        now = int(time.time() * 1000)
        day = time.strftime("%Y-%m-%d")
        faces = {
            "information": user_msg[:120],
            "thought": "",
            "feeling": "",
        }
        try:
            self.con.execute(
                "INSERT OR REPLACE INTO memory_units VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    uuid.uuid4().hex[:16],
                    now,
                    str(getattr(event, "unified_msg_origin", "")),
                    day,
                    user_msg[:500],
                    reply[:800],
                    json.dumps(faces, ensure_ascii=False),
                    json.dumps(sal, ensure_ascii=False),
                    sal["total"],
                    "chat",
                ),
            )
            self.con.commit()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[whale-diary] 写入失败: {exc}")

    def _search(
        self, query: str, limit: int = 4, days: int = 30, scan_cap: int = 2000
    ) -> list[tuple]:
        """检索 = 向量召回 + 关键词召回，向量优先。

        2026-12-13 M-1b：光靠 2-gram/单字对「近义改写」无解（问「改人设」、
        记忆里写「可以自己修改自己」）。`memory_vectors` 表存在时先走向量，
        失败/没表/没 key 就静默回退——不许因为检索层挂了把主流程带崩。
        """
        out: list[tuple] = []
        seen: set[tuple] = set()

        def _take(hits):
            for h in hits:
                key = (str(h[2]), re.sub(r"\s+", "", str(h[3] or ""))[:20])
                if key in seen:
                    continue
                seen.add(key)
                out.append(h)
                if len(out) >= limit:
                    return True
            return False

        # 关键词为主：实测「IDF 单字」比向量更准（向量在这批短对话上分数挤在
        # 0.49–0.52，12-12 那条 0.502 排第 3，前面是两句无关的情绪短句）。
        # 向量只在关键词一个都没召回时兜底，当第二层网。
        _take(self._search_keyword(query, limit=limit, days=days, scan_cap=scan_cap))
        if not out:
            try:
                _take(self._vector_hits(query, limit))
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[whale-diary] 向量兜底失败：{exc!r}")
        return out

    def _vector_hits(self, query: str, limit: int = 4) -> list[tuple]:
        """从 memory_vectors 里按余弦取 top；任何一步不可用都返回空。"""
        try:
            import numpy as np
        except ImportError:
            return []
        try:
            rows = self.con.execute(
                "SELECT v.unit_id, v.dim, v.vec FROM memory_vectors v "
                "JOIN memory_units m ON m.id=v.unit_id WHERE " + OWNER_SESSION_COND_M,
                OWNER_SESSION_ARGS,
            ).fetchall()
        except Exception:  # noqa: BLE001
            return []
        if not rows:
            return []
        qvec = _embed_query(query)
        if not qvec:
            return []
        ids: list[str] = []
        mats = []
        for uid, dim, blob in rows:
            v = np.frombuffer(blob, dtype=np.float32)
            if v.size:
                ids.append(uid)
                mats.append(v)
        if not mats:
            return []
        mat = np.vstack(mats)
        q = np.asarray(qvec, dtype=np.float32)
        mat = mat / (np.linalg.norm(mat, axis=1, keepdims=True) + 1e-9)
        q = q / (np.linalg.norm(q) + 1e-9)
        scores = mat @ q
        order = np.argsort(-scores)[: max(1, limit)]
        picked = [(ids[i], float(scores[i])) for i in order if scores[i] > 0.40]
        if not picked:
            return []
        res: list[tuple] = []
        for uid, score in picked:
            row = self.con.execute(
                "SELECT at, total, day, user_msg, reply FROM memory_units "
                "WHERE id=? AND " + OWNER_SESSION_COND,
                (uid, *OWNER_SESSION_ARGS),
            ).fetchone()
            if not row:
                continue
            at, total, day, user_msg, reply = row
            res.append((at, total, day, user_msg, f"{reply or user_msg or ''}"[:300]))
        return res

    def _search_keyword(
        self, query: str, limit: int = 4, days: int = 30, scan_cap: int = 2000
    ) -> list[tuple]:
        """按 2-gram 重叠 + salience 加权，跨天检索记忆单元。

        2026-12-13（任务书 C3）：以前 `LIMIT 300` 按时间倒序取最新 300 行，
        30 天 376 行时 11-18 永远进不了候选；而且只搜 user_msg，
        而「一周两瓶」是她自己说的（躺在 reply 里），搜不到。
        现在：取窗口内**全部**行（scan_cap 只是防爆上限，不是检索窗口），
        user_msg 与 reply 一起打分，返回真正命中的那一句。
        """
        q = re.sub(r"\s+", "", query or "")
        if len(q) < 2:
            return []
        qgrams = {q[i : i + 2] for i in range(len(q) - 1)}
        cutoff = int((time.time() - days * 86400) * 1000)
        rows = self.con.execute(
            "SELECT at, total, day, user_msg, reply FROM memory_units "
            "WHERE at>=? AND " + OWNER_SESSION_COND + " ORDER BY at DESC LIMIT ?",
            (cutoff, *OWNER_SESSION_ARGS, scan_cap),
        ).fetchall()
        scored: list[tuple[float, tuple]] = []
        # 只命中 1 个 bigram 也进候选（命中 1 个的降权到 0.6），
        # 否则「人设」这种单实词题永远召回不到 12-12 那条。
        # 2026-12-13 M-1b：再加一路「单字命中」——问「改人设」而记忆里写的是
        # 「可以自己修改自己」，2-gram 一个都对不上，只有单字「改/人/设」能对上。
        qchars = _char_set(q)
        # IDF：中文单字里「人」「说」「时」到处都是，不给权重的话等于没筛。
        # 先扫一遍算每个字出现多少条，再给「改/设」这种少见的字加权重。
        df: dict[str, int] = {}
        for _at, _total, _day, _u, _r in rows:
            for c in _char_set(f"{_u or ''} {_r or ''}"):
                df[c] = df.get(c, 0) + 1
        n_docs = max(1, len(rows))
        qweight = {
            c: math.log(1 + n_docs / max(1, df.get(c, 1))) for c in qchars
        }
        wsum = sum(qweight.values()) or 1.0

        for at, total, day, user_msg, reply in rows:
            best: tuple[float, str] | None = None
            for raw in (user_msg, reply):
                text = re.sub(r"\s+", "", raw or "")
                if len(text) < 2:
                    continue
                tgrams = {text[i : i + 2] for i in range(len(text) - 1)}
                hit = qgrams & tgrams
                tchars = _char_set(text)
                char_ratio = (
                    sum(qweight[c] for c in (qchars & tchars)) / wsum if qchars else 0.0
                )
                if not hit and char_ratio < 0.35:
                    continue
                overlap = len(hit) / max(1, len(qgrams))
                boost = 1.0 if len(hit) >= 2 else 0.6
                # 单字权重给足（0.45）：问「改人设」对「可以自己修改自己」时，
                # bigram 只有一个能对上，真正区分度在带 IDF 的单字上。
                score = (
                    overlap * 0.4 + char_ratio * 0.45 + (float(total or 0) / 10.0) * 0.15
                ) * boost
                if best is None or score > best[0]:
                    best = (score, text)
            if best is None:
                continue
            scored.append((best[0], (at, total, day, user_msg, best[1])))
        scored.sort(key=lambda x: x[0], reverse=True)
        # 同一天最多 2 条：同一个问题被反复问时，当天会堆一堆同题记录，
        # 把它们自己刷满 top N，真正的旧事（比如 11-18 的「一周两瓶」）就挤没了。
        picked: list[tuple] = []
        per_day: dict[str, int] = {}
        for score, item in scored:
            day = str(item[2])
            if per_day.get(day, 0) >= 2:
                continue
            per_day[day] = per_day.get(day, 0) + 1
            picked.append(item)
            if len(picked) >= limit:
                break
        return picked

    @filter.on_llm_request()
    async def inject_diary(
        self, event: AstrMessageEvent, req: ProviderRequest
    ) -> None:
        """把最近写的日记、高分记忆、稳定事实注回 system。

        旧事检索（跨天找旧事）归 xingxi 的【相关旧事】一个入口（X-4）；
        本插件不再注入【你翻到的旧事】，避免同一轮两份旧事。
        没有就什么都不加——不硬凑。
        """
        # C-52：整块注入只给主人（日记/承诺/稳定事实/情绪余波都是私密内容）。
        # C-57：群聊里主人发言也不注入整块私人日记。
        if not _is_master(event) or _is_group_event(event):
            return
        today = time.strftime("%Y-%m-%d")
        blocks: list[str] = []

        # H-1c 时间感：距上次说话多久、上次聊到哪 —— 她得能说「你三天没来了」
        gap = self._companion_gap(today)
        if gap:
            blocks.append(
                "【你心里有数的几件事】\n"
                + gap
                + "\n（这些是你自己知道的，不是要念给对方听的报告；"
                "对方问起、或者你自然想起来的时候才说。）"
            )
        # H-1d 情绪余波：昨天收尾的情绪今天还带着，别一觉醒来重置成平静
        # 坏文件不许把整轮注入带崩（Q-1）：这一块单独兜住
        try:
            mood = self._mood_carry(today)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[whale-diary] 情绪余波读不出来，跳过：{exc!r}")
            mood = ""
        if mood:
            blocks.append("【昨天没散的那点情绪】\n" + mood)

        # T-3：默认给昨天那篇（已定稿）；今天的日记只在被问到“日记/心情/今天过得…”时注入
        try:
            yesterday = time.strftime(
                "%Y-%m-%d", time.localtime(time.time() - 86400)
            )
        except (ValueError, OverflowError):
            yesterday = ""
        if yesterday:
            row = self.con.execute(
                "SELECT text FROM diary_entries WHERE day=?", (yesterday,)
            ).fetchone()
            if row and row[0]:
                text = row[0].strip()
                if len(text) > 420:
                    text = text[:420] + "…"
                blocks.append(
                    "【你昨天的日记（你的主观叙事，不是时间表）】\n" + text
                )
        if _asks_for_today_diary(str(req.prompt or "")):
            row = self.con.execute(
                "SELECT text FROM diary_entries WHERE day=?", (today,)
            ).fetchone()
            if row and row[0]:
                text = row[0].strip()
                if len(text) > 420:
                    text = text[:420] + "…"
                blocks.append(
                    "【你今天写的日记（你的感受和意义，不是时间表）】\n" + text
                )

        rows = self.con.execute(
            "SELECT total, user_msg FROM memory_units WHERE day=? AND total>=6 "
            "AND " + OWNER_SESSION_COND + " ORDER BY total DESC LIMIT 5",
            (today, *OWNER_SESSION_ARGS),
        ).fetchall()
        if rows:
            lines = [f"- [{t}] {m[:60]}" for t, m in rows]
            blocks.append("【你心里记着的事】\n" + "\n".join(lines))

        # X-4：旧事检索归 xingxi（微信日记原文覆盖 memory_units 漏掉的旧事实，
        # 例如 12-07 DSH 教程；memory_units 当天只有 3 条，没有它）。这里不再注第二份。
        # M-3：问「约过/答应过什么」时，直接把承诺清单摆出来
        qlow = str(req.prompt or "")
        if any(w in qlow for w in ("约", "答应", "承诺", "说好", "讲好", "约定")):
            try:
                items = json.loads(PROMISES_FILE.read_text(encoding="utf-8-sig")).get("items") or []
                opened = [x for x in items if not x.get("done")]
                if opened:
                    lines = [f"- {x.get('text')}（{x.get('saidAt')}）" for x in opened[:6]]
                    blocks.append(
                        "【你答应/跟主人约好的事】\n"
                        + "\n".join(lines)
                        + "\n（主人问「约过什么」时，先念这些，再说别的。）"
                    )
                    logger.info(f"[whale-diary] 注入承诺 {len(opened)} 条")
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[whale-diary] 读承诺失败：{exc!r}")

        # H-2：稳定事实直接摆出来（问班表/外号/生日这类，不该靠检索碰运气）
        facts = _facts_for(req.prompt or "")
        if facts:
            blocks.append(
                "【你确定记着的事】\n"
                + "\n".join(f"- {t}" for t in facts)
                + "\n（这些是你确定知道的。问到就第一句说出来，别先说「不知道」；"
                "这里没有的，才是真没有。）"
            )
            logger.info(f"[whale-diary] 注入事实卡 {len(facts)} 条")

        if blocks:
            req.system_prompt += "\n\n" + "\n\n".join(blocks) + "\n"

    @filter.command("diary")
    async def diary(self, event: AstrMessageEvent, args: str = ""):
        # C-52：日记是私密内容，只给主人看；C-57：群聊里也不吐私人日记
        if not _is_master(event) or _is_group_event(event):
            yield event.plain_result("这个只对主人开放。")
            return
        arg = (args or "").strip()
        today = time.strftime("%Y-%m-%d")
        if arg == "list":
            rows = self.con.execute(
                "SELECT at, total, user_msg FROM memory_units WHERE day=? AND "
                + OWNER_SESSION_COND
                + " ORDER BY total DESC LIMIT 12",
                (today, *OWNER_SESSION_ARGS),
            ).fetchall()
            if not rows:
                yield event.plain_result("今天还没有记忆单元。")
                return
            lines = ["今天的高分记忆："]
            for at, total, msg in rows:
                t = time.strftime("%H:%M", time.localtime(at / 1000))
                lines.append(f"- [{total}] {t} {msg[:50]}")
            yield event.plain_result("\n".join(lines))
            return

        # C-57：/diary YYYY-MM-DD 可以补/重写指定日期；默认今天
        target = today
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", arg):
            try:
                time.strptime(arg, "%Y-%m-%d")
            except ValueError:
                yield event.plain_result("日期格式不对，用 YYYY-MM-DD。")
                return
            if arg > today:
                yield event.plain_result("还没到那天呢。")
                return
            target = arg
        text = await self._write_diary(day=target)
        if not text:
            if target == today:
                yield event.plain_result("今天没什么想说的，不写也行。")
            else:
                yield event.plain_result(f"{target} 没什么素材，不写也行。")
            return
        yield event.plain_result(text)

