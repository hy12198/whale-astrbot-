"""鲸鲸的日记与记忆（第 1-2 步）。

理论依据见 docs/鲸鲸-日记与记忆机制设计.md：
  不是按“信息熵”筛，是按三维显著性筛：
    salience = 0.40*情感强度 + 0.35*自我相关 + 0.25*叙事连接

做的事：
  1. 每轮对话结束后，把这一轮记成一条 memory_unit，并算三维分数
  2. /diary 用今天的记忆单元生成第一人称叙事日记（调宿主 LLM）
  3. /diary list 看记忆单元和分数
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
import uuid
from pathlib import Path

from astrbot.api import logger, star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest

DATA_DIR = Path(__file__).parent / "data"
DB_FILE = DATA_DIR / "memory.db"

EMOTION_WORDS = (
    "开心", "难过", "烦", "气", "委屈", "慌", "怕", "累", "喜欢", "讨厌",
    "破防", "无语", "笑死", "哭", "心动", "炸毛", "心疼", "感动", "失落",
    "焦虑", "压力", "舒服", "安心", "犯困", "饿", "想", "急",
)
SELF_WORDS = (
    "我", "你", "我们", "觉得", "认为", "在意", "喜欢", "讨厌", "决定",
    "答应", "想", "打算", "会不会", "要不要", "怕",
)
RELATION_WORDS = ("主人", "鲸鲸", "她", "他", "你", "我们", "一起", "陪")


def _init_db() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_FILE, timeout=10)
    con.execute(
        """CREATE TABLE IF NOT EXISTS memory_units (
            id TEXT PRIMARY KEY,
            at INTEGER,
            session TEXT,
            day TEXT,
            user_msg TEXT,
            reply TEXT,
            faces TEXT,
            salience TEXT,
            total REAL,
            source TEXT
        )"""
    )
    con.execute(
        "CREATE TABLE IF NOT EXISTS diary_entries (day TEXT PRIMARY KEY, text TEXT, written_at INTEGER)"
    )
    con.commit()
    return con


def _score(user_msg: str, reply: str, emotion_intensity: float, recent_words: set[str]) -> dict:
    text = f"{user_msg} {reply}"
    arousal = 3.0 + 1.5 * sum(1 for w in EMOTION_WORDS if w in text) + 4.0 * emotion_intensity
    arousal = min(10.0, round(arousal, 1))

    self_rel = 3.0 + 0.8 * sum(1 for w in SELF_WORDS if w in user_msg)
    self_rel = min(10.0, round(self_rel, 1))

    bigrams = {text[i : i + 2] for i in range(max(0, len(text) - 1))}
    conn = 3.0 + min(6.0, 0.6 * len(bigrams & recent_words))
    conn = min(10.0, round(conn, 1))

    total = round(0.40 * arousal + 0.35 * self_rel + 0.25 * conn, 2)
    return {
        "emotional_arousal": arousal,
        "self_relevance": self_rel,
        "narrative_connectivity": conn,
        "total": total,
    }


def _recent_words(con: sqlite3.Connection, limit: int = 5) -> set[str]:
    rows = con.execute(
        "SELECT user_msg, reply FROM memory_units ORDER BY at DESC LIMIT ?", (limit,)
    ).fetchall()
    words: set[str] = set()
    for user_msg, reply in rows:
        text = f"{user_msg} {reply}"
        words |= {text[i : i + 2] for i in range(max(0, len(text) - 1))}
    return words


def _emotion_intensity() -> float:
    try:
        p = Path(
            r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_whale_emotion\data\emotion-state.json"
        )
        st = json.loads(p.read_text(encoding="utf-8-sig"))
        return float(st.get("intensity") or 0.3)
    except Exception:  # noqa: BLE001
        return 0.3


class Main(star.Star):
    def __init__(self, context: star.Context) -> None:
        self.context = context
        self.con = _init_db()
        self._task = None
        logger.info(f"[whale-diary] 记忆库 {DB_FILE}")

    @filter.on_astrbot_loaded()
    async def start_daily(self, *args, **kwargs) -> None:
        """每天 21:15 左右自动写一次日记（已经写过就跳过）。"""
        import asyncio

        if self._task is None:
            self._task = asyncio.create_task(self._daily_loop())
            logger.info("[whale-diary] 每日日记任务已启动")

    async def _daily_loop(self) -> None:
        import asyncio

        while True:
            try:
                now = time.localtime()
                today = time.strftime("%Y-%m-%d")
                if now.tm_hour == 21 and 15 <= now.tm_min < 30:
                    # 当天最后一条记忆的时间：如果日记比它旧，说明晚上又聊过，要重写
                    row = self.con.execute(
                        "SELECT MAX(at) FROM memory_units WHERE day=?", (today,)
                    ).fetchone()
                    last_at = int((row[0] if row else 0) or 0)
                    diary = self.con.execute(
                        "SELECT written_at FROM diary_entries WHERE day=?", (today,)
                    ).fetchone()
                    diary_at = int((diary[0] if diary else 0) or 0)
                    if last_at > diary_at:
                        await self._write_diary()
                        logger.info(f"[whale-diary] 已自动写 {today} 日记")
                    else:
                        logger.info(f"[whale-diary] {today} 日记已是最新，跳过")
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[whale-diary] 自动日记失败: {exc}")
            await asyncio.sleep(300)

    async def _write_diary(self) -> str:
        """用今天 >=4 分的记忆生成第一人称日记，返回正文（可能为空）。"""
        today = time.strftime("%Y-%m-%d")
        rows = self.con.execute(
            "SELECT at, total, user_msg, reply FROM memory_units WHERE day=? AND total>=4 ORDER BY total DESC LIMIT 10",
            (today,),
        ).fetchall()
        if not rows:
            return ""
        material = "\n".join(
            f"[{total}] {time.strftime('%H:%M', time.localtime(at / 1000))} 主人：{msg[:80]}｜你：{reply[:100]}"
            for at, total, msg, reply in rows
        )
        prompt = (
            "你要写今天的日记。不是流水账，是给自己讲的故事。\n"
            "要求：第一人称；有情绪、有判断、有还没想明白的事；"
            "不总结、不升华、不列点；允许很短；允许只写一句吐槽。\n"
            f"今天的素材（括号里是重要性分数）：\n{material}\n\n直接写日记正文，不要标题。"
        )
        try:
            umo = ""
            prov_id = await self.context.get_current_chat_provider_id(umo)
            resp = await self.context.llm_generate(
                chat_provider_id=prov_id, prompt=prompt
            )
            text = (getattr(resp, "completion_text", "") or "").strip()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[whale-diary] 生成失败: {exc}")
            return ""
        if not text:
            return ""
        self.con.execute(
            "INSERT OR REPLACE INTO diary_entries VALUES (?,?,?)",
            (today, text, int(time.time() * 1000)),
        )
        self.con.commit()
        # 同步落盘到星汐档案根目录，让「她写的日记」和「微信日记」在一起
        try:
            out_dir = Path(r"D:\DeepSeekHarness\memory\日记")
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / f"{today}.md").write_text(
                f"# {today}\n\n{text}\n", encoding="utf-8"
            )
        except OSError as exc:
            logger.warning(f"[whale-diary] 落盘失败: {exc}")
        return text

    @filter.on_decorating_result()
    async def record_turn(self, event: AstrMessageEvent) -> None:
        """每轮回复发送前记录。

        不用 after_message_sent：relay 架构下回复走 SSE，不经过 platform 发送，
        OnAfterMessageSentEvent 只有命令回复才会触发。
        """
        try:
            user_msg = (event.get_message_str() or "").strip()
            result = event.get_result()
            reply = (result.get_plain_text() if result else "") or ""
        except Exception:  # noqa: BLE001
            return
        if not user_msg:
            return
        recent = _recent_words(self.con)
        sal = _score(user_msg, reply, _emotion_intensity(), recent)
        now = int(time.time() * 1000)
        day = time.strftime("%Y-%m-%d")
        faces = {
            "information": user_msg[:120],
            "thought": "",
            "feeling": "",
        }
        try:
            self.con.execute(
                "INSERT OR REPLACE INTO memory_units VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    uuid.uuid4().hex[:16],
                    now,
                    str(getattr(event, "unified_msg_origin", "")),
                    day,
                    user_msg[:500],
                    reply[:800],
                    json.dumps(faces, ensure_ascii=False),
                    json.dumps(sal, ensure_ascii=False),
                    sal["total"],
                    "chat",
                ),
            )
            self.con.commit()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[whale-diary] 写入失败: {exc}")

    def _search(self, query: str, limit: int = 4, days: int = 30) -> list[tuple]:
        """按 2-gram 重叠 + salience 加权，跨天检索记忆单元。"""
        q = re.sub(r"\s+", "", query or "")
        if len(q) < 2:
            return []
        qgrams = {q[i : i + 2] for i in range(len(q) - 1)}
        cutoff = int((time.time() - days * 86400) * 1000)
        rows = self.con.execute(
            "SELECT at, total, day, user_msg FROM memory_units WHERE at>=? ORDER BY at DESC LIMIT 300",
            (cutoff,),
        ).fetchall()
        scored: list[tuple[float, tuple]] = []
        for at, total, day, user_msg in rows:
            text = re.sub(r"\s+", "", user_msg or "")
            if len(text) < 2:
                continue
            tgrams = {text[i : i + 2] for i in range(len(text) - 1)}
            hit = qgrams & tgrams
            # 一条长问句的 bigram 很多，命中一两个词是常态；
            # 按“命中个数”而不是“命中比例”筛，否则长句永远召回不到。
            if len(hit) < 2:
                continue
            overlap = len(hit) / max(1, len(qgrams))
            score = overlap * 0.7 + (float(total or 0) / 10.0) * 0.3
            scored.append((score, (at, total, day, user_msg)))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [item for _, item in scored[:limit]]

    @filter.on_llm_request()
    async def inject_diary(
        self, event: AstrMessageEvent, req: ProviderRequest
    ) -> None:
        """把最近写的日记、高分记忆、按问题翻到的旧事注回 system。

        没有就什么都不加——不硬凑。
        """
        today = time.strftime("%Y-%m-%d")
        blocks: list[str] = []

        row = self.con.execute(
            "SELECT text FROM diary_entries WHERE day=?", (today,)
        ).fetchone()
        if row and row[0]:
            text = row[0].strip()
            if len(text) > 420:
                text = text[:420] + "…"
            blocks.append("【你今天写的日记】\n" + text)

        rows = self.con.execute(
            "SELECT total, user_msg FROM memory_units WHERE day=? AND total>=6 ORDER BY total DESC LIMIT 5",
            (today,),
        ).fetchall()
        if rows:
            lines = [f"- [{t}] {m[:60]}" for t, m in rows]
            blocks.append("【你心里记着的事】\n" + "\n".join(lines))

        # 按当前问题跨天翻旧事（排除今天已注入的）
        hits = [
            h for h in self._search(req.prompt or "") if h[2] != today
        ]
        if hits:
            lines = [
                f"- [{day} {total}] {msg[:60]}" for _at, total, day, msg in hits
            ]
            blocks.append("【你翻到的旧事】\n" + "\n".join(lines))

        if blocks:
            req.system_prompt += "\n\n" + "\n\n".join(blocks) + "\n"

    @filter.command("diary")
    async def diary(self, event: AstrMessageEvent, args: str = ""):
        arg = (args or "").strip()
        today = time.strftime("%Y-%m-%d")
        if arg == "list":
            rows = self.con.execute(
                "SELECT at, total, user_msg FROM memory_units WHERE day=? ORDER BY total DESC LIMIT 12",
                (today,),
            ).fetchall()
            if not rows:
                yield event.plain_result("今天还没有记忆单元。")
                return
            lines = ["今天的高分记忆："]
            for at, total, msg in rows:
                t = time.strftime("%H:%M", time.localtime(at / 1000))
                lines.append(f"- [{total}] {t} {msg[:50]}")
            yield event.plain_result("\n".join(lines))
            return

        # 生成今天的日记
        text = await self._write_diary()
        if not text:
            yield event.plain_result("今天没什么想说的，不写也行。")
            return
        yield event.plain_result(text)

