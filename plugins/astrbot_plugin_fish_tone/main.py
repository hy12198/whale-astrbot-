"""人味插件（移植自 fish-tone）。

不直接改句子，而是把一套说话习惯写进 system：
句尾语气词、犹豫、少结构腔、聊天不是报告。
"""

from __future__ import annotations

from astrbot.api import star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest

BASE = [
    "【说话的松弛】",
    "- 句尾偶尔带一个语气词：啊/啦/嘛/吧/的，一句最多一个；建议句才用「吧」，句尾不写「就」。",
    "- 偶尔犹豫一下：好像/可能/感觉/应该；别每句都像在下结论。",
    "- 「也/还」挂第一二人称后面（我也/你也），别堆。",
    "- 少用结构腔：不是…而是…、最…的是、先…再…、三段并列、破折号；一段里最多一处。",
    "- 允许一点没用的话，但不编事实、不硬装可爱。代码、路径、数字原样。",
    "- 聊天不是报告：别总结、别列点、别每段收小结论。",
]


class Main(star.Star):
    def __init__(self, context: star.Context) -> None:
        self.context = context

    @filter.on_llm_request()
    async def inject_tone(
        self, event: AstrMessageEvent, req: ProviderRequest
    ) -> None:
        req.system_prompt += "\n\n" + "\n".join(BASE) + "\n"
