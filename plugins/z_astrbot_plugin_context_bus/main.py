"""信息总线（contextItem 仲裁层的最小实现）。

不要求其他插件改代码：靠目录名 z_ 保证最后加载、最后执行，
在 system_prompt 已经拼完之后做四件事：
  1. 去掉重复段落（内容 SHA-256；同正文不同块头也能认，例如两处日记）
  2. 已登记的常驻块头只留第一份（X-3；同块头不同正文也挡）
  3. 超预算时优先压缩“记忆类”块（保留人设/情绪/时间/规则，KEEP_HEADS）
  4. 记录每次的注入量和每块字数，超预算标明，方便观察

预算默认 14000 字。记忆块头名单在 MEMORY_HEADS/MEMORY_PATTERNS，
2026-12-16 X-5 补齐了 T-2/T-3 之后新增的日记、时间线、周记/月记等块。
"""

from __future__ import annotations

import hashlib
import re

from astrbot.api import logger, star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest

MAX_CHARS = 14000
# 这些块对微信/WebChat 对话没用，直接整块删掉
DROP_BLOCKS = (
    "<genui_instructions>",
    # 2026-12-13 任务书 C1：3382 字的 Word/PDF/Excel/Skill 技能说明。
    # 她在微信里聊天，一辈子用不上；这堆字比所有记忆块加起来还多。
    "<skills_instructions>",
    "<html-genui>",
)
MEMORY_HEADS = (
    "【你记得的关于",
    "【长期档案",
    "【相关旧事",
    "【你翻到的旧事",
    "【日记",
    "【你昨天的日记",
    "【你今天写的日记",
    "【最近看的",
    "【梗百科",
    "【你刚刷到的",
    # 2026-12-13：这几个新块以前不在名单里，超预算时不会被优先压缩
    "【B站值班记忆",
    "【自己想做的事",
    "【你自己想做的事",
    "【你自己做过的事",
    "【草稿",
    "【心愿",
    "【今天烧的",
    "【今天的事",
    # 2026-12-16（X-5）：T-2/T-3 之后的真实块头；以前漏掉，超预算时不裁
    "【今天 ",  # 【今天 2026-12-16 的完整时间线…】
    "【你刚不在",  # 最近 6h 回退
    "【你最近放掉的",
    "【你最近做过的取舍】",
    "【你心里",  # 你心里有数的几件事 / 你心里记着的事
    "【你确定记着的事",
    "【你答应",
    "【昨天没散的那点情绪",
    "【昨天你日记的结尾",
    "【你这一天实际发生的事",
    "【程序记的当天时间线",
    "【今天有人来过",
    "【你的周记",
    "【你的月记",
    "【你最近有一次前后对不上",
    "【你评论过的东西有回音",
    "【最近想问没问出口的",
)
# 日期开头的动态块：如 【2026-12-07 刷到的】【2026-12-15 你自己写的日记】
MEMORY_PATTERNS = (
    re.compile(r"^【\d{4}-\d{2}-\d{2} (?:刷到的|日记|你自己写的日记)】"),
)
KEEP_HEADS = (
    "<safety_instructions>",
    "<persona_instructions>",
    "【时间锚点】",
    "【当前情绪",
    "【说话的松弛】",
    "【表情包】",
    "【硬性要求】",
)

