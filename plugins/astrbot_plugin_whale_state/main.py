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
import time
from pathlib import Path

from astrbot.api import star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest

STATE = Path(r"D:\whale-astrbot\state")
DESIRE_FILE = STATE / "desire.json"
COMMENT_FILE = STATE / "comment-feedback.json"
BILI_FILE = STATE / "bili-duty.json"
MASTER_WXID = "wxid_c5jpthmgpy6222"


def _is_master(event) -> bool:
    try:
        return str(event.get_sender_id() or "") == MASTER_WXID
    except Exception:  # noqa: BLE001
        return False


def _is_group_event(event) -> bool:
    """C-63：这些私人心事只给主人私聊，不进群聊/陌生人。"""
    try:
        return "GroupMessage" in str(event.unified_msg_origin or "")
    except Exception:  # noqa: BLE001
        return False

BUDGET = 600
# 这些块写的是「最近」：超过 7 天没有更新的旧家状态不再当成现在注入（X-8）。
STATE_MAX_AGE_HOURS = 168


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _clip(text: str, n: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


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


def _fresh(value, now_ms: int) -> bool:
    at = _as_ms(value)
    if at is None:
        return False
    return 0 <= now_ms - at <= STATE_MAX_AGE_HOURS * 3_600_000


class Main(star.Star):
    def __init__(self, context: star.Context) -> None:
        self.context = context

    def _block(self, now_ms: int | None = None) -> str:
        parts: list[str] = []
        if now_ms is None:
            now_ms = int(time.time() * 1000)

        desire = _read(DESIRE_FILE)
        last_text = str(desire.get("lastText") or "").strip()
        if last_text and _fresh(desire.get("lastAskedAt"), now_ms):
            parts.append(f"【最近想问没问出口的】{_clip(last_text, 80)}")

        comments = _read(COMMENT_FILE)
        records = comments.get("records")
        if isinstance(records, dict):
            records = list(records.values())
        if not isinstance(records, list):
            records = []
        fresh_records = [
            rec
            for rec in records
            if isinstance(rec, dict)
            and _fresh(rec.get("lastCheckedAt") or rec.get("createdAt"), now_ms)
        ]
        recent = []
        for rec in fresh_records[-3:]:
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
        if isinstance(video, dict) and _fresh(bili.get("lastVideoAt"), now_ms):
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
        if not _is_master(event) or _is_group_event(event):
            return
        block = self._block()
        if block:
            req.system_prompt += "\n\n" + block + "\n"
