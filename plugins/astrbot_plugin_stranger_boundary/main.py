"""陌生人身份边界（移植自 stranger-boundary）。

只回答“主人是谁”这一层关系，不走模型自由发挥。
不是主人 + 问主人身份 → 直接返回固定话并中止本轮。
"""

from __future__ import annotations

import re

from astrbot.api import star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest

MASTER_WXID = "wxid_c5jpthmgpy6222"
ANSWER = "我主人啊，大肥鱼的哥。"

ASKS_OWNER = [
    re.compile(r"(?:你|你的)?\s*(?:主人|主人账号|对象|owner)\s*(?:是谁|叫什么|是哪个|是谁啊)", re.I),
    re.compile(r"(?:谁在跟你说话|你是谁家的|你是谁的|你是谁养的|你跟着谁)"),
    re.compile(r"(?:你|你主人).{0,4}(?:是|叫).{0,4}(?:大肥鱼|哥)"),
]


def _is_master(event: AstrMessageEvent) -> bool:
    try:
        uid = str(event.get_sender_id() or "")
    except Exception:  # noqa: BLE001
        uid = ""
    return uid.replace("_", "").startswith(MASTER_WXID.replace("_", "")[:20]) or uid == MASTER_WXID


class Main(star.Star):
    def __init__(self, context: star.Context) -> None:
        self.context = context

    @filter.on_llm_request()
    async def boundary(
        self, event: AstrMessageEvent, req: ProviderRequest
    ) -> None:
        if _is_master(event):
            return
        text = (req.prompt or "").strip()
        if not text:
            return
        if any(p.search(text) for p in ASKS_OWNER):
            event.set_result(ANSWER)
            event.stop_event()
