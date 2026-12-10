"""鲸鲸的自我模型（方案 v3）。

她能自己改“长出来的部分”：
  - items：偏好/观点/说话习惯/未解问题，自由增减
  - traits：核心性格的强度，每次最多 ±0.1，同词 48 小时一次

红线（不改）：名字、身份、主人关系、安全边界、customPrompt、系统规则。

自省：每天 22:00，或情绪 intensity>=0.7 且距上次>=12h。
审核：改完通知一句，主人可 /self rollback N 回滚。
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path

from astrbot.api import logger, star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest
from astrbot.core.star.filter.command import GreedyStr

DATA_DIR = Path(__file__).parent / "data" / "persona-self"
SELF_FILE = DATA_DIR / "self.json"
VERSIONS_DIR = DATA_DIR / "versions"
CHANGES_LOG = DATA_DIR / "changes.log"

DIARY_DB = Path(
    r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_whale_diary\data\memory.db"
)
EMOTION_STATE = Path(
    r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_whale_emotion\data\emotion-state.json"
)
OLD_SELF = Path(r"D:\whale-girl\data\persona-self\self.json")
CARE_POLICY_FILE = Path(r"D:\whale-astrbot\care_policy.json")


def _parse_window(raw: str):
    """把 "09:00-12:00" 解析成分钟元组；非法返回 None。"""
    m = re.match(
        r"^\s*(\d{1,2}):(\d{2})\s*[-~到]\s*(\d{1,2}):(\d{2})\s*$", str(raw or "")
    )
    if not m:
        return None
    sh, sm, eh, em = (int(x) for x in m.groups())
    if sh > 23 or eh > 23 or sm > 59 or em > 59:
        return None
    return sh * 60 + sm, eh * 60 + em

REFLECT_HOUR = 21
REFLECT_MIN = 0
# 20 小时：保证每晚 22 点都能自省（隔天跑一次），但同一天不会重复。
# 原来是 48，导致「前天 22 点跑过 → 昨晚 22 点才 28 小时 → 跳过 → 隔天才反省」。
MIN_INTERVAL_HOURS = 20
TRAIT_STEP = 0.10
TRAIT_MIN = 0.10
TRAIT_MAX = 1.00
TRAIT_COOLDOWN_HOURS = 48
MAX_ITEMS = 40
MAX_TEXT = 80

REDLINE = ("名字", "别名", "你是小鲸鱼", "身份", "主人", "安全", "边界", "系统")

# 主人反馈检测（任务 1：反馈闭环）
FEEDBACK_NEG = (
    "你最近怎么", "你变了", "你不对劲", "不像你", "太凶了", "太冷了",
    "你怎么这么", "你以前不", "你越来越", "你太", "你有点怪",
)
FEEDBACK_POS = (
    "你最近很好", "这样挺好", "你没变", "还是你", "你好像", "挺好的",
)

INITIAL_TRAITS = {"可爱": 0.80, "懒散": 0.70, "聪明": 0.80, "嘴毒": 0.70, "腹黑": 0.50}


def _read(path: Path, fallback):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:  # noqa: BLE001
        return fallback


def _write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _default_self() -> dict:
    now = int(time.time() * 1000)
    items: list[dict] = []
    # 首次运行：从旧家 self.json 迁 items
    old = _read(OLD_SELF, {})
    if isinstance(old, dict):
        for key in ("style", "preferences", "opinions", "openQuestions"):
            raw = old.get(key)
            texts: list[str] = []
            if isinstance(raw, dict):
                # 旧家 style 是 {tone, habits:[...]}
                if key == "style":
                    texts += [str(x) for x in (raw.get("habits") or [])]
                else:
                    texts += [str(v) for v in raw.values() if isinstance(v, str)]
            elif isinstance(raw, list):
                for item in raw:
                    if isinstance(item, str):
                        texts.append(item)
                    elif isinstance(item, dict):
                        texts.append(
                            str(item.get("text") or item.get("value") or "")
                        )
            for text in texts:
                text = text.strip()
                if text:
                    items.append(
                        {
                            "id": f"mig_{len(items):02d}",
                            "key": key,
                            "text": text[:MAX_TEXT],
                            "since": now,
                        }
                    )
    return {
        "version": 1,
        "updatedAt": now,
        "lastReflectAt": 0,
        "traits": dict(INITIAL_TRAITS),
        "traitChangedAt": {},
        "items": items[:MAX_ITEMS],
        "goals": [],
        "changes": [],
    }


def _check_redline(text: str) -> bool:
    """True = 触碰红线。"""
    return any(w in text for w in REDLINE)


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
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        VERSIONS_DIR.mkdir(parents=True, exist_ok=True)
        if SELF_FILE.exists():
            self.self_data = _read(SELF_FILE, None) or _default_self()
        else:
            self.self_data = _default_self()
            self._save(bump=True)  # 写 0001.json，保证“第 1 版”可回滚
        _write(SELF_FILE, self.self_data)
        self._task = None
        logger.info(
            f"[whale-self] version={self.self_data.get('version')} "
            f"items={len(self.self_data.get('items') or [])} traits={self.self_data.get('traits')}"
        )

    # ---------- 版本 ----------
    def _save(self, bump: bool = True) -> None:
        if bump:
            self.self_data["version"] = int(self.self_data.get("version") or 0) + 1
        self.self_data["updatedAt"] = int(time.time() * 1000)
        _write(SELF_FILE, self.self_data)
        if bump:
            _write(
                VERSIONS_DIR / f"{self.self_data['version']:04d}.json",
                self.self_data,
            )

    def _log(self, line: str) -> None:
        with CHANGES_LOG.open("a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {line}\n")

    # ---------- 注入 ----------
    @filter.on_llm_request()
    async def inject_self(
        self, event: AstrMessageEvent, req: ProviderRequest
    ) -> None:
        # 任务 1：先记主人的反馈（他说的“你最近怎么……”要能进自省）
        try:
            prompt_text = (req.prompt or "")[:300]
            if prompt_text:
                neg = [w for w in FEEDBACK_NEG if w in prompt_text]
                pos = [w for w in FEEDBACK_POS if w in prompt_text]
                if neg or pos:
                    fb = self.self_data.setdefault("ownerFeedback", [])
                    fb.append(
                        {
                            "at": int(time.time() * 1000),
                            "text": prompt_text[:80],
                            "polarity": "neg" if neg else "pos",
                        }
                    )
                    self.self_data["ownerFeedback"] = fb[-10:]
                    _write(SELF_FILE, self.self_data)
                    logger.info(f"[whale-self] 记录主人反馈：{prompt_text[:40]}")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[whale-self] 反馈记录失败: {exc}")

        traits = self.self_data.get("traits") or {}
        items = self.self_data.get("items") or []
        lines: list[str] = ["【你自己长出来的部分】（不是人设卡，是你自己攒的）"]
        if traits:
            desc = "、".join(_trait_word(k, float(v)) for k, v in traits.items())
            lines.append(f"性格现在的样子：{desc}")
        if items:
            by_key: dict[str, list[str]] = {}
            for it in items:
                by_key.setdefault(str(it.get("key") or "其他"), []).append(
                    str(it.get("text") or "")
                )
            labels = {
                "style": "说话习惯",
                "preferences": "偏好",
                "opinions": "看法",
                "openQuestions": "还没想明白",
            }
            for key, texts in by_key.items():
                texts = [t for t in texts if t]
                if texts:
                    lines.append(f"{labels.get(key, key)}：" + "；".join(texts[:8]))
        # 上次自省改完，隔一轮告诉她（由她自己决定说不说）
        note = self.self_data.get("lastNote")
        if note:
            lines.append(f"【昨晚你自己记下的】{note}")
            self.self_data.pop("lastNote", None)
            _write(SELF_FILE, self.self_data)
        # 长期目标：她想成为什么样的人
        goals = self.self_data.get("goals") or []
        if goals:
            lines.append("【你想成为的样子】")
            lines += [f"- {g.get('text')}" for g in goals[:5]]
        else:
            lines.append(
                "【目标】你还没有给自己定过长期目标。\n"
                "注意：聊天记忆是自动记的，但「想成为什么样的人」这种长期目标不会自动记——"
                "只要你说出类似「我想成为…」「我想做那种…」，就必须调用 set_goal 记下来。"
                "不调的话，下一轮你就忘了自己说过要成为什么样的人。"
            )
        req.system_prompt += "\n\n" + "\n".join(lines) + "\n"

    # ---------- 自省 ----------
    @filter.on_astrbot_loaded()
    async def start_loop(self, *args, **kwargs) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())
            logger.info("[whale-self] 自省任务已启动（22:00 + 高情绪）")

    async def _loop(self) -> None:
        while True:
            try:
                now = time.localtime()
                # 22 点这整个小时都可以补：机器可能 22:11 才开机，
                # 只认 22:00-22:09 会直接错过（12-09 就因此漏了一次）。
                if now.tm_hour == REFLECT_HOUR and now.tm_min >= 35 and self._can_reflect():
                    await self._reflect("定时自省")
                elif self._emotion_intensity() >= 0.7 and self._can_reflect(12):
                    await self._reflect("高情绪")
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[whale-self] 自省失败: {exc}")
            await asyncio.sleep(300)

    def _emotion_intensity(self) -> float:
        try:
            st = _read(EMOTION_STATE, {})
            return float(st.get("intensity") or 0.3)
        except Exception:  # noqa: BLE001
            return 0.3

    def _can_reflect(self, min_hours: int = MIN_INTERVAL_HOURS) -> bool:
        last = int(self.self_data.get("lastReflectAt") or 0)
        return (time.time() * 1000 - last) >= min_hours * 3600 * 1000

    def _material(self) -> str:
        import sqlite3

        today = time.strftime("%Y-%m-%d")
        try:
            con = sqlite3.connect(DIARY_DB)
            rows = con.execute(
                "SELECT total, user_msg FROM memory_units WHERE day=? AND total>=6 ORDER BY total DESC LIMIT 8",
                (today,),
            ).fetchall()
            diary = con.execute(
                "SELECT text FROM diary_entries WHERE day=?", (today,)
            ).fetchone()
            con.close()
        except Exception:  # noqa: BLE001
            rows, diary = [], None
        parts = []
        # 任务 1：主人反馈是第一优先级素材
        fb = self.self_data.get("ownerFeedback") or []
        if fb:
            parts.append("主人最近对你的反馈：")
            parts += [
                f"- [{'负面' if f.get('polarity') == 'neg' else '正面'}] {f.get('text')}"
                for f in fb[-5:]
            ]
        if rows:
            parts.append("今天的高分记忆：")
            parts += [f"- [{t}] {m[:70]}" for t, m in rows]
        if diary and diary[0]:
            parts.append("今天你写的日记：\n" + diary[0][:500])
        return "\n".join(parts)

    async def _reflect(self, reason: str) -> None:
        material = self._material()
        if not material:
            return
        current = json.dumps(
            {
                "traits": self.self_data.get("traits"),
                "items": [i["text"] for i in (self.self_data.get("items") or [])][:15],
            },
            ensure_ascii=False,
        )
        prompt = (
            "你在做晚间自省。根据下面今天的经历，回答三个问题：\n"
            "1. 有没有什么让我对某件事的看法变了？\n"
            "2. 有没有什么让我发现自己说话方式在变？\n"
            "3. 有没有什么还没想明白、值得记下来？\n\n"
            f"你现在的样子：{current}\n\n{material}\n\n"
            "另外，如果你从今天的经历里发现「自己想成为什么样的人」，"
            "可以给自己定一个长期目标（key=goal，60 字以内，最多 5 个）。\n"
            "另外，如果你从今天的经历里发现「主人某个时段总不回 / 某个时段回得快」，"
            "可以调整找他说话的时段（care）。改的话用 key=care，"
            "text 里写 JSON：{\"windows\":[\"09:00-12:00\"],\"maxPerDay\":1,\"reason\":\"...\"}。"
            "maxPerDay 最多 3，时段不能覆盖 00:00-07:00。\n\n"
            "最多输出一条变化，严格 JSON：\n"
            '{"action":"add|update|remove","key":"preferences|opinions|style|openQuestions|traits|care|goal",'
            '"text":"不超过80字","traitName":"仅traits时填","traitDelta":0.1}\n'
            "没有值得改的就输出 {}。"
        )
        try:
            umo = ""
            prov_id = await self.context.get_current_chat_provider_id(umo)
            resp = await self.context.llm_generate(chat_provider_id=prov_id, prompt=prompt)
            raw = (getattr(resp, "completion_text", "") or "").strip()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[whale-self] 自省调用失败: {exc}")
            return
        if not raw or raw == "{}":
            return
        m = re.search(r"\{.*\}", raw, re.S)
        if not m:
            return
        try:
            change = json.loads(m.group(0))
        except json.JSONDecodeError:
            return
        ok, note = self._apply_change(change)
        if ok:
            # 只有定时/高情绪触发的自省才更新 lastReflectAt；
            # 手动 /self reflect 不该占掉 48 小时窗口，否则定时自省会被跳过。
            if reason != "手动触发":
                self.self_data["lastReflectAt"] = int(time.time() * 1000)
            self.self_data.setdefault("changes", []).append(
                {
                    "at": int(time.time() * 1000),
                    "version": self.self_data.get("version"),
                    "action": change.get("action"),
                    "key": change.get("key"),
                    "note": note,
                }
            )
            self.self_data["lastNote"] = f"我今天想明白一件事：{note}"
            _write(SELF_FILE, self.self_data)
            self._log(f"{reason}: {note}")
            logger.info(f"[whale-self] {reason} 改动：{note}")

    def _apply_change(self, change: dict) -> tuple[bool, str]:
        action = str(change.get("action") or "add")
        key = str(change.get("key") or "")
        text = str(change.get("text") or "").strip()

        if key == "goal":
            # 长期目标：她想成为什么样的人（不是具体的事，是方向）
            goals = self.self_data.setdefault("goals", [])
            if not text:
                return False, "目标不能为空"
            if len(text) > 60:
                return False, "目标太长（60 字以内）"
            if _check_redline(text):
                return False, "触碰红线"
            if action == "remove":
                before = len(goals)
                goals[:] = [g for g in goals if g.get("text") != text]
                if len(goals) == before:
                    return False, "没找到这个目标"
                self._save()
                return True, f"放掉了一个目标：{text}"
            if any(g.get("text") == text for g in goals):
                return False, "已经有这个目标了"
            if len(goals) >= 5:
                return False, "目标最多 5 个"
            goals.append({"text": text, "since": int(time.time() * 1000)})
            self._save()
            return True, f"给自己定了个目标：{text}"

        if key == "care":
            # 她自己调主动搭话策略：只允许动窗口和次数，且有上限保护
            try:
                policy = json.loads(text)
            except json.JSONDecodeError:
                return False, "care 策略不是合法 JSON"
            if not isinstance(policy, dict):
                return False, "care 策略格式不对"
            windows = policy.get("windows")
            if windows is not None:
                if not isinstance(windows, list) or not windows:
                    return False, "windows 必须是非空数组"
                parsed = []
                for w in windows:
                    pw = _parse_window(str(w))
                    if pw is None:
                        return False, f"时段格式不对：{w}"
                    if pw[0] < 7 * 60:  # 不能覆盖 00:00-07:00
                        return False, "时段不能早于 07:00"
                    parsed.append(str(w))
                policy["windows"] = parsed
            max_per_day = policy.get("maxPerDay")
            if max_per_day is not None:
                try:
                    val = int(max_per_day)
                except (TypeError, ValueError):
                    return False, "maxPerDay 必须是整数"
                if not 1 <= val <= 3:
                    return False, "maxPerDay 只能在 1–3 之间"
                policy["maxPerDay"] = val
            policy["updatedAt"] = int(time.time() * 1000)
            policy["lastAdjustAt"] = int(time.time() * 1000)
            try:
                CARE_POLICY_FILE.write_text(
                    json.dumps(policy, ensure_ascii=False, indent=2), encoding="utf-8"
                )
            except OSError as exc:
                return False, f"写 care 策略失败：{exc}"
            return True, f"主动搭话策略已调：{policy.get('reason') or '无理由'}"

        if key == "traits":
            name = str(change.get("traitName") or "").strip()
            traits = self.self_data.get("traits") or {}
            if name not in traits:
                return False, f"未知性格词 {name}"
            cooldown = self.self_data.setdefault("traitChangedAt", {})
            last = int(cooldown.get(name) or 0)
            if (time.time() * 1000 - last) < TRAIT_COOLDOWN_HOURS * 3600 * 1000:
                return False, f"{name} 48 小时内已调过"
            try:
                delta = float(change.get("traitDelta") or 0)
            except (TypeError, ValueError):
                return False, "traitDelta 非法"
            delta = max(-TRAIT_STEP, min(TRAIT_STEP, delta))
            old = float(traits[name])
            new = round(max(TRAIT_MIN, min(TRAIT_MAX, old + delta)), 2)
            if new == old:
                return False, "没有变化"
            traits[name] = new
            cooldown[name] = int(time.time() * 1000)
            self._save()
            return True, f"{name} {old} → {new}"

        if not text or len(text) > MAX_TEXT:
            return False, "文本为空或超 80 字"
        if _check_redline(text):
            return False, "触碰红线"
        items = self.self_data.setdefault("items", [])
        if action == "remove":
            before = len(items)
            items[:] = [i for i in items if i.get("text") != text]
            if len(items) == before:
                return False, "没找到要删的"
            self._save()
            return True, f"删掉：{text}"
        if action == "update":
            for it in items:
                if it.get("text") == text:
                    return False, "和现有条目相同"
            # update 用 add 语义（新条目替代旧主题），由模型自己删旧的
        if len(items) >= MAX_ITEMS:
            return False, "条目已满 40"
        items.append(
            {
                "id": f"i_{int(time.time())}_{len(items)}",
                "key": key or "其他",
                "text": text,
                "since": int(time.time() * 1000),
            }
        )
        self._save()
        return True, f"加了一条「{key}」：{text}"

    # ---------- 命令 ----------
    @filter.llm_tool(name="set_goal")
    async def set_goal(self, event: AstrMessageEvent, text: str):
        """给自己定一个长期目标（想成为什么样的人，不是具体的事）。

        只在真的想清楚了要成为什么样的人时才用；不要为了显得有目标而用。

        Args:
            text(string): 目标，60 字以内
        """
        ok, note = self._apply_change(
            {"action": "add", "key": "goal", "text": str(text).strip()}
        )
        return note if ok else f"没定成：{note}"

    @filter.command("self")
    async def self_cmd(
        self, event: AstrMessageEvent, args: str = "", extra: str = ""
    ):
        arg = f"{args} {extra}".strip()
        if arg == "reflect":
            yield event.plain_result("开始自省，等一下…")
            await self._reflect("手动触发")
            yield event.plain_result(
                f"自省完成。version={self.self_data.get('version')}，"
                f"改动：{(self.self_data.get('changes') or [{}])[-1].get('note', '无')}"
            )
            return
        if arg.startswith("rollback"):
            parts = arg.split()
            if len(parts) < 2 or not parts[1].isdigit():
                yield event.plain_result("用法：/self rollback 12")
                return
            v = int(parts[1])
            old = _read(VERSIONS_DIR / f"{v:04d}.json", None)
            if not old and v == 1:
                old = _default_self()
            if not old:
                yield event.plain_result(f"没有第 {v} 版。")
                return
            self.self_data = old
            self._save(bump=False)
            yield event.plain_result(f"已回滚到第 {v} 版。")
            return

        if arg == "list":
            changes = self.self_data.get("changes") or []
            if not changes:
                yield event.plain_result("还没有改过。")
                return
            lines = [f"第 {c.get('version')} 版：{c.get('note')}" for c in changes[-10:]]
            yield event.plain_result("\n".join(lines))
            return

        # 默认 show
        traits = self.self_data.get("traits") or {}
        items = self.self_data.get("items") or []
        lines = [f"version {self.self_data.get('version')}"]
        lines.append("性格：" + "、".join(_trait_word(k, float(v)) for k, v in traits.items()))
        for it in items[:12]:
            lines.append(f"- [{it.get('key')}] {it.get('text')}")
        yield event.plain_result("\n".join(lines))

