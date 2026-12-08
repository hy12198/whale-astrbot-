"""鱼的反思插件（只读版，移植自 fish-reflection）。

读 ~/.dsh/storages/fish_reflection.json 里已经写好的原则（worldview）、
精神状态、健康慢均线，注入 system。不反向写日记（那是 DSH 侧的职责）。
"""

from __future__ import annotations

import json
from pathlib import Path

from astrbot.api import logger, star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest

STATE_FILE = Path.home() / ".dsh" / "storages" / "fish_reflection.json"


def _line(item) -> str:
    if isinstance(item, str):
        return item
    if isinstance(item, dict):
        return str(item.get("text") or item.get("value") or "").strip()
    return ""


def _block(state: dict) -> str:
    if not state:
        return ""
    principles = [_line(x) for x in (state.get("worldview") or [])]
    principles = [p for p in principles if p]
    if not principles:
        return ""
    spirit = state.get("spirit") or {}
    health = state.get("health") or {}
    lines = ["【鱼从鲸鲸经历里沉淀出的原则（不是人设卡）】"]
    lines += [f"- {p}" for p in principles[-7:]]
    lines.append(
        f"精神状态：{spirit.get('mood') or '平静'}；能量 {spirit.get('energy', 3)}/5；"
        f"压力 {spirit.get('stress', 2)}/5"
    )
    lines.append(f"健康慢均线：{health.get('score', 60)}/100")
    lines.append(
        "这些是另一条线沉淀下来的判断，可以自然带着，但不要当成台词复述；"
        "和鲸鲸自己最近的经历冲突时，以她自己的经历为准。"
    )
    return "\n".join(lines)


class Main(star.Star):
    def __init__(self, context: star.Context) -> None:
        self.context = context
        self._cache: tuple[float, str] = (0.0, "")
        logger.info(f"[fish-reflection] 数据源 {STATE_FILE}，存在={STATE_FILE.exists()}")

    def _load(self) -> str:
        try:
            mtime = STATE_FILE.stat().st_mtime
        except OSError:
            return ""
        if mtime == self._cache[0]:
            return self._cache[1]
        try:
            raw = json.loads(STATE_FILE.read_text(encoding="utf-8-sig"))
            state = ((raw.get("tables") or {}).get("self") or {}).get("state") or {}
            block = _block(state)
        except Exception:  # noqa: BLE001
            block = ""
        self._cache = (mtime, block)
        return block

    @filter.on_llm_request()
    async def inject_reflection(
        self, event: AstrMessageEvent, req: ProviderRequest
    ) -> None:
        block = self._load()
        if block:
            req.system_prompt += "\n\n" + block + "\n"
