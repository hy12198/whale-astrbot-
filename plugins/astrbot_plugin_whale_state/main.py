"""鲸鲸状态插件（只读）：把旧家四个零散状态注入 system。

来源（全部只读旧家）：
  data/persona-self/self.json                    自我模型（style/preferences/opinions）
  data/plugins/desire.data/state.json            最近想问但没问出口的话
  data/plugins/comment-feedback.data/state.json  评论反馈
  data/plugins/bili-duty-bridge.data/state.json  最近看的视频

不做自省、不写回（自省是定时任务，后续单独做）。
"""

from __future__ import annotations

import json
from pathlib import Path

from astrbot.api import star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest

OLD = Path(r"D:\whale-girl\data")
SELF_FILE = OLD / "persona-self" / "self.json"
DESIRE_FILE = OLD / "plugins" / "desire.data" / "state.json"
COMMENT_FILE = OLD / "plugins" / "comment-feedback.data" / "state.json"
BILI_FILE = OLD / "plugins" / "bili-duty-bridge.data" / "state.json"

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


def _lines(items, key: str = "text") -> list[str]:
    out = []
    # 旧家的 style 是 {tone, habits:[...]}，直接迭代会拿到键名而不是内容
    if isinstance(items, dict):
        for v in items.values():
            if isinstance(v, list):
                out.extend(_lines(v, key))
            elif isinstance(v, str) and v.strip():
                out.append(v.strip())
        return out
    for item in items or []:
        if isinstance(item, str):
            out.append(item)
        elif isinstance(item, dict):
            v = item.get(key) or item.get("value") or ""
            if v:
                out.append(str(v))
    return out


class Main(star.Star):
    def __init__(self, context: star.Context) -> None:
        self.context = context

    def _block(self) -> str:
        parts: list[str] = []

        self_state = _read(SELF_FILE)
        if self_state:
            style = _lines(self_state.get("style"))
            prefs = _lines(self_state.get("preferences"))
            opinions = _lines(self_state.get("opinions"))
            questions = _lines(self_state.get("openQuestions"))
            if style or prefs or opinions or questions:
                parts.append("【你自己长出来的部分】（不是人设卡，是你自己攒的）")
                if style:
                    parts.append("表达习惯：" + "；".join(_clip(x, 40) for x in style[:4]))
                if prefs:
                    parts.append("偏好：" + "；".join(_clip(x, 40) for x in prefs[:5]))
                if opinions:
                    parts.append("看法：" + "；".join(_clip(x, 40) for x in opinions[:4]))
                if questions:
                    parts.append("还没想明白：" + "；".join(_clip(x, 40) for x in questions[:3]))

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
