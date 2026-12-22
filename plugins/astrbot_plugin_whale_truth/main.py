"""真实状态：让她说的「我在干什么」有据可查。

问题：她说「刷首页」，但 bili_browse 今天可能根本没刷；她说「看了某个视频」，
但记忆里没有。这不是撒谎，是**没人告诉她真实状态**，她只能编。

本插件在每次对话前，把「她真的做了什么」注入 system：
  - 今天刷了几次B站、最近一次什么时候刷（标题归 bili_browse，不在这里重复）
  - 今天写没写日记

心愿清单归 whale_wants；2026-12-16 X-2 去重，本插件不再重复注心愿。

只注入事实，不加规则——规则交给 fish_tone（那边加「只能说说得出口的事」）。
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from astrbot.api import logger, star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest

BILI_STATE = Path(
    r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_bili_browse\data\state.json"
)
# X-2：心愿注入归 whale_wants；路径保留给回归测试（构造 want 也不该再出现在本插件）
WANTS = Path(
    r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_whale_wants\data\wants.json"
)
DIARY_DB = Path(
    r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_whale_diary\data\memory.db"
)


def _is_group_event(event) -> bool:
    """C-64：她的真实状态（B站次数/日记状态）不在群聊里注入。"""
    try:
        return "GroupMessage" in str(event.unified_msg_origin or "")
    except Exception:  # noqa: BLE001
        return False


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _ago(ts_ms: int) -> str:
    if not ts_ms:
        return ""
    diff = time.time() - ts_ms / 1000
    if diff < 60:
        return "刚刚"
    if diff < 3600:
        return f"{int(diff // 60)} 分钟前"
    if diff < 86400:
        return f"{int(diff // 3600)} 小时前"
    return f"{int(diff // 86400)} 天前"


class Main(star.Star):
    def __init__(self, context: star.Context) -> None:
        self.context = context
        logger.info("[whale-truth] 真实状态插件已加载")

    @filter.on_llm_request()
    async def inject_truth(
        self, event: AstrMessageEvent, req: ProviderRequest
    ) -> None:
        if _is_group_event(event):
            return
        today = time.strftime("%Y-%m-%d")
        lines: list[str] = []

        # ---- B站：今天刷了没有（标题归 bili_browse；这里只记次数/时间，防编造） ----
        state = _read_json(BILI_STATE)
        rounds = state.get("rounds") or []
        todays = [
            r
            for r in rounds
            if time.strftime("%Y-%m-%d", time.localtime(int(r.get("at") or 0) / 1000))
            == today
        ]
        if todays:
            last = todays[-1]
            lines.append(
                f"【B站：你今天真的刷了 {len(todays)} 次】"
                f"最近一次 {_ago(int(last.get('at') or 0))}"
            )
        else:
            lines.append(
                "【B站：你今天还没刷过】"
                "别说是刷首页刷到的——那是编的。你可以说「还没刷」「懒得刷」。"
            )

        # ---- 日记：今天写没写 ----
        try:
            import sqlite3

            con = sqlite3.connect(DIARY_DB)
            row = con.execute(
                "SELECT written_at FROM diary_entries WHERE day=?", (today,)
            ).fetchone()
            con.close()
            if row:
                lines.append(f"【日记：今天已经写了（{_ago(int(row[0]))}）】")
            else:
                lines.append("【日记：今天还没写】别假装写过。")
        except Exception:  # noqa: BLE001
            pass

        if lines:
            req.system_prompt += (
                "\n\n【你真实的状态——说事之前先看这里】\n"
                + "\n".join(lines)
                + "\n"
                "只能按这里写的说。上面没写的「事实」，不许编。\n"
                "另外：你一说出「我想…」「好想…」「改天要…」这类具体心愿，"
                "必须调用 wish 记下来。不记的话说完就没了，主人会记得你说过，"
                "你却忘了——那比不说更伤人。\n"
            )
