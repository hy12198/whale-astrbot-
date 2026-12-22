"""星汐长期档案插件（Phase 1）。

读 D:\\DeepSeekHarness\\memory（只读），每轮按当前问题注入：
  1. 记忆卡.md（全文，短）
  2. 14 天内关键词命中的旧事（2-gram 打分）
  3. 当天的 B站日报（只取标题行；不是当天就不注）

2026-12-16（X-2）：不再注入「自写日记」和「最近 N 天微信日记原文」。
  - 自写日记归 whale_diary 一个入口（它的【你昨天的日记】/【你今天写的日记】）；
  - 微信日记原文不再当 system 记忆，避免和对话上下文/当前问句重复；
  - 检索旧事仍然用 微信日记，但排除今天。

预算 1600 字，超了按优先级截断。
"""

from __future__ import annotations

import math
import re
import sqlite3
import time
from pathlib import Path

from astrbot.api import logger, star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest

ARCHIVE = Path(r"D:\DeepSeekHarness\memory")
BUDGET = 1600
MASTER_WXID = "wxid_c5jpthmgpy6222"


def _is_master(event) -> bool:
    try:
        return str(event.get_sender_id() or "") == MASTER_WXID
    except Exception:  # noqa: BLE001
        return False


def _is_group_event(event) -> bool:
    """C-63：群聊里不注主人档案、不执行主人档案命令。"""
    try:
        return "GroupMessage" in str(event.unified_msg_origin or "")
    except Exception:  # noqa: BLE001
        return False
# 分段预算（任务书 C2）：以前固定段先把预算吃满，检索段只剩几十字被整块丢弃，
# 于是「我一周喝几次咖啡」和「测试」注入的内容一模一样。现在检索命中优先。
SEARCH_BUDGET = 600  # 检索命中保底
CARD_BUDGET = 300  # 记忆卡
BILI_BUDGET = 200  # B站日报（只注当天的）
SEARCH_DAYS = 60
BILI_DAYS = 1

INTRO = (
    "下面是你自己经历过的事，不是别人给的资料，是你在微信里真实说过、听过、记下的。"
    "回答主人时直接用这些经历，语气自然；只有真的没有记录时才说不记得，别编。"
)

# P4-2 实体表（scripts/build_entities.py 建在 memory.db 里）
ENTITY_DB = Path(
    r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_whale_diary\data\memory.db"
)

# 记忆重排方式：
#   "rule" = 纯规则（0 额外 AI 请求，快、确定）
#   "llm"  = 让 AI 挑（质量可能更好，但每次都要多问一次）
# 改一行就能回滚，不用动别的代码。
RERANK_MODE = "rule"

# 三要素里的 importance：先用规则打分（不每条调 LLM，成本可控）
EMO_WORDS = (
    "开心", "难过", "烦", "气", "委屈", "慌", "怕", "累", "喜欢", "讨厌",
    "破防", "无语", "笑死", "哭", "心动", "炸毛", "心疼", "感动", "失落",
    "焦虑", "压力", "舒服", "安心",
)
EVENT_WORDS = (
    "答应", "承诺", "决定", "吵架", "误会", "道歉", "生气", "夸", "骂",
    "离开", "回来", "搬家", "换", "第一次", "最后", "记得", "忘了",
)
REL_WORDS = ("主人", "你", "我们", "一起", "陪", "想你", "在意")


def importance(text: str) -> float:
    """1–10，写时冻结。规则版：情绪词/事件词/关系词/长度。"""
    s = 3.0
    s += 1.0 * sum(1 for w in EMO_WORDS if w in text)
    s += 1.0 * sum(1 for w in EVENT_WORDS if w in text)
    s += 0.5 * sum(1 for w in REL_WORDS if w in text)
    if len(text) > 80:
        s += 1.0
    return min(10.0, s)


def recency(days_ago: float, imp: float) -> float:
    """遗忘曲线：半衰期按重要性伸缩（9–28 天）。"""
    half_life = 7.0 * (1.0 + (imp / 10.0) * 3.0)
    return math.exp(-days_ago / half_life)


_PUNCT = re.compile(r"[\s\W_]+", re.UNICODE)


def grams(text: str) -> set[str]:
    clean = _PUNCT.sub("", text or "")
    if len(clean) < 2:
        return set()
    return {clean[i : i + 2] for i in range(len(clean) - 1)}


