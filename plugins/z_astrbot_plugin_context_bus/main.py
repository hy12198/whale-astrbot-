"""信息总线（contextItem 仲裁层的最小实现）。

不要求其他插件改代码：靠目录名 z_ 保证最后加载、最后执行，
在 system_prompt 已经拼完之后做三件事：
  1. 去掉完全重复的段落（不同插件注入同一件事时）
  2. 超预算时优先压缩“记忆类”块（保留人设/情绪/时间/规则）
  3. 记录每次的注入量，方便观察

预算默认 14000 字；记忆类块头：
  【你记得的关于】【长期档案】【相关旧事】【日记】【最近看的】
"""

from __future__ import annotations

import re

from astrbot.api import logger, star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest

MAX_CHARS = 14000
# 这些块对微信/WebChat 对话没用，直接整块删掉
DROP_BLOCKS = (
    "<genui_instructions>",
    "<html-genui>",
)
MEMORY_HEADS = (
    "【你记得的关于",
    "【长期档案",
    "【相关旧事",
    "【日记",
    "【最近看的",
    "【梗百科",
    "【你刚刷到的",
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


def _dedupe(paras: list[str]) -> tuple[list[str], int]:
    seen: set[str] = set()
    out: list[str] = []
    removed = 0
    for p in paras:
        key = re.sub(r"\s+", "", p)[:60]
        if key and key in seen:
            removed += 1
            continue
        if key:
            seen.add(key)
        out.append(p)
    return out, removed


def _trim_memory(paras: list[str], budget: int) -> list[str]:
    """超预算时，从记忆类段落开始按比例截短。"""
    total = sum(len(p) for p in paras)
    if total <= budget:
        return paras
    excess = total - budget
    out = list(paras)
    # 从后往前删记忆类段落（越靠后优先级越低）
    for i in range(len(out) - 1, -1, -1):
        if excess <= 0:
            break
        p = out[i]
        if any(p.startswith(h) or h in p[:40] for h in MEMORY_HEADS):
            cut = min(len(p), excess + 120)
            out[i] = p[: max(0, len(p) - cut)] + "\n…（记忆过长，已截断）"
            excess -= cut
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
        paras = _trim_memory(paras, MAX_CHARS)
        final = "\n\n".join(paras)
        req.system_prompt = final

        import time

        now = time.time()
        if now - self._last_log > 60:
            self._last_log = now
            preview = " | ".join(
                f"{p.strip()[:14]}…({len(p)})" for p in paras if p.strip()
            )[:900]
            logger.info(
                f"[context-bus] system {original} → {len(final)} 字，去重 {removed} 段，删块 {dropped} 个\n构成：{preview}"
            )
