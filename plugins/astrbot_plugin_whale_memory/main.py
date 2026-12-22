"""鲸鲸记忆插件：按当前说话人注入人物卡。

Phase 1 最小版：
- 启动时加载 data/people/*.json（由 migrate-memory.py 从旧家复制）
- on_llm_request 时按 sender uid 匹配，拼一段 ≤900 字的记忆注入 system
- 只读，不写回（写回等星图阶段）
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

from astrbot.api import logger, star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest

DATA_DIR = Path(__file__).parent / "data"
MAX_CHARS = 900


def _load_cards() -> dict[str, list[dict]]:
    """uid -> 按 lastSeenAt 倒序的卡片列表。"""
    cards: dict[str, list[dict]] = {}
    people_dir = DATA_DIR / "people"
    if not people_dir.exists():
        return cards
    for path in people_dir.glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except Exception:
            continue
        # 顶层不是对象的坏文件（数组/字符串/数字）直接跳过：以前先 data.get()
        # 再判 isinstance，坏文件会把整张人物卡表（以及插件加载）带崩。
        if not isinstance(data, dict):
            continue
        try:
            uid = str(data.get("uid") or "")
            if not uid:
                continue
            cards.setdefault(uid, []).append(data)
        except Exception:
            continue
    for items in cards.values():
        items.sort(
            key=lambda c: (
                float(c.get("lastSeenAt"))
                if isinstance(c.get("lastSeenAt"), (int, float))
                else 0
            ),
            reverse=True,
        )
    return cards


def _clip(text: str, limit: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


# X-10：人物卡里反复出现的同义 trait 组。只在注入时折叠，不改人物卡。
# 这些组来自 P2-6 的实际重复：一组「诚实/不编造」，一组「关心/叮嘱」。
_TRAIT_TOPIC_PATTERNS = (
    ("编造", re.compile(r"编造")),
    ("关心", re.compile(r"叮嘱|操心|照顾")),
)


def _normalize_for_dup(text: str) -> str:
    return re.sub(r"[^\w\u4e00-\u9fff]", "", str(text or ""))


def _lcs_len(a: str, b: str) -> int:
    if not a or not b:
        return 0
    best = 0
    prev = [0] * (len(b) + 1)
    for i in range(1, len(a) + 1):
        cur = [0] * (len(b) + 1)
        for j in range(1, len(b) + 1):
            if a[i - 1] == b[j - 1]:
                cur[j] = prev[j - 1] + 1
                best = max(best, cur[j])
        prev = cur
    return best


def _trait_topic(text: str) -> str | None:
    for name, pattern in _TRAIT_TOPIC_PATTERNS:
        if pattern.search(text or ""):
            return name
    return None


def _dedupe_traits(traits: list[dict]) -> list[dict]:
    """按置信度保留每组的一个代表；高相似原文也取一个。

    主题组用语义关键词而不是相似度分数，因为「诚实，不编造信息」与
    「较真，拒绝用编造内容充数」字面差异很大，但说的是同一件事。
    """
    ordered = sorted(traits, key=lambda t: t.get("confidence") or 0, reverse=True)
    seen_topics: set[str] = set()
    seen_texts: list[str] = []
    kept: list[dict] = []
    for trait in ordered:
        text = str(trait.get("text") or "").strip()
        if not text:
            continue
        topic = _trait_topic(text)
        if topic and topic in seen_topics:
            continue
        norm = _normalize_for_dup(text)
        if any(_lcs_len(norm, _normalize_for_dup(s)) >= 8 for s in seen_texts):
            continue
        if topic:
            seen_topics.add(topic)
        seen_texts.append(text)
        kept.append(trait)
    return kept


_RELATIVE_TIME = re.compile(
    r"昨天|今天|明天|前天|后天|昨晚|今晚|明早|最近|刚才|刚刚|上周|下周|这周|那天|当天"
)


def _as_ms(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = int(value)
        return number if number >= 100_000_000_000 else number * 1000
    if isinstance(value, str) and value.strip().isdigit():
        number = int(value.strip())
        return number if number >= 100_000_000_000 else number * 1000
    return None


def _pref_display_text(pref: dict) -> str:
    """带相对时间的偏好记录，标明它是什么时候记下的（X-11）。"""
    text = str(pref.get("text") or "").strip()
    if not text or not _RELATIVE_TIME.search(text):
        return text
    ms = _as_ms(pref.get("createdAt")) or _as_ms(pref.get("lastMentionedAt"))
    if ms is None:
        return text
    return f"{text}（记于 {time.strftime('%Y-%m-%d', time.localtime(ms / 1000))}）"


def _build_memory(card: dict) -> str:
    lines: list[str] = []
    name = card.get("name") or card.get("nickname") or card.get("uid")
    lines.append(f"【你记得的关于 {name} 的事】")

    traits = [t for t in (card.get("traits") or []) if not t.get("deleted")]
    traits.sort(key=lambda t: t.get("confidence") or 0, reverse=True)
    if traits:
        # 先按原规则取 6 条，再折叠其中的近重复；不从后面补入，保持这次只做去重。
        traits = _dedupe_traits(traits[:6])
        picked = [str(t.get("text") or "").strip() for t in traits]
        picked = [p for p in picked if p]
        if picked:
            lines.append("性格与习惯：" + "；".join(picked))

    prefs = [p for p in (card.get("preferences") or []) if not p.get("deleted") and not p.get("superseded")]
    prefs.sort(key=lambda p: (p.get("mentions") or 0, p.get("lastMentionedAt") or 0), reverse=True)
    if prefs:
        picked = [_pref_display_text(p) for p in prefs[:8]]
        picked = [p for p in picked if p]
        if picked:
            lines.append("偏好与事实：" + "；".join(picked))

    events = [e for e in (card.get("events") or []) if not e.get("deleted")]
    events.sort(key=lambda e: (e.get("date") or "", e.get("createdAt") or 0), reverse=True)
    if events:
        lines.append("记得发生过（带日期）：")
        for e in events[:5]:
            title = _clip(e.get("title") or "", 30)
            summary = _clip(e.get("summary") or "", 70)
            date = e.get("date") or ""
            lines.append(f"- {date} {title}：{summary}")

    threads = [t for t in (card.get("threads") or []) if not t.get("deleted") and t.get("status") != "closed"]
    if threads:
        picked = [_clip(t.get("text") or "", 60) for t in threads[:3]]
        picked = [p for p in picked if p]
        if picked:
            lines.append("还挂着的线索：" + "；".join(picked))

    text = "\n".join(lines)
    if len(text) > MAX_CHARS:
        text = text[: MAX_CHARS - 1] + "…"
    return text


def _is_group_event(event) -> bool:
    """C-63：群聊不注入按 uid 匹配的私人人物卡。"""
    try:
        return "GroupMessage" in str(event.unified_msg_origin or "")
    except Exception:  # noqa: BLE001
        return False


class Main(star.Star):
    def __init__(self, context: star.Context) -> None:
        self.context = context
        self.cards = _load_cards()
        self._hit_log: dict[str, float] = {}
        logger.info(f"[whale-memory] 加载 {sum(len(v) for v in self.cards.values())} 张人物卡，{len(self.cards)} 个 uid")

    @filter.on_llm_request()
    async def inject_memory(
        self, event: AstrMessageEvent, req: ProviderRequest
    ) -> None:
        if _is_group_event(event):
            return
        try:
            uid = str(event.get_sender_id() or "")
        except Exception:  # noqa: BLE001
            uid = ""
        if not uid:
            return
        cards = self.cards.get(uid)
        if not cards:
            return
        # 同一 uid 多张卡时取最新的（旧家也有测试号，按 lastSeenAt 倒序）
        block = _build_memory(cards[0])
        req.system_prompt += f"\n\n<memory>\n{block}\n</memory>\n"

        now = time.time()
        if now - self._hit_log.get(uid, 0) > 60:
            self._hit_log[uid] = now
            logger.info(f"[whale-memory] 命中 {uid}，注入 {len(block)} 字")
