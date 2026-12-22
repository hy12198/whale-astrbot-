"""鱼的反思插件（只读版，移植自 fish-reflection）。

读 ~/.dsh/storages/fish_reflection.json 里已经写好的原则（worldview）、
精神状态、健康慢均线，注入 system。不反向写日记（那是 DSH 侧的职责）。
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from astrbot.api import logger, star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest

STATE_FILE = Path.home() / ".dsh" / "storages" / "fish_reflection.json"
# X-6：精神/健康只在最近 48 小时内有更新时才算「当前状态」； worldview 不受此限。
STATE_MAX_AGE_HOURS = 48


def _is_group_event(event) -> bool:
    """C-64：内部精神状态/世界观不在群聊里注入。"""
    try:
        return "GroupMessage" in str(event.unified_msg_origin or "")
    except Exception:  # noqa: BLE001
        return False


def _line(item) -> str:
    if isinstance(item, str):
        return item
    if isinstance(item, dict):
        return str(item.get("text") or item.get("value") or "").strip()
    return ""


def _as_ms(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = int(value)
        # 兼容秒级时间戳；当前 DSH 数据是毫秒。
        return number if number >= 100_000_000_000 else number * 1000
    if isinstance(value, str) and value.strip().isdigit():
        number = int(value.strip())
        return number if number >= 100_000_000_000 else number * 1000
    return None


def _fresh(item: dict, now_ms: int) -> bool:
    at = _as_ms(item.get("at")) if isinstance(item, dict) else None
    if at is None:
        return False
    return 0 <= now_ms - at <= STATE_MAX_AGE_HOURS * 3_600_000


def _block(state: dict, now_ms: int | None = None) -> str:
    if not state:
        return ""
    principles = [_line(x) for x in (state.get("worldview") or [])]
    principles = [p for p in principles if p]
    if not principles:
        return ""
    if now_ms is None:
        now_ms = int(time.time() * 1000)
    spirit = state.get("spirit") or {}
    health = state.get("health") or {}
    lines = ["【鱼从鲸鲸经历里沉淀出的原则（不是人设卡）】"]
    lines += [f"- {p}" for p in principles[-7:]]
    if _fresh(spirit, now_ms):
        lines.append(
            f"精神状态：{spirit.get('mood') or '平静'}；能量 {spirit.get('energy', 3)}/5；"
            f"压力 {spirit.get('stress', 2)}/5"
        )
    if _fresh(health, now_ms):
        lines.append(f"健康慢均线：{health.get('score', 60)}/100")
    lines.append(
        "这些是另一条线沉淀下来的判断，可以自然带着，但不要当成台词复述；"
        "和鲸鲸自己最近的经历冲突时，以她自己的经历为准。"
    )
    return "\n".join(lines)


class Main(star.Star):
    def __init__(self, context: star.Context) -> None:
        self.context = context
        self._cache: tuple[float, dict] = (0.0, {})
        logger.info(f"[fish-reflection] 数据源 {STATE_FILE}，存在={STATE_FILE.exists()}")

    def _load_state(self) -> dict:
        try:
            mtime = STATE_FILE.stat().st_mtime
        except OSError:
            return {}
        if mtime == self._cache[0]:
            return self._cache[1]
        try:
            raw = json.loads(STATE_FILE.read_text(encoding="utf-8-sig"))
            state = ((raw.get("tables") or {}).get("self") or {}).get("state") or {}
        except Exception:  # noqa: BLE001
            state = {}
        self._cache = (mtime, state)
        return state

    @filter.on_llm_request()
    async def inject_reflection(
        self, event: AstrMessageEvent, req: ProviderRequest
    ) -> None:
        if _is_group_event(event):
            return
        # 缓存解析后的 state，每轮按当前时间重新判断「当前状态」是否过期；
        # 否则文件一天没改，48 小时后还会拿着旧缓存当新的。
        block = _block(self._load_state())
        if block:
            req.system_prompt += "\n\n" + block + "\n"
