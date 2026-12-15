"""时间锚点插件（移植自 time-sense）。

给鲸鲸一个可推理的“现在”：绝对日期 + 相对日期换算，
避免把昨天的事说成今天、跨天靠心算。
"""

from __future__ import annotations

import time

from astrbot.api import star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest

WEEK = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


def _text(ts: float) -> tuple[str, str, str]:
    t = time.localtime(ts)
    week = WEEK[t.tm_wday]
    day = f"{t.tm_year}-{t.tm_mon:02d}-{t.tm_mday:02d}"
    return day, week, f"{day} {week} {t.tm_hour:02d}:{t.tm_min:02d}"


def _shift(day: str, days: int) -> str:
    struct = time.strptime(day, "%Y-%m-%d")
    ts = time.mktime(struct) + days * 86400
    d, w, _ = _text(ts)
    return f"{d} {w}"


def anchor() -> str:
    now = time.time()
    today, _, now_text = _text(now)
    return "\n".join(
        [
            "【时间锚点】",
            f"现在：{now_text}（Asia/Shanghai）",
            f"今天：{today}",
            f"昨天：{_shift(today, -1)}；前天：{_shift(today, -2)}；明天：{_shift(today, 1)}；后天：{_shift(today, 2)}",
            "涉及过去事件、日期差、提醒时间时，先用这些锚点核对；不要把昨天的事说成今天，也不要自己心算跨天。",
            "不确定具体日期时，直说“不确定”，不要编一个日期。",
            "其他块里的日期（日记、时间线、记忆卡）是历史记录；判断「现在」以本段为唯一权威。",
        ]
    )


class Main(star.Star):
    def __init__(self, context: star.Context) -> None:
        self.context = context

    @filter.on_llm_request()
    async def inject_time(
        self, event: AstrMessageEvent, req: ProviderRequest
    ) -> None:
        req.system_prompt += f"\n\n{anchor()}\n"