# X-3：常驻块「每回合至多一次」的块头登记。只在注入层兜底，
# 不改各插件；同块头不同正文也留第一份。新增常驻块时把稳定块头加到这里。
UNIQUE_HEADS = (
    "【时间锚点】",
    "【说话的松弛】",
    "【当前情绪",
    "【表情包】",
    "【你现在的作息】",
    "【鱼从鲸鲸经历里沉淀出的原则",
    "【你刚刷到的 B 站首页标题",
    "【你自己今天写的草稿",
    "【你刚不在的",
    "【主人身边的人】",
    "【你心里有数的几件事】",
    "【昨天没散的那点情绪】",
    "【你昨天的日记",
    "【你今天写的日记",
    "【你心里记着的事】",
    "【你答应/跟主人约好的事】",
    "【你确定记着的事】",
    "【最近想问没问出口的】",
    "【你评论过的东西有回音】",
    "【最近看的视频】",
    "【你自己长出来的部分】",
    "【你自己造的工具】",
    "【查资料的顺序】",
    "【你自己想做的事】",
    "【你自己做过的事】",
    "【你真实的状态",
    "【长期档案·记忆卡】",
    "【相关旧事",
    "【程序记的当天时间线】",
    "<memory>",
    "【你记得的关于",
)
UNIQUE_HEAD_PATTERNS = (
    ("complete-timeline", re.compile(r"^【今天 \d{4}-\d{2}-\d{2} 的完整时间线")),
)

# 句末标点：截断只落在这些字符之后，不切在句子中间
_SENTENCE_END = "。！？…!?；;\n"


_HEADER_LINE = re.compile(r"^(?:【[^】]+】|<[^>]+>)$")
_DEDUPE_BODY_MIN = 40


def _split_header(text: str) -> tuple[str, str]:
    """拆出「纯块头行 + 正文」；没有块头时返回 ("", 原文)。

    只认整行就是块头的段落（【…】或 <…>）。像
    `【当前情绪：委屈】` 这种块头里带值的段落不拆，避免把「开心」和
    「难过」两个状态当成同一块。
    """
    stripped = text.strip()
    if not stripped:
        return "", ""
    first, sep, rest = stripped.partition("\n")
    head = first.strip()
    body = rest.strip()
    if sep and body and _HEADER_LINE.match(head):
        return head, body
    return "", stripped


def _dedupe_key(p: str) -> str | None:
    """内容身份键：同正文不同块头（如两处日记）也认得出。

    旧版只看前 60 字：块头不同就漏，块头相同但后文不同又可能误删。
    现在用整段内容的 SHA-256；纯块头且块头不带冒号时，按正文哈希，
    这样「【你昨天的日记…】」与「【2026-12-15 你自己写的日记】」能合并。
    """
    head, body = _split_header(p)
    if head and body and "：" not in head and ":" not in head:
        normalized_body = re.sub(r"\s+", "", body)
        if len(normalized_body) >= _DEDUPE_BODY_MIN:
            return "body:" + hashlib.sha256(normalized_body.encode("utf-8")).hexdigest()
    normalized = re.sub(r"\s+", "", p)
    if not normalized:
        return None
    return "full:" + hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _dedupe(paras: list[str]) -> tuple[list[str], int]:
    seen: set[str] = set()
    out: list[str] = []
    removed = 0
    for p in paras:
        key = _dedupe_key(p)
        if key is not None and key in seen:
            removed += 1
            continue
        if key is not None:
            seen.add(key)
        out.append(p)
    return out, removed


def _unique_head_key(p: str) -> str | None:
    stripped = p.lstrip()
    for head in UNIQUE_HEADS:
        if stripped.startswith(head):
            return head
    for name, pattern in UNIQUE_HEAD_PATTERNS:
        if pattern.match(stripped):
            return name
    return None


def _dedupe_unique_heads(paras: list[str]) -> tuple[list[str], int]:
    """X-3：已登记的常驻块头每回合只留第一份（正文不同也留一份）。"""
    seen: set[str] = set()
    out: list[str] = []
    removed = 0
    for p in paras:
        key = _unique_head_key(p)
        if key is not None and key in seen:
            removed += 1
            continue
        if key is not None:
            seen.add(key)
        out.append(p)
    return out, removed


def _is_memory(p: str) -> bool:
    if any(p.startswith(h) or h in p[:40] for h in MEMORY_HEADS):
        return True
    return any(pattern.search(p.strip()) for pattern in MEMORY_PATTERNS)


def _is_keep(p: str) -> bool:
    return any(p.startswith(h) or h in p[:40] for h in KEEP_HEADS)


