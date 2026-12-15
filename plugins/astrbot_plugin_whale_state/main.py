"""鲸鲸状态插件（只读）：把旧家三个零散状态注入 system。

来源（只读旧家）：
  data/plugins/desire.data/state.json            最近想问但没问出口的话
  data/plugins/comment-feedback.data/state.json  评论反馈
  data/plugins/bili-duty-bridge.data/state.json  最近看的视频

自我模型（traits/style/items/goals）只由 astrbot_plugin_whale_self 负责：
旧 state/self.json 兜底已于 2026-12-16（X-7）移除，避免将来文件恢复时重复。

不做自省、不写回（自省是定时任务，后续单独做）。
"""

from __future__ import annotations

import json
from pathlib import Path

from astrbot.api import star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest

STATE = Path(r"D:\whale-astrbot\state")
DESIRE_FILE = STATE / "desire.json"
COMMENT_FILE = STATE / "comment-feedback.json"
BILI_FILE = STATE / "bili-duty.json"

BUDGET = 600


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _clip(text: str, n: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


class Main(star.Star):
    def __init__(self, context: star.Context) -> None:
        self.context = context

    def _block(self) -> str:
        parts: list[str] = []

        desire = _read(DESIRE_FILE)
        last_text = str(desire.get("lastText") or "").strip()
        if last_text:
            parts.append(f"【最近想问没问出口的】{_clip(last_text, 80)}")

        comments = _read(COMMENT_FILE)
        records = comments.get("records")
        if isinstance(records, dict):
            records = list(records.values())
        if not isinstance(records, list):
            records = []
        recent = []
        for rec in records[-3:]:
            if isinstance(rec, dict):
                title = rec.get("title") or rec.get("bvid") or ""
                # 旧家真实字段是 preview（评论正文），不是 summary/text
                summary = (
                    rec.get("preview")
                    or rec.get("summary")
                    or rec.get("text")
                    or ""
                )
                replies = rec.get("replies") or []
                if not summary and isinstance(replies, list) and replies:
                    last = replies[-1]
                    if isinstance(last, dict):
                        summary = last.get("content") or ""
                if title or summary:
                    recent.append(f"{_clip(title, 30)}：{_clip(summary, 50)}")
        if recent:
            parts.append("【你评论过的东西有回音】")
            parts += [f"- {x}" for x in recent]

        bili = _read(BILI_FILE)
        video = bili.get("lastVideoData") or {}
        if isinstance(video, dict):
            title = video.get("title") or ""
            why = video.get("why") or video.get("oneLine") or ""
            if title:
                text = f"【最近看的视频】{_clip(title, 40)}"
                if why:
                    text += f"：{_clip(why, 60)}"
                parts.append(text)

        block = "\n".join(parts)
        return block[:BUDGET]


    @filter.on_llm_request()
    async def inject_state(
        self, event: AstrMessageEvent, req: ProviderRequest
    ) -> None:
        block = self._block()
        if block:
            req.system_prompt += "\n\n" + block + "\n"
