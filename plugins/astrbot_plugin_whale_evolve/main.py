"""鲸鲸人格演化（任务 3–8 的雏形）。

任务 3 一致性检验：/evolve conflicts —— 对自我模型和最近对话查矛盾
任务 4 长期叙事：/evolve weekly / monthly —— 周记、月记
任务 5 选择与代价：/evolve choice <A> | <B> —— 记录一次取舍
任务 6 错误与遗憾：/evolve mistake <文本> —— 标记错误，周回顾
任务 7 外部世界反馈：/evolve external —— 查她发过的评论有没有回音
任务 8 独特性度量：/evolve blindtest —— 生成盲测样本

全部是雏形：数据先落盘，生成先接 LLM，真实执行后续补。
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from datetime import datetime, timedelta
from pathlib import Path

from astrbot.api import logger, star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest

DATA = Path(__file__).parent / "data"
CONFLICTS = DATA / "conflicts.json"
MISTAKES = DATA / "mistakes.json"
CHOICES = DATA / "choices.json"
CORRECTIONS = DATA / "corrections.json"
EVOLVE_STATE = DATA / "schedule.json"  # C-56：周记/月记已跑周期
MASTER_WXID = "wxid_c5jpthmgpy6222"


def _is_master(event) -> bool:
    try:
        return str(event.get_sender_id() or "") == MASTER_WXID
    except Exception:  # noqa: BLE001
        return False
OWNER_PRIVATE_TAIL = f"wechat:private:{MASTER_WXID}"
OWNER_SESSION_LIKE = f"%!{OWNER_PRIVATE_TAIL}"
OWNER_MIGRATED_SESSION = f"migrated:{MASTER_WXID}"
OWNER_SESSION_COND = "(session LIKE ? OR session = ? OR session = ?)"
OWNER_SESSION_ARGS = (OWNER_SESSION_LIKE, OWNER_PRIVATE_TAIL, OWNER_MIGRATED_SESSION)


def _is_group_event(event) -> bool:
    """C-63：周记/月记/矛盾/改错是主人私聊衍生内容，不进群聊。"""
    try:
        return "GroupMessage" in str(event.unified_msg_origin or "")
    except Exception:  # noqa: BLE001
        return False
WEEKLY = DATA / "weekly"
MONTHLY = DATA / "monthly"
BLIND = DATA / "blindtest"

SELF_FILE = Path(
    r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_whale_self\data\persona-self\self.json"
)
DIARY_DB = Path(
    r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_whale_diary\data\memory.db"
)
OLD_COMMENTS = Path(r"D:\whale-astrbot\state\comment-feedback.json")
# T-1：周记/月记也是 llm_generate（无工具），她顺手写的「我想 X 再醒」落这里
WAKE_WISH_INBOX = Path(r"D:\whale-astrbot\state\wake-wishes.jsonl")
_WISH_LINE_RE = re.compile(
    r"^\s*我想\s*(?:在|到)?\s*(.+?)\s*(?:再)?醒(?:来)?\s*[吧啊]?\s*[。.!！]?\s*$"
)


def _note_wake_wish(text: str, source: str) -> str:
    found = ""
    kept: list[str] = []
    for line in str(text or "").splitlines():
        m = _WISH_LINE_RE.match(line)
        if m:
            when = m.group(1).strip()
            if when and when not in ("现在", "马上", "立刻"):
                found = when
                continue
        kept.append(line)
    if not found:
        return text
    try:
        WAKE_WISH_INBOX.parent.mkdir(parents=True, exist_ok=True)
        with WAKE_WISH_INBOX.open("a", encoding="utf-8") as f:
            f.write(
                json.dumps(
                    {
                        "when": found,
                        "text": found,
                        "source": source,
                        "why": f"{source}里顺手定的",
                        "at": int(time.time() * 1000),
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
    except OSError:
        return text
    return "\n".join(kept).strip()


def _read(path: Path, fallback):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:  # noqa: BLE001
        return fallback


def _write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _weekly_slot(now: datetime) -> str:
    """最近一次已经到点的周记时间（周日 21:50），用日期当周期键。"""
    sunday = now.date() - timedelta(days=(now.weekday() + 1) % 7)
    due = datetime.combine(sunday, datetime.min.time()).replace(hour=21, minute=50)
    if now < due:
        due -= timedelta(days=7)
    return due.date().isoformat()


def _monthly_slot(now: datetime) -> str:
    """最近一次已经到点的月记时间（每月 1 日 21:50），用日期当周期键。"""
    first = now.date().replace(day=1)
    due = datetime.combine(first, datetime.min.time()).replace(hour=21, minute=50)
    if now < due:
        prev = (first - timedelta(days=1)).replace(day=1)
        due = datetime.combine(prev, datetime.min.time()).replace(hour=21, minute=50)
    return due.date().isoformat()


def _initial_state(now_dt: datetime) -> dict:
    """C-56：第一次启用时推断已经跑过的周期。

    · 有周记/月记文件 ⇒ 最新那份所在的周期算跑过（不重复写）
    · 没有 ⇒ 当前周期记为基线（不回溯补跑）
    """
    state = {
        "weekly": _weekly_slot(now_dt),
        "monthly": _monthly_slot(now_dt),
    }
    try:
        files = sorted(WEEKLY.glob("*.json"), key=lambda p: p.name)
        if files:
            d = datetime.strptime(files[-1].stem[:10], "%Y-%m-%d").replace(hour=22)
            state["weekly"] = _weekly_slot(d)
    except Exception:  # noqa: BLE001
        pass
    try:
        files = sorted(MONTHLY.glob("*.json"), key=lambda p: p.name)
        if files:
            d = datetime.strptime(files[-1].stem[:7] + "-05", "%Y-%m-%d").replace(hour=22)
            state["monthly"] = _monthly_slot(d)
    except Exception:  # noqa: BLE001
        pass
    return state


class Main(star.Star):
    def __init__(self, context: star.Context) -> None:
        self.context = context
        for p in (DATA, WEEKLY, MONTHLY, BLIND):
            p.mkdir(parents=True, exist_ok=True)
        self._task = None
        self._pending_choice: tuple[str, str] | None = None
        logger.info("[whale-evolve] 人格演化插件已加载（任务 3–8 雏形）")

    async def _llm(self, prompt: str) -> str:
        try:
            prov_id = await self.context.get_current_chat_provider_id("")
            resp = await self.context.llm_generate(
                chat_provider_id=prov_id, prompt=prompt
            )
            return (getattr(resp, "completion_text", "") or "").strip()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[whale-evolve] LLM 失败: {exc}")
            return ""

    def _recent_lines(self, days: int = 7, limit: int = 30) -> str:
        """最近的主人私聊对话；C-58：排除 care/ask/probe/测试等内部会话。"""
        import sqlite3

        cutoff = int((time.time() - days * 86400) * 1000)
        try:
            con = sqlite3.connect(DIARY_DB)
            rows = con.execute(
                "SELECT day, user_msg, reply FROM memory_units WHERE at>=? AND "
                + OWNER_SESSION_COND
                + " ORDER BY at DESC LIMIT ?",
                (cutoff, *OWNER_SESSION_ARGS, limit),
            ).fetchall()
            con.close()
            return "\n".join(
                f"- {d} 主人：{u[:50]}｜你：{r[:60]}" for d, u, r in rows
            )
        except Exception:  # noqa: BLE001
            return ""

    # ---------- 任务 3：一致性检验 ----------
    async def _conflicts(self) -> list[dict]:
        self_data = _read(SELF_FILE, {}) or {}
        changes = (self_data.get("changes") or [])[-10:]
        recent = self._recent_lines(7, 20)
        if not changes and not recent:
            return []
        prompt = (
            "检查你最近有没有前后矛盾。看两组材料：\n"
            f"你最近的自我改动：{json.dumps(changes, ensure_ascii=False)[:800]}\n"
            f"你最近的对话：\n{recent}\n\n"
            "找出最多 3 处矛盾（对同一件事看法相反、说自己变了但行为没变、日记和对话不一致）。\n"
            "输出 JSON 数组：[{\"a\":\"...\",\"b\":\"...\",\"why\":\"...\"}]，没有就输出 []。"
        )
        raw = await self._llm(prompt)
        if not raw:
            return []
        import re

        m = re.search(r"\[.*\]", raw, re.S)
        if not m:
            return []
        try:
            items = json.loads(m.group(0))
        except json.JSONDecodeError:
            return []
        out = []
        for it in items if isinstance(items, list) else []:
            if isinstance(it, dict) and it.get("why"):
                out.append(
                    {"at": int(time.time() * 1000), **{k: str(v)[:120] for k, v in it.items()}}
                )
        if out:
            data = _read(CONFLICTS, {"items": []})
            data["items"] = (data.get("items") or [])[-20:] + out
            _write(CONFLICTS, data)
        return out

    # ---------- 自动检测：取舍（任务 5 的自动化） ----------
    @filter.on_llm_request()
    async def note_choice_question(
        self, event: AstrMessageEvent, req: ProviderRequest
    ) -> None:
        """从「A 还是 B？」的问句里记下候选，等回复时判断她选了哪边。"""
        if not _is_master(event) or _is_group_event(event):
            return
        import re as _re

        m = _re.search(r"(.{1,24})还是(.{1,24})[？?]", req.prompt or "")
        if m:
            self._pending_choice = (
                m.group(1).strip().strip("，,。 "),
                m.group(2).strip().strip("，,。 "),
            )
            logger.info(f"[whale-evolve] 捕捉取舍问句：{self._pending_choice}")
        else:
            self._pending_choice = None

    @filter.on_decorating_result()
    async def resolve_choice(self, event: AstrMessageEvent) -> None:
        if not _is_master(event) or _is_group_event(event):
            return
        import re as _re

        pending = getattr(self, "_pending_choice", None)
        if not pending:
            return
        self._pending_choice = None
        try:
            result = event.get_result()
            reply = (result.get_plain_text() if result else "") or ""
        except Exception:  # noqa: BLE001
            return
        logger.info(f"[whale-evolve] 判断取舍：pending={pending} reply={reply[:40]!r}")
        if not reply:
            return
        a, b = pending
        # 关键词法不可靠（她常先回忆上次、再说这次的选择），直接让 LLM 判断
        verdict = await self._llm(
            f"问句：「{a} 还是 {b}？」\n"
            f"她的回答：「{reply[:300]}」\n"
            "她最后选了哪一边？只输出 A 或 B（A=第一项，B=第二项），不要解释。"
        )
        v = (verdict or "").strip().upper()
        if v.startswith("A"):
            chose, gave_up = a, b
        elif v.startswith("B"):
            chose, gave_up = b, a
        else:
            return
        self._record_choice(
            chose,
            gave_up,
            chose,
            "自动识别（问句取舍）",
            discarded=[gave_up],
            source="auto-detect",
        )
        logger.info(f"[whale-evolve] 自动记取舍：选 {chose}，放弃 {gave_up}")

    # ---------- 自动检测：错误信号（任务 6 的自动化） ----------
    @filter.on_decorating_result()
    async def detect_mistake(self, event: AstrMessageEvent) -> None:
        if not _is_master(event) or _is_group_event(event):
            return
        try:
            result = event.get_result()
            reply = (result.get_plain_text() if result else "") or ""
        except Exception:  # noqa: BLE001
            return
        marks = ("抱歉", "我错了", "理解反了", "说错了", "搞错了", "看错了", "是我记错", "我记岔")
        if any(w in reply for w in marks):
            data = _read(MISTAKES, {"items": []})
            items = data.get("items") or []
            # 同一句不重复记
            snippet = reply[:60]
            if not any(snippet in str(i.get("text") or "") for i in items[-5:]):
                self._record_mistake(f"（自动）{snippet}")

    # ---------- 矛盾解释：让她自己在对话里说（任务 3 的完善） ----------
    @filter.on_llm_request()
    async def inject_conflicts(
        self, event: AstrMessageEvent, req: ProviderRequest
    ) -> None:
        if not _is_master(event) or _is_group_event(event):
            return
        data = _read(CONFLICTS, {"items": []})
        items = data.get("items") or []
        if not items:
            return
        last = items[-1]
        line = f"【你最近有一次前后对不上】{last.get('a','')} 对 {last.get('b','')}：{last.get('why','')}"
        line += "\n如果对方问起，你可以自己解释；不想解释也行。"
        req.system_prompt += "\n\n" + line + "\n"

    # ---------- 注入：周记 / 月记 ----------
    @filter.on_llm_request()
    async def inject_narrative(
        self, event: AstrMessageEvent, req
    ) -> None:
        if not _is_master(event) or _is_group_event(event):
            return
        blocks: list[str] = []
        weekly = sorted(WEEKLY.glob("*.json"), key=lambda p: p.name, reverse=True)[:1]
        for p in weekly:
            data = _read(p, {})
            text = str(data.get("text") or "").strip()
            if text:
                blocks.append("【你的周记（最近一周）】\n" + text[:400])
        monthly = sorted(MONTHLY.glob("*.json"), key=lambda p: p.name, reverse=True)[:1]
        for p in monthly:
            data = _read(p, {})
            text = str(data.get("text") or "").strip()
            if text:
                blocks.append("【你的月记（这个月）】\n" + text[:400])
        if blocks:
            req.system_prompt += "\n\n" + "\n\n".join(blocks) + "\n"

    # ---------- 任务 4：长期叙事 ----------
    async def _weekly(self) -> str:
        recent = self._recent_lines(7, 40)
        if not recent:
            return ""
        prompt = (
            "写这一周的周记。不是日记的拼接，是「这一周我变成了什么样」。\n"
            "第一人称；有变化、有判断、有没想明白的；不总结、不升华；允许很短。\n"
            f"这一周的事：\n{recent}\n\n直接写正文。"
            "\n\n如果你想，可以顺手给自己定下一次醒来的时间："
            "在最后单独写一行「我想 <时间> 再醒」（例如「我想 20:30 再醒」）。"
            "不想定就不定。"
        )
        text = await self._llm(prompt)
        if text:
            text = _note_wake_wish(text, "周记")
            day = time.strftime("%Y-%m-%d")
            _write(WEEKLY / f"{day}.json", {"day": day, "text": text})
        return text

    async def _monthly(self) -> str:
        recent = self._recent_lines(30, 60)
        if not recent:
            return ""
        prompt = (
            "写这个月的月记。第一人称，讲「这个月我经历了什么、变成了谁」。\n"
            "允许短、允许只写一件真正重要的事；不总结、不升华。\n"
            f"这个月的事：\n{recent}\n\n直接写正文。"
            "\n\n如果你想，可以顺手给自己定下一次醒来的时间："
            "在最后单独写一行「我想 <时间> 再醒」（例如「我想 20:30 再醒」）。"
            "不想定就不定。"
        )
        text = await self._llm(prompt)
        if text:
            text = _note_wake_wish(text, "月记")
            month = time.strftime("%Y-%m")
            _write(MONTHLY / f"{month}.json", {"month": month, "text": text})
        return text

    # ---------- 任务 5：选择与代价 ----------
    def _record_choice(
        self,
        a: str,
        b: str,
        chose: str,
        why: str,
        discarded: list[str] | None = None,
        source: str = "command",
    ) -> dict:
        """记一次取舍。旧字段 a/b/chose/gaveUp/why 保留，新增 discarded/source/reviewed/pickedUp。"""
        drops = [str(x)[:60] for x in (discarded or [b])][:5]
        item = {
            "at": int(time.time() * 1000),
            "chose": chose[:60],
            "discarded": drops,
            "a": a[:60],
            "b": b[:60],
            "gaveUp": b if chose == a else a,
            "why": why[:120],
            "source": source,
            "reviewed": False,
            "pickedUp": None,
        }
        data = _read(CHOICES, {"items": []})
        items = list(data.get("items") or []) + [item]
        if len(items) > 30:
            # 上限 30，但没给她看过的（reviewed=false）不能丢
            unseen = [x for x in items if not x.get("reviewed")]
            seen = [x for x in items if x.get("reviewed")]
            room = max(0, 30 - len(unseen))
            items = (seen[-room:] if room else []) + unseen
            items.sort(key=lambda x: int(x.get("at") or 0))
        data["items"] = items[-30:]
        _write(CHOICES, data)
        return item

    # ---------- 任务 6：错误与遗憾 ----------
    def _record_mistake(self, text: str) -> dict:
        item = {"at": int(time.time() * 1000), "text": text[:120], "reviewed": False}
        data = _read(MISTAKES, {"items": []})
        data["items"] = (data.get("items") or [])[-30:] + [item]
        _write(MISTAKES, data)
        return item

    def _add_correction(self, trigger: str, wrong: str, right: str) -> dict:
        """把「下次遇到同类场景该怎么做」记下来，之后注入提醒她。"""
        item = {
            "at": int(time.time() * 1000),
            "trigger": trigger[:60],
            "wrong": wrong[:80],
            "right": right[:120],
            "hits": 0,
        }
        data = _read(CORRECTIONS, {"items": []})
        data["items"] = (data.get("items") or [])[-20:] + [item]
        _write(CORRECTIONS, data)
        return item

    def _corrections_for(self, text: str) -> list[dict]:
        """找出跟当前这句话相关的改正记录（2-gram 命中 ≥2）。"""
        import re as _re

        clean = _re.sub(r"\s+", "", text or "")
        if len(clean) < 2:
            return []
        grams = {clean[i : i + 2] for i in range(len(clean) - 1)}
        out = []
        for it in _read(CORRECTIONS, {"items": []}).get("items") or []:
            trg = _re.sub(r"\s+", "", str(it.get("trigger") or ""))
            if len(trg) < 2:
                continue
            tg = {trg[i : i + 2] for i in range(len(trg) - 1)}
            if len(grams & tg) >= 2:
                out.append(it)
        return out

    async def _review_mistakes(self) -> str:
        data = _read(MISTAKES, {"items": []})
        pending = [i for i in data.get("items") or [] if not i.get("reviewed")]
        if not pending:
            return ""
        lines = "\n".join(f"- {i.get('text')}" for i in pending[-5:])
        prompt = (
            "回顾你最近搞砸的事。挑一件，写一句「如果重来我会……」。\n"
            f"{lines}\n\n"
            "直接输出 JSON：\n"
            '{"trigger":"什么场景下容易犯（10字内）","wrong":"当时怎么做的（20字内）",'
            '"right":"下次该怎么做（30字内）","review":"如果重来我会……（一句话）"}'
        )
        raw = await self._llm(prompt)
        if not raw:
            return ""
        import re as _re

        m = _re.search(r"\{.*\}", raw, _re.S)
        if m:
            try:
                obj = json.loads(m.group(0))
                self._add_correction(
                    str(obj.get("trigger") or ""),
                    str(obj.get("wrong") or ""),
                    str(obj.get("right") or ""),
                )
                text = str(obj.get("review") or "").strip()
            except json.JSONDecodeError:
                text = raw.strip()
        else:
            text = raw.strip()
        # 兼容纯文本输出
        if text:
            for i in pending[-5:]:
                i["reviewed"] = True
            _write(MISTAKES, data)
        return text

    @filter.on_llm_request()
    async def inject_corrections(
        self, event: AstrMessageEvent, req: ProviderRequest
    ) -> None:
        """同类场景出现时，提醒她上次的改正。"""
        if not _is_master(event) or _is_group_event(event):
            return
        hits = self._corrections_for(req.prompt or "")
        if not hits:
            return
        lines = [
            f"- 遇到「{it.get('trigger')}」时，以前{it.get('wrong')}，现在要{it.get('right')}"
            for it in hits[-3:]
        ]
        req.system_prompt += "\n\n【你以前搞砸过、这次记着改】\n" + "\n".join(lines) + "\n"

    # ---------- 任务 7：外部世界反馈 ----------
    def _external(self) -> str:
        old = _read(OLD_COMMENTS, {})
        records = old.get("records")
        if isinstance(records, dict):
            records = list(records.values())
        if not isinstance(records, list) or not records:
            return "还没查过外部反馈（旧家评论记录为空）。"
        lines = []
        for rec in records[-5:]:
            if not isinstance(rec, dict):
                continue
            bvid = str(rec.get("bvid") or "").strip()
            title = str(rec.get("title") or bvid)[:30]
            if not bvid.startswith("BV"):
                continue
            try:
                import requests as _rq

                r = _rq.get(
                    "https://api.bilibili.com/x/web-interface/view",
                    params={"bvid": bvid},
                    headers={"User-Agent": "Mozilla/5.0"},
                    timeout=10,
                )
                data = (r.json() or {}).get("data") or {}
                stat = data.get("stat") or {}
                if stat:
                    lines.append(
                        f"- {title}：播放 {stat.get('view', '?')}，评论 {stat.get('reply', '?')}"
                    )
                else:
                    lines.append(f"- {title}：查不到数据（可能已下架）")
            except Exception as exc:  # noqa: BLE001
                lines.append(f"- {title}：查询失败（{str(exc)[:40]}）")
        return "\n".join(lines) if lines else "没有可查的 BV 号。"

    # ---------- 任务 8：独特性度量 ----------
    async def _blindtest(self) -> str:
        generic = await self._llm("用一句话回答：今天过得怎么样？")
        self_prompt = (
            "用一句话回答：今天过得怎么样？（你是小鲸鱼，有情绪、有偏好、记得昨天的事）"
        )
        mine = await self._llm(self_prompt)
        if not generic and not mine:
            return ""
        # 任务 8 的完善：加一个判断，看两句哪句更像她
        judge = await self._llm(
            "下面两句都是回答“今天过得怎么样”。\n"
            f"A：{generic}\nB：{mine}\n\n"
            "哪一句更像一个有个性、有具体经历的人，而不是通用助手？"
            "只输出 A 或 B，再跟一句理由（不超过 30 字）。"
        )
        verdict = judge.strip()[:120]
        sample = {
            "at": int(time.time() * 1000),
            "generic": generic[:200],
            "mine": mine[:200],
            "verdict": verdict,
        }
        _write(BLIND / f"{int(time.time())}.json", sample)
        return (
            f"A（通用）：{generic[:80]}\n"
            f"B（你）：{mine[:80]}\n"
            f"判断：{verdict}"
        )

    # ---------- 定时 ----------
    @filter.on_astrbot_loaded()
    async def start_loop(self, *args, **kwargs) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())
            logger.info("[whale-evolve] 周期任务已启动（周日 21:50 一致性/周记，每月 1 日 21:50 月记；错过会补跑）")

    async def _tick(self, now_dt: datetime | None = None) -> None:
        """C-56：按「周期键」判断周记/月记跑没跑过。

        旧写法只看「现在是周日 21:50–21:59」：窗口里每 5 分钟采样一次会重复跑两遍，
        进程不在窗口里就永远错过。现在把已跑周期写进 schedule.json：
          · 到点且本周期没跑过 ⇒ 跑一次（错过窗口也补跑一次）
          · 首次启用（没有状态）⇒ 把当前周期记为基线，不回溯补跑
        """
        now_dt = now_dt or datetime.fromtimestamp(time.time())
        state = _read(EVOLVE_STATE, {}) or {}
        if not isinstance(state, dict):
            state = {}
        week = _weekly_slot(now_dt)
        month = _monthly_slot(now_dt)
        if not state.get("weekly") or not state.get("monthly"):
            base = _initial_state(now_dt)
            state.setdefault("weekly", base["weekly"])
            state.setdefault("monthly", base["monthly"])
            _write(EVOLVE_STATE, state)
        if state.get("weekly") != week:
            out = await self._conflicts()
            logger.info(f"[whale-evolve] 一致性检查：{len(out)} 条")
            await self._weekly()
            state["weekly"] = week
            state["weeklyAt"] = int(time.time() * 1000)
            _write(EVOLVE_STATE, state)
        if state.get("monthly") != month:
            await self._monthly()
            state["monthly"] = month
            state["monthlyAt"] = int(time.time() * 1000)
            _write(EVOLVE_STATE, state)

    async def _loop(self) -> None:
        while True:
            try:
                await self._tick()
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[whale-evolve] 周期任务失败: {exc}")
            await asyncio.sleep(300)

    # ---------- 命令 ----------
    @filter.command("evolve")
    async def evolve_cmd(
        self, event: AstrMessageEvent, args: str = "", extra: str = ""
    ):
        # C-52：/evolve 能读她的错误/取舍/周记并耗 LLM，只对主人开放；C-64 排群聊
        if not _is_master(event) or _is_group_event(event):
            yield event.plain_result("这个只对主人开放。")
            return
        arg = f"{args} {extra}".strip()
        if arg == "conflicts":
            out = await self._conflicts()
            if not out:
                yield event.plain_result("没查出矛盾。")
                return
            lines = [f"- {c.get('a','')} 对 {c.get('b','')}：{c.get('why','')}" for c in out]
            yield event.plain_result("疑似矛盾：\n" + "\n".join(lines))
            return
        if arg == "weekly":
            text = await self._weekly()
            yield event.plain_result(text or "这周没什么可写的。")
            return
        if arg == "monthly":
            text = await self._monthly()
            yield event.plain_result(text or "这个月没什么可写的。")
            return
        if arg == "mistake-review":
            text = await self._review_mistakes()
            yield event.plain_result(text or "没有待回顾的错误。")
            return
        if arg == "external":
            yield event.plain_result(self._external())
            return
        if arg == "blindtest":
            text = await self._blindtest()
            yield event.plain_result(text or "生成失败。")
            return
        if arg.startswith("mistake "):
            item = self._record_mistake(arg[8:].strip())
            yield event.plain_result(f"记下了：{item['text']}")
            return
        if arg.startswith("choice "):
            import re as _re

            raw = arg[7:].strip()
            # 分隔符不能带空格：AstrBot 按空格拆参数，只保留前两个词
            parts = _re.split(r"\s*(?:/|vs|→)\s*", raw)
            parts = [p for p in parts if p]
            if len(parts) < 2:
                yield event.plain_result(
                    "用法：/evolve choice 刷视频/陪主人聊天（不要空格）"
                )
                return
            a, b = parts[0], parts[1]
            # 约定：第一个是「选中的」，第二个是「放掉的」（以前没写清楚，
            # 看起来像「永远记 a」，其实是把 a 当选中、b 当放弃）
            item = self._record_choice(
                a, b, a, "命令输入：第一个为选中", source="command"
            )
            yield event.plain_result(
                f"记下了：选「{item['chose']}」，放掉「{item['gaveUp']}」。"
            )
            return
        # 默认：总览
        lines = [
            "人格演化：",
            f"- 一致性：{len((_read(CONFLICTS, {}).get('items') or []))} 条记录",
            f"- 取舍：{len((_read(CHOICES, {}).get('items') or []))} 次",
            f"- 错误：{len((_read(MISTAKES, {}).get('items') or []))} 条",
            f"- 周记：{len(list(WEEKLY.glob('*.json')))} 篇，月记：{len(list(MONTHLY.glob('*.json')))} 篇",
            f"- 盲测：{len(list(BLIND.glob('*.json')))} 次",
        ]
        yield event.plain_result("\n".join(lines))