def _block_id(p: str) -> str:
    """日志里的稳定块标识：有块头用块头（日期折成 …），否则用短哈希。"""
    head, _ = _split_header(p)
    if head:
        return re.sub(r"\d{4}-\d{2}-\d{2}|\d{1,2}:\d{2}", "…", head)[:40]
    normalized = re.sub(r"\s+", "", p)
    return "plain:" + (hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:10]
                       if normalized else "empty")


def _cut_at_boundary(text: str, keep: int, lookback: int = 160) -> str:
    """保留前 keep 字，但截断点落在句子/段落边界上。

    以前是 `p[:len(p)-cut]`——任意字符位置，模型拿到的是半句话
    （「你今天下班……」），读起来像被掐断，还容易答偏。
    """
    if keep >= len(text):
        return text
    if keep <= 0:
        return ""
    head = text[:keep]
    floor = max(0, keep - lookback)
    for i in range(len(head) - 1, floor - 1, -1):
        if head[i] in _SENTENCE_END:
            return head[: i + 1].rstrip()
    nl = head.rfind("\n")
    if nl > 0:
        return head[:nl].rstrip()
    return head


def _trim_memory(paras: list[str], budget: int) -> list[str]:
    """超预算时压缩记忆类段落：先整段丢，再按句子边界截短。"""
    total = sum(len(p) for p in paras)
    if total <= budget:
        return paras
    excess = total - budget
    out = list(paras)
    # 从后往前处理（越靠后优先级越低）
    for i in range(len(out) - 1, -1, -1):
        if excess <= 0:
            break
        p = out[i]
        if not _is_memory(p) or _is_keep(p):
            continue
        # 整段丢掉的代价比切一半小：留出 200 字容差
        if len(p) <= excess + 200:
            out[i] = ""
            excess -= len(p)
            continue
        keep = len(p) - excess - 40  # 留出提示行的空间
        out[i] = _cut_at_boundary(p, keep) + "\n…（记忆过长，已截断）"
        excess = 0
    return out


class Main(star.Star):
    def __init__(self, context: star.Context) -> None:
        self.context = context
        self._last_log = 0.0
        logger.info(f"[context-bus] 预算 {MAX_CHARS} 字")

    @filter.on_llm_request()
    async def arbitrate(
        self, event: AstrMessageEvent, req: ProviderRequest
    ) -> None:
        text = req.system_prompt or ""
        if not text:
            return
        original = len(text)
        # 先删掉整块无用指令（ChatUI 的 HTML 生成说明等）
        dropped = 0
        for head in DROP_BLOCKS:
            if head == "<html-genui>":
                continue
            start = text.find(head)
            while start >= 0:
                end = text.find(head.replace("<", "</"), start)
                if end < 0:
                    break
                end = text.find(">", end) + 1
                text = text[:start] + text[end:]
                dropped += 1
                start = text.find(head)
        paras = text.split("\n\n")
        paras, removed = _dedupe(paras)
        paras, unique_removed = _dedupe_unique_heads(paras)
        paras = _trim_memory(paras, MAX_CHARS)
        final = "\n\n".join(paras)
        req.system_prompt = final

        import time

        now = time.time()
        if now - self._last_log > 60:
            self._last_log = now
            preview = " | ".join(
                f"{_block_id(p)}…({len(p)})" for p in paras if p.strip()
            )
            over = max(0, len(final) - MAX_CHARS)
            budget_state = f"超预算 {over} 字" if over else "预算内"
            logger.info(
                f"[context-bus] system {original} → {len(final)} 字，"
                f"去重 {removed} 段，同块头去重 {unique_removed} 段，删块 {dropped} 个；"
                f"预算 {MAX_CHARS}，{budget_state}\n构成：{preview[:900]}"
            )
            logger.debug(f"[context-bus] 构成全量（{len(paras)} 块）：{preview[:4000]}")
