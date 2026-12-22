"""鲸鲸面板（最简版）：每天生成一个 today.md，一页看完她今天什么样。

不依赖 WebUI，你直接打开文件就能看：
  D:\\DeepSeekHarness\\memory\\today.md

每天 21:40 自动生成一份；也可以用 /whale 手动刷新。
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from astrbot.api import logger, star
from astrbot.api.event import AstrMessageEvent, filter

OUT = Path(r"D:\DeepSeekHarness\memory\today.md")
ASTRBOT_DB = Path(r"D:\whale-astrbot\AstrBot\data\data_v4.db")
SELF = Path(
    r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_whale_self\data\persona-self\self.json"
)
DIARY_DB = Path(
    r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_whale_diary\data\memory.db"
)
WANTS = Path(
    r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_whale_wants\data\wants.json"
)
EMOTION = Path(
    r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_whale_emotion\data\emotion-state.json"
)
MISTAKES = Path(
    r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_whale_evolve\data\mistakes.json"
)
CARD = Path(r"D:\DeepSeekHarness\memory\记忆卡.md")

MASTER_WXID = "wxid_c5jpthmgpy6222"
OWNER_PRIVATE_TAIL = f"wechat:private:{MASTER_WXID}"
OWNER_SESSION_LIKE = f"%!{OWNER_PRIVATE_TAIL}"
OWNER_MIGRATED_SESSION = f"migrated:{MASTER_WXID}"
OWNER_SESSION_COND = "(session LIKE ? OR session = ? OR session = ?)"
OWNER_SESSION_ARGS = (OWNER_SESSION_LIKE, OWNER_PRIVATE_TAIL, OWNER_MIGRATED_SESSION)


def _is_master(event: AstrMessageEvent) -> bool:
    try:
        return str(event.get_sender_id() or "") == MASTER_WXID
    except Exception:  # noqa: BLE001
        return False


def _is_group_event(event) -> bool:
    """C-66：面板含日记/自我/心愿/错误，不在群里显示。"""
    try:
        return "GroupMessage" in str(event.unified_msg_origin or "")
    except Exception:  # noqa: BLE001
        return False


def _read(path: Path, fallback=None):
    try:
        if path.suffix == ".json":
            return json.loads(path.read_text(encoding="utf-8-sig"))
        return path.read_text(encoding="utf-8-sig")
    except Exception:  # noqa: BLE001
        return fallback


def _trait_word(name: str, v: float) -> str:
    if v >= 0.9:
        return f"特别{name}"
    if v >= 0.7:
        return f"挺{name}"
    if v >= 0.4:
        return f"有点{name}"
    return f"偶尔有点{name}"


class Main(star.Star):
    def __init__(self, context: star.Context) -> None:
        self.context = context
        self._task = None
        logger.info("[whale-dashboard] 面板插件已加载")

    def _build(self) -> str:
        today = time.strftime("%Y-%m-%d")
        now = time.strftime("%H:%M")
        lines = [f"# 鲸鲸的今天（{today} {now} 生成）", ""]

        # 性格
        self_data = _read(SELF, {}) or {}
        traits = self_data.get("traits") or {}
        if traits:
            lines.append("## 性格")
            lines.append(
                "、".join(_trait_word(k, float(v)) for k, v in traits.items())
            )
            lines.append("")

        # 目标
        goals = self_data.get("goals") or []
        if goals:
            lines.append("## 她想成为的样子")
            lines += [f"- {g.get('text')}" for g in goals]
            lines.append("")

        # 情绪
        emo = _read(EMOTION, {}) or {}
        if emo:
            lines.append("## 现在的情绪")
            lines.append(
                f"- 底色：{emo.get('baseline')}（强度 {emo.get('intensity')}）"
            )
            lines.append("")

        # 今天写的日记
        try:
            import sqlite3

            con = sqlite3.connect(DIARY_DB)
            row = con.execute(
                "SELECT text FROM diary_entries WHERE day=?", (today,)
            ).fetchone()
            units = con.execute(
                "SELECT COUNT(*) FROM memory_units WHERE day=? AND " + OWNER_SESSION_COND,
                (today, *OWNER_SESSION_ARGS),
            ).fetchone()[0]
            con.close()
            lines.append("## 今天")
            lines.append(f"- 记忆单元：{units} 条")
            if row and row[0]:
                lines.append("")
                lines.append("### 她写的日记")
                lines.append(row[0].strip())
            lines.append("")
        except Exception:  # noqa: BLE001
            pass

        # 心愿
        wants = _read(WANTS, {}) or {}
        items = wants.get("items") or []
        pending = [i for i in items if i.get("status") == "want"]
        done = [i for i in items if i.get("status") == "done"]
        if pending or done:
            lines.append("## 心愿")
            for i in pending[:5]:
                lines.append(f"- [想做] {i.get('text')}")
            for i in done[-3:]:
                lines.append(f"- [做完] {i.get('text')}")
            lines.append("")

        # 最近搞砸的
        m = _read(MISTAKES, {}) or {}
        recent = [i for i in (m.get("items") or []) if not i.get("reviewed")][-3:]
        if recent:
            lines.append("## 最近搞砸的（还没回顾）")
            lines += [f"- {i.get('text')}" for i in recent]
            lines.append("")

        # 看法
        card = _read(CARD, "") or ""
        if "## 我对你的看法" in card:
            views = card.split("## 我对你的看法", 1)[1].strip()
            lines.append("## 她怎么看你的")
            lines.append(views)
            lines.append("")

        # 今天烧的 token（成本监控）
        try:
            con = sqlite3.connect(ASTRBOT_DB)
            rows = con.execute(
                # C-52：created_at 存的是 UTC，必须转成本地日期再比
                "SELECT token_input_other, token_input_cached, token_output "
                "FROM chat_request_stats "
                "WHERE date(created_at,'localtime')=date('now','localtime')"
            ).fetchall()
            con.close()
            if rows:
                inp = sum(int(r[0] or 0) for r in rows)
                cached = sum(int(r[1] or 0) for r in rows)
                out = sum(int(r[2] or 0) for r in rows)
                lines.append("## 今天烧的 token")
                lines.append(
                    f"- 请求 {len(rows)} 次 | 输入 {inp:,}（缓存命中 {cached:,}）| 输出 {out:,}"
                )
                lines.append("")
        except Exception:  # noqa: BLE001
            pass

        return "\n".join(lines)

    @filter.command("whale")
    async def whale(self, event: AstrMessageEvent):
        # C-52：面板含日记/自我/心愿/错误，只对主人开放；C-66 排群聊
        if not _is_master(event) or _is_group_event(event):
            yield event.plain_result("这个只对主人开放。")
            return
        try:
            OUT.parent.mkdir(parents=True, exist_ok=True)
            OUT.write_text(self._build(), encoding="utf-8")
            yield event.plain_result(f"面板已刷新：{OUT}")
        except OSError as exc:
            yield event.plain_result(f"写不了：{exc}")

    @filter.on_astrbot_loaded()
    async def start_loop(self, *args, **kwargs) -> None:
        import asyncio

        if self._task is None:
            self._task = asyncio.create_task(self._loop())
            logger.info("[whale-dashboard] 每日面板任务已启动（21:40）")

    async def _loop(self) -> None:
        import asyncio

        last = ""
        while True:
            try:
                now = time.localtime()
                today = time.strftime("%Y-%m-%d")
                if now.tm_hour == 21 and now.tm_min >= 40 and last != today:
                    last = today
                    OUT.parent.mkdir(parents=True, exist_ok=True)
                    OUT.write_text(self._build(), encoding="utf-8")
                    logger.info(f"[whale-dashboard] 已生成 {today} 面板")
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[whale-dashboard] 生成失败: {exc}")
            await asyncio.sleep(300)