def score_text(text: str, query_grams: set[str]) -> float:
    if not query_grams:
        return 0.0
    tg = grams(text)
    if not tg:
        return 0.0
    return len(query_grams & tg) / len(query_grams)


def _entity_block(query: str, limit: int = 3) -> str:
    """P4-2：query 点到已知实体时，把它的别名和关系带出来。

    「大肥鱼是谁」这类题，检索命中往往不如实体表直接。
    表由 `scripts/build_entities.py` 建（幂等，可重跑）；表不在就安静跳过。
    """
    if not query or not ENTITY_DB.exists():
        return ""
    try:
        con = sqlite3.connect(f"file:{ENTITY_DB}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        rows = con.execute("SELECT * FROM entities").fetchall()
        hits = [
            r for r in rows
            if query in str(r["name"]) or any(
                alias and alias in query for alias in str(r["aliases"] or "").split(",")
            )
        ][:limit]
        if not hits:
            con.close()
            return ""
        out = ["【你认识的（实体）】"]
        for h in hits:
            rels = con.execute(
                "SELECT dst, kind FROM relations WHERE src=? LIMIT 5", (h["name"],)
            ).fetchall()
            rel_txt = "、".join(f"{r['dst']}" for r in rels)
            out.append(
                f"- {h['name']}（又叫 {h['aliases']}）：提过 {h['mentions']} 次，"
                f"最后一次 {h['last_seen']}"
                + (f"；和 {rel_txt} 一起出现" if rel_txt else "")
            )
        con.close()
        return "\n".join(out)
    except Exception:  # noqa: BLE001
        return ""


class Main(star.Star):
    def __init__(self, context: star.Context) -> None:
        self.context = context
        self._cache: dict[str, tuple[float, str]] = {}
        self._last_hit = 0.0
        self._task = None
        logger.info(f"[xingxi] 档案目录 {ARCHIVE}，存在={ARCHIVE.exists()}")

    # ---------- P4：LLM 重排 ----------
    def _rank_rule(
        self, query: str, hits: list[tuple[float, str]], top_n: int = 5
    ) -> list[tuple[float, str]]:
        """规则重排：三要素分 + 关键词命中数 + 长度惩罚，不问 AI。

        为什么不用 AI：_rerank 每次对话要多发一个请求，实测能把一条回复
        从 2 秒拖到 50 秒。规则重排是确定性的，最差只是选得略糙，不会挂。

        去重：同一天（同 source）最多取 1 条——不然她一口气提 3 件同一天的事，
        读起来像在复读（167 条回复里「尸体」「烤串」各出现 20+ 次就是这个原因）。
        """
        qgrams = grams(query)
        scored: list[tuple[float, str]] = []
        for score, text in hits:
            tgrams = grams(text)
            overlap = len(qgrams & tgrams) if qgrams else 0
            # 命中越多越相关，5 个封顶
            hit_bonus = min(overlap / 5.0, 1.0)
            # 太长的记忆可能把重点截掉
            length_penalty = 1.0 if len(text) <= 100 else 0.95
            # 2026-12-13：关键词语权重从 0.3 提到 0.45。三要素分（情绪/重要性）
            # 会把「下星期要转夜班」这种平淡但关键的句子压下去，导致答不出排班。
            final = (score * 0.55 + hit_bonus * 0.45) * length_penalty
            scored.append((final, text))
        scored.sort(key=lambda x: x[0], reverse=True)

        picked: list[tuple[float, str]] = []
        seen_days: set[str] = set()
        for item in scored:
            day = item[1].split(" ", 1)[0]  # 文本以「YYYY-MM-DD」开头
            if day in seen_days:
                continue
            seen_days.add(day)
            picked.append(item)
            if len(picked) >= top_n:
                break
        # 同一天只有一条时，候选不够 top_n：优先补不同天，实在不够才重复
        if len(picked) < top_n:
            rest = [x for x in scored if x not in picked]
            for item in rest:
                day = item[1].split(" ", 1)[0]
                if day in seen_days:
                    continue
                seen_days.add(day)
                picked.append(item)
                if len(picked) >= top_n:
                    break
            if len(picked) < top_n:
                for item in rest:
                    if item not in picked:
                        picked.append(item)
                    if len(picked) >= top_n:
                        break
        return picked[:top_n]

    async def _rerank(self, query: str, hits: list[tuple[float, str]], top_n: int = 5) -> list[tuple[float, str]]:
        """对候选用 LLM 挑最相关的几条；失败就退回原顺序。"""
        if len(hits) <= top_n:
            return hits
        cand = "\n".join(f"{i}. {h[1][:90]}" for i, h in enumerate(hits[:20]))
        prompt = (
            f"问题：{query}\n候选记忆：\n{cand}\n\n"
            f"挑出最相关的 {top_n} 条，只输出编号，用逗号分隔，不要解释。"
        )
        try:
            prov_id = await self.context.get_current_chat_provider_id("")
            resp = await self.context.llm_generate(
                chat_provider_id=prov_id, prompt=prompt
            )
            text = (getattr(resp, "completion_text", "") or "").strip()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[xingxi] 重排失败: {exc}")
            return hits[:top_n]
        import re as _re

        nums = [int(x) for x in _re.findall(r"\d+", text)]
        picked = [hits[i] for i in nums if 0 <= i < len(hits)]
        return picked[:top_n] if picked else hits[:top_n]

    # ---------- P3：遗忘归档（每月 1 日，只归档不删除） ----------
    async def _archive_loop(self) -> None:
        import asyncio

        while True:
            try:
                now = time.localtime()
                # 每月 1 日 03:00：90 天前的日记进温层
                if now.tm_mday == 1 and now.tm_hour == 21 and 30 <= now.tm_min < 40:
                    self._do_archive()
                # 每月 1 日 04:00：2 年以上的归档压年度摘要
                if now.tm_mday == 1 and now.tm_hour == 21 and 40 <= now.tm_min < 50:
                    await self._do_cold()
                # 每年 1 月 1 日 21:50：记忆卡重写
                if now.tm_mon == 1 and now.tm_mday == 1 and now.tm_hour == 21 and 50 <= now.tm_min < 60:
                    await self._rewrite_card()
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[xingxi] 归档失败: {exc}")
            await asyncio.sleep(300)

    def _do_archive(self) -> int:
        """90 天前的日记全部移到 归档/（不进默认检索，但不删除）。"""
        src = ARCHIVE / "微信日记"
        dst = ARCHIVE / "归档" / "微信日记"
        if not src.exists():
            return 0
        dst.mkdir(parents=True, exist_ok=True)
        cutoff = time.time() - 90 * 86400
        moved = 0
        for path in src.glob("*.md"):
            try:
                if path.stat().st_mtime > cutoff:
                    continue
            except OSError:
                continue
            try:
                path.replace(dst / path.name)
                moved += 1
            except OSError:
                continue
        if moved:
            logger.info(f"[xingxi] 归档 {moved} 天旧日记（90 天前的进温层，不再默认检索）")
        return moved

    # ---------- 冷层：2 年以上的归档压成年度摘要 ----------
    async def _do_cold(self) -> int:
        """归档里按年份压成年度摘要（原文保留，只是不再进检索路径）。"""
        src = ARCHIVE / "归档" / "微信日记"
        out = ARCHIVE / "年度摘要"
        if not src.exists():
            return 0
        out.mkdir(parents=True, exist_ok=True)
        cutoff = time.time() - 2 * 365 * 86400
        by_year: dict[str, list[Path]] = {}
        for path in src.glob("*.md"):
            try:
                if path.stat().st_mtime > cutoff:
                    continue
            except OSError:
                continue
            year = path.stem[:4]
            by_year.setdefault(year, []).append(path)
        made = 0
        for year, files in by_year.items():
            target = out / f"{year}.md"
            if target.exists():
                continue
            sample = []
            for f in sorted(files)[:30]:
                sample.append(self._read(f)[:400])
            material = "\n\n".join(sample)[:6000]
            prompt = (
                f"把 {year} 年这些天的聊天记录压成一段年度记忆。\n"
                "第一人称，只留真正重要的：谁、发生了什么、我变成了什么样。\n"
                f"{material}\n\n直接写，不要标题。"
            )
            try:
                prov_id = await self.context.get_current_chat_provider_id("")
                resp = await self.context.llm_generate(
                    chat_provider_id=prov_id, prompt=prompt
                )
                text = (getattr(resp, "completion_text", "") or "").strip()
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[xingxi] 年度摘要失败 {year}: {exc}")
                continue
            if text:
                target.write_text(f"# {year} 年度记忆\n\n{text}\n", encoding="utf-8")
                made += 1
                logger.info(f"[xingxi] 已生成 {year} 年度摘要")
        return made

    # ---------- 记忆卡每年重写（防流水账） ----------
    async def _rewrite_card(self) -> bool:
        card_path = ARCHIVE / "记忆卡.md"
        card = self._read(card_path)
        # C-52：只认本年的重写标记。旧写法只要见到任何 `[重写 ` 就永久跳过，
        # 2027 年重写一次后 2028 年起再也不重写。
        if f"[重写 {time.strftime('%Y')}" in card:
            return False
        prompt = (
            "把下面这张记忆卡重写一遍：保留身份、主人、长期结论，"
            "把重复的周记录压缩成『这一年我明白了什么』（3–5 条）。"
            "不要丢名字/主人/核心事实。"
            "生日/班表/咖啡/外号/自改人设权限这些精确事实由稳定事实卡维护，"
            "不要在记忆卡里重复写。\n\n"
            f"{card[:8000]}\n\n直接输出新的记忆卡全文。"
        )
        try:
            prov_id = await self.context.get_current_chat_provider_id("")
            resp = await self.context.llm_generate(
                chat_provider_id=prov_id, prompt=prompt
            )
            new_card = (getattr(resp, "completion_text", "") or "").strip()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[xingxi] 记忆卡重写失败: {exc}")
            return False
        if not new_card:
            return False
        backup = ARCHIVE / f"记忆卡.{(time.strftime('%Y'))}.bak.md"
        try:
            backup.write_text(card, encoding="utf-8")
            card_path.write_text(
                f"{new_card}\n\n[重写 {time.strftime('%Y-%m-%d')}]\n", encoding="utf-8"
            )
            logger.info(f"[xingxi] 记忆卡已重写，旧版备份到 {backup.name}")
            return True
        except OSError as exc:
            logger.warning(f"[xingxi] 写记忆卡失败: {exc}")
            return False
    @filter.on_astrbot_loaded()
    async def start_consolidate(self, *args, **kwargs) -> None:
        import asyncio

        if self._task is None:
            import asyncio

            self._task = asyncio.create_task(self._consolidate_loop())
            asyncio.create_task(self._archive_loop())
            logger.info("[xingxi] 记忆卡巩固任务已启动（周日 22:20），归档任务已启动（每月 1 日 21:30）")

    async def _consolidate_loop(self) -> None:
        import asyncio

        while True:
            try:
                now = time.localtime()
                if now.tm_wday == 6 and now.tm_hour == 21 and now.tm_min >= 45:
                    if not self._consolidated_this_week():
                        await self._consolidate()
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[xingxi] 巩固失败: {exc}")
            await asyncio.sleep(300)

    def _consolidated_this_week(self) -> bool:
        """本周是否已经巩固过（记忆卡里找本周日期标记）。"""
        card = self._read(ARCHIVE / "记忆卡.md")
        week = time.strftime("%Y-W%W")
        return f"[巩固 {week}]" in card

    async def _consolidate(self) -> None:
        """把本周高 importance 的经历提炼进记忆卡（追加，不覆盖）。"""
        # 收集本周素材
        rows: list[str] = []
        for path in self._days("微信日记", ".md")[:7]:
            for line in self._read(path).splitlines():
                line = line.strip()
                if line.startswith("- ") and importance(line) >= 6:
                    rows.append(f"- {path.stem} {line[2:100]}")
        for path in self._days("日记", ".md")[:3]:
            text = self._read(path).strip()
            if text:
                rows.append(f"- 你自己的日记（{path.stem}）：{text[:200]}")
        if not rows:
            return
        material = "\n".join(rows[:20])
        card = self._read(ARCHIVE / "记忆卡.md")
        # 取出已有的「我对你的看法」段落，让她可以改而不是每次重写
        existing_views = ""
        if "## 我对你的看法" in card:
            after = card.split("## 我对你的看法", 1)[1]
            existing_views = after.split("\n##", 1)[0].strip()[:600]
        prompt = (
            "你在做每周记忆巩固。下面是这一周比较重要的经历。\n\n"
            "输出两段，严格用这个格式：\n"
            "【我这周的明白】\n"
            "1–3 条「这一周我明白了什么 / 我变成了什么样」，第一人称，短句。\n\n"
            "【我对你的看法】\n"
            "最多 5 条，每条 30 字内，写「我现在怎么看他」——可以是变化，也可以是确认。\n"
            "这是会变的看法，不是标签；必须有这周的经历作依据，不许凭空夸或贬。\n"
            f"已有的看法（可以改其中一条，也可以加，不要全删）：\n{existing_views or '（还没有）'}\n\n"
            f"这一周的经历：\n{material}\n\n"
            "直接输出上面两段，不要别的解释。"
        )
        try:
            prov_id = await self.context.get_current_chat_provider_id("")
            resp = await self.context.llm_generate(
                chat_provider_id=prov_id, prompt=prompt
            )
            distilled = (getattr(resp, "completion_text", "") or "").strip()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[xingxi] 提炼失败: {exc}")
            return
        if not distilled:
            return
        card_path = ARCHIVE / "记忆卡.md"
        card = self._read(card_path)
        week = time.strftime("%Y-W%W")
        # 拆成两段：本周的明白 / 我对你的看法
        views = ""
        insights = distilled
        if "【我对你的看法】" in distilled:
            insights, views = distilled.split("【我对你的看法】", 1)
            insights = insights.replace("【我这周的明白】", "").strip()
            views = views.strip()
        entry = f"\n\n### [巩固 {week}] {time.strftime('%Y-%m-%d')}\n{insights}\n"
        new_card = card.rstrip() + entry
        # 「我对你的看法」整段替换（允许她改，不是无限追加）
        if views:
            block = "## 我对你的看法\n" + views + "\n"
            if "## 我对你的看法" in new_card:
                head, _ = new_card.split("## 我对你的看法", 1)
                new_card = head.rstrip() + "\n\n" + block
            else:
                new_card = new_card.rstrip() + "\n\n" + block
        try:
            card_path.write_text(new_card, encoding="utf-8")
            logger.info(
                f"[xingxi] 记忆卡已巩固：{week}（明白 {len(insights)} 字，看法 {len(views)} 字）"
            )
        except OSError as exc:
            logger.warning(f"[xingxi] 写记忆卡失败: {exc}")

    # ---------- 读文件（带 mtime 缓存） ----------
    def _read(self, path: Path) -> str:
        try:
            mt = path.stat().st_mtime
        except OSError:
            return ""
        key = str(path)
        cached = self._cache.get(key)
        if cached and cached[0] == mt:
            return cached[1]
        try:
            text = path.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            return ""
        self._cache[key] = (mt, text)
        return text

    def _days(self, sub: str, suffix: str) -> list[Path]:
        d = ARCHIVE / sub
        if not d.exists():
            return []
        return sorted(
            (p for p in d.iterdir() if p.suffix == suffix),
            key=lambda p: p.name,
            reverse=True,
        )

    # ---------- 组装 ----------
    async def build(self, query: str) -> str:
        if not ARCHIVE.exists():
            return ""
        # 各段文本先各自算好，最后按分段预算分配（任务书 C2）
        # 优先级：检索命中 → 记忆卡 → B站日报（只认当天）
        card_text = ""
        search_text = ""
        bili_text = ""

        card = self._read(ARCHIVE / "记忆卡.md")
        if card:
            card_text = "【长期档案·记忆卡】\n" + card.strip()

        # 三要素检索：relevance（2-gram）+ importance（规则打分）+ recency（遗忘曲线）
        # X-2：排除今天的 微信日记，当前对话由对话上下文负责，不能在 system 里再注一遍。
        today_ymd = time.strftime("%Y-%m-%d")
        qgrams = grams(query)
        if qgrams:
            hits: list[tuple[float, str]] = []
            today = time.time()
            for path in self._days("微信日记", ".md")[:SEARCH_DAYS]:
                if path.stem == today_ymd:
                    continue
                try:
                    days_ago = max(
                        0.0,
                        (today - path.stat().st_mtime) / 86400.0,
                    )
                except OSError:
                    continue
                for line in self._read(path).splitlines():
                    line = line.strip()
                    if not line.startswith("- ") or len(line) < 12:
                        continue
                    rel = score_text(line, qgrams)
                    if rel <= 0.05:
                        continue
                    imp = importance(line)
                    rec = recency(days_ago, imp)
                    # 三要素加权：重重要性 > 新鲜度 = 相关度
                    score = 0.4 * (imp / 10.0) + 0.3 * rec + 0.3 * rel
                    hits.append((score, f"{path.stem} {line[2:]}"))
            hits.sort(key=lambda x: x[0], reverse=True)
            if hits:
                _t0 = time.time()
                if RERANK_MODE == "llm":
                    picked = await self._rerank(query, hits, 5)
                else:
                    picked = self._rank_rule(query, hits, 5)
                logger.info(
                    f"[xingxi] 重排 mode={RERANK_MODE} 候选={len(hits)} "
                    f"用时={time.time() - _t0:.3f}s"
                )
                lines = [f"- {h[1][:140]}" for h in picked]
                search_text = "【相关旧事（三要素+重排）】\n" + "\n".join(lines)

        # P4-2：query 点到已知实体时，把它的关系一并带出来（「大肥鱼是谁」这种题）
        ent_text = _entity_block(query)
        if ent_text:
            search_text = (search_text + "\n\n" + ent_text) if search_text else ent_text

        # B站日报：只取标题；不是当天的不注（最新文件停在 12-07 时不能冒充今天）。
        for path in self._days("B站日报", ".md")[:BILI_DAYS]:
            if path.stem != today_ymd:
                continue
            text = self._read(path)
            titles = re.findall(r"\*\*标题\*\*：(.*)", text)
            if titles:
                picked = [t.strip()[:50] for t in titles[:5]]
                bili_text = f"【{path.stem} 刷到的】\n" + "；".join(picked)

        # ---------- 拼装：分段预算，检索命中优先 ----------
        out: list[str] = [INTRO]
        used = len(INTRO) + 2  # 预留第一个 "\n\n"
        for name, text, cap in (
            ("检索命中", search_text, SEARCH_BUDGET),
            ("记忆卡", card_text, CARD_BUDGET),
            ("B站日报", bili_text, BILI_BUDGET),
        ):
            if not text:
                continue
            room = BUDGET - used - 2  # 扣掉 "\n\n" 分隔符
            if room <= 0:
                logger.info(f"[xingxi] 丢弃 {name}：预算已满 {used}/{BUDGET}")
                continue
            piece = text[: min(cap, room)]
            if len(piece) < 80:
                logger.info(f"[xingxi] 丢弃 {name}：只剩 {room} 字 < 80 阈值")
                continue
            if len(piece) < len(text):
                piece = piece.rstrip() + "…"
            out.append(piece)
            used += len(piece) + 2
        logger.info(f"[xingxi] 分段预算 {used}/{BUDGET}，检索段 {len(search_text)} 字")
        return "\n\n".join(out)

    @filter.command("xingxi")
    async def xingxi_cmd(
        self, event: AstrMessageEvent, args: str = "", extra: str = ""
    ):
        # C-52：档案维护命令（归档/冷层/重写记忆卡）只对主人开放；C-63 排除群聊
        if not _is_master(event) or _is_group_event(event):
            yield event.plain_result("这个只对主人开放。")
            return
        arg = f"{args} {extra}".strip()
        if arg == "archive":
            moved = self._do_archive()
            yield event.plain_result(f"归档了 {moved} 天旧日记。")
            return
        if arg == "cold":
            made = await self._do_cold()
            yield event.plain_result(f"生成了 {made} 个年度摘要。")
            return
        if arg == "rewrite":
            ok = await self._rewrite_card()
            yield event.plain_result("记忆卡已重写。" if ok else "重写失败或已重写过。")
            return
        if arg == "consolidate":
            yield event.plain_result("开始巩固记忆卡，等一下…")
            await self._consolidate()
            yield event.plain_result("巩固完成，记忆卡已更新。")
            return
        if arg == "card":
            card = self._read(ARCHIVE / "记忆卡.md")
            yield event.plain_result(card[:1200] or "记忆卡是空的。")
            return
        yield event.plain_result("用法：/xingxi consolidate | card")

    @filter.on_llm_request()
    async def inject_archive(
        self, event: AstrMessageEvent, req: ProviderRequest
    ) -> None:
        # C-63：记忆卡/微信日记/实体关系是主人私密内容，只给主人私聊。
        if not _is_master(event) or _is_group_event(event):
            return
        query = (req.prompt or "")[:200]
        block = await self.build(query)
        if not block:
            return
        req.system_prompt += f"\n\n{block}\n"
        now = time.time()
        if now - self._last_hit > 60:
            self._last_hit = now
            logger.info(f"[xingxi] 注入 {len(block)} 字，query={query[:30]!r}")


