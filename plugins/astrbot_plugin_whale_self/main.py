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
MASTER_WXID = "wxid_c5jpthmgpy6222"
OWNER_PRIVATE_TAIL = f"wechat:private:{MASTER_WXID}"
OWNER_SESSION_LIKE = f"%!{OWNER_PRIVATE_TAIL}"
OWNER_MIGRATED_SESSION = f"migrated:{MASTER_WXID}"
OWNER_SESSION_COND = "(session LIKE ? OR session = ? OR session = ?)"
OWNER_SESSION_ARGS = (OWNER_SESSION_LIKE, OWNER_PRIVATE_TAIL, OWNER_MIGRATED_SESSION)
EMOTION_STATE = Path(
    r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_whale_emotion\data\emotion-state.json"
)
CARE_POLICY_FILE = Path(r"D:\whale-astrbot\care_policy.json")

# B1/B2（2026-12-13 任务书）原本是 pending → 主人 apply。
# 2026-12-17 主人授权：她提的 self.items 修改直接自动生效；红线/权限/限额仍守。
# 旧 pending 继续保留，仍可人工 /self patch apply/reject。
PATCH_PENDING = DATA_DIR / "patches" / "pending"
PATCH_APPLIED = DATA_DIR / "patches" / "applied"
KEEP_APPLIED = 30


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
# 人设卡正文自改：除红线外开放。名字/别名/称呼/主人关系/安全边界/系统硬性要求
# 这些词或短语一出现就拒绝（2026-12-18 主人授权）。
PERSONA_REDLINE_EXTRA = ("小鲸鱼", "Whaley", "鲸鲸", "小鲸娘", "鲸鱼娘", "小鲸", "称呼", "硬性要求")


def _persona_redline_hit(text: str) -> bool:
    s = str(text or "")
    return _check_redline(s) or any(w in s for w in PERSONA_REDLINE_EXTRA)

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
    """首次运行的基础自我模型。

    2026-12-13：原来这里会从旧家 `D:\\whale-girl\\data\\persona-self\\self.json`
    迁 items。新家 self.json 早就有了（08:29），迁移分支实际从不触发，
    只留下一根指向旧家的硬编码。旧家已退役，直接删。
    """
    now = int(time.time() * 1000)
    return {
        "version": 1,
        "updatedAt": now,
        "lastReflectAt": 0,
        "traits": dict(INITIAL_TRAITS),
        "traitChangedAt": {},
        "items": [],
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


def _normalize_for_dup(text: str) -> str:
    return re.sub(r"[^\w\u4e00-\u9fff]", "", str(text or ""))


def _lcs_len(a: str, b: str) -> int:
    """两个短文本的最长公共子串长度（用于 X-10 的近重复判断）。"""
    if not a or not b:
        return 0
    best = 0
    prev = [0] * (len(b) + 1)
    for i in range(1, len(a) + 1):
        cur = [0] * (len(b) + 1)
        for j in range(1, len(b) + 1):
            if a[i - 1] == b[j - 1]:
                cur[j] = prev[j - 1] + 1
                best = max(best, cur[j])
        prev = cur
    return best


def _dedupe_style_texts(texts: list[str], min_shared: int = 8) -> list[str]:
    """保留同一句习惯的最新版本，旧近重复不注入；不改 self.json。

    以后出现的条目在列表末尾。先倒着看，保留最新；共享一段 >=min_shared
    字的旧文本视为同一习惯。最长公共子串能抓住「先接住情绪再拆问题」
    这类换了语序但核心没变的重复，不会把只有两三个常用字相同的条目并掉。
    """
    kept: list[str] = []
    for text in reversed([str(t or "").strip() for t in texts if str(t or "").strip()]):
        norm = _normalize_for_dup(text)
        if any(_lcs_len(norm, _normalize_for_dup(k)) >= min_shared for k in kept):
            continue
        kept.append(text)
    kept.reverse()
    return kept


def _is_master(event) -> bool:
    """工具/命令是不是主人发的（patch 通道只对主人开）。"""
    try:
        return str(event.get_sender_id() or "") == MASTER_WXID
    except Exception:  # noqa: BLE001
        return False


def _is_group_event(event) -> bool:
    """C-64：自我模型/自省/反馈只对主人私聊，群聊不注入也不记反馈。"""
    try:
        return "GroupMessage" in str(event.unified_msg_origin or "")
    except Exception:  # noqa: BLE001
        return False


def _patch_id() -> str:
    return "p_" + time.strftime("%Y%m%d_%H%M%S")


def _write_patch(patch: dict) -> Path:
    PATCH_PENDING.mkdir(parents=True, exist_ok=True)
    path = PATCH_PENDING / f"{patch['id']}.json"
    _write(path, patch)
    return path


def _list_patches() -> list[dict]:
    if not PATCH_PENDING.exists():
        return []
    out: list[dict] = []
    for f in sorted(PATCH_PENDING.glob("*.json")):
        d = _read(f, None)
        if isinstance(d, dict) and d.get("id"):
            out.append(d)
    return out


def _find_patch(pid: str) -> dict | None:
    for p in _list_patches():
        if p.get("id") == pid:
            return p
    return None


def _prune_applied(keep: int = KEEP_APPLIED) -> None:
    if not PATCH_APPLIED.exists():
        return
    files = sorted(PATCH_APPLIED.glob("*.json"))
    for f in files[:-keep]:
        try:
            f.unlink()
        except OSError:
            pass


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
            cur = int(self.self_data.get("version") or 0)
            nxt = cur + 1
            # C-52：回滚会把 version 退回旧值；版本号必须单调递增，
            # 否则下一次保存会覆盖已有的版本快照（历史链断掉）。
            try:
                nums = [
                    int(p.stem)
                    for p in VERSIONS_DIR.glob("*.json")
                    if p.stem.isdigit()
                ]
                if nums:
                    nxt = max(nxt, max(nums) + 1)
            except Exception:  # noqa: BLE001
                pass
            self.self_data["version"] = nxt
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
        # C-64：只有主人私聊能看她的自我模型/自省，也才能写 ownerFeedback。
        if not _is_master(event) or _is_group_event(event):
            return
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
                if key == "style":
                    texts = _dedupe_style_texts(texts)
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
            for g in goals[:5]:
                p = g.get("progress")
                if isinstance(p, (int, float)):
                    pct = int(max(0.0, min(1.0, float(p))) * 100)
                    lines.append(f"- {g.get('text')}（进展 {pct}%）")
                else:
                    lines.append(f"- {g.get('text')}")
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
            logger.info("[whale-self] 自省任务已启动（21:35–21:59 定时窗口 + 高情绪）")

    async def _loop(self) -> None:
        while True:
            try:
                now = time.localtime()
                # REFLECT_HOUR 的最后 25 分钟（默认 21:35–21:59）都可以补：
                # 机器可能 21:40 才开机，窗口留宽一点才不会直接错过。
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
                "SELECT total, user_msg FROM memory_units WHERE day=? AND total>=6 AND "
                + OWNER_SESSION_COND
                + " ORDER BY total DESC LIMIT 8",
                (today, *OWNER_SESSION_ARGS),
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
            '"text":"不超过80字","traitName":"仅traits时填","traitDelta":0.1,'
            '"goalsProgress":[{"text":"目标原文","progress":60}]}\n'
            "goalsProgress 是给上面「你想成为的样子」里每个目标估的进展（0-100），"
            "可以单独给、不影响上面那条变化；没有目标就省略。\n"
            "都没有就输出 {}。"
        )
        try:
            umo = ""
            prov_id = await self.context.get_current_chat_provider_id(umo)
            resp = await self.context.llm_generate(chat_provider_id=prov_id, prompt=prompt)
            raw = (getattr(resp, "completion_text", "") or "").strip()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[whale-self] 自省调用失败: {exc}")
            return
        # 一次成功的自省尝试就占掉本轮窗口：即便模型回「无变化」/空/解析不出，
        # 也不该每 5 分钟重复调用。调用本身失败（上面的 return）不算，留给下一拍重试。
        # 手动 /self reflect 不占窗口（否则定时自省会被跳过）。
        if reason != "手动触发":
            self.self_data["lastReflectAt"] = int(time.time() * 1000)
            _write(SELF_FILE, self.self_data)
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
        # 目标进展：单独处理，不依赖上面那条变化成不成功
        gp = change.get("goalsProgress")
        if isinstance(gp, list):
            goals = self.self_data.get("goals") or []
            moved = 0
            for item in gp:
                if not isinstance(item, dict):
                    continue
                t = str(item.get("text") or "").strip()
                try:
                    p = float(item.get("progress"))
                except (TypeError, ValueError):
                    continue
                for g in goals:
                    if str(g.get("text") or "").strip() == t:
                        g["progress"] = max(0.0, min(1.0, p / 100.0))
                        g["lastMovedAt"] = int(time.time() * 1000)
                        moved += 1
                        break
            if moved:
                _write(SELF_FILE, self.self_data)
                self._log(f"{reason}: 目标进展更新 {moved} 条")
                logger.info(f"[whale-self] 目标进展更新 {moved} 条")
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
            goals.append(
            {
                "text": text,
                "since": int(time.time() * 1000),
                "progress": 0.0,
                "lastMovedAt": int(time.time() * 1000),
            }
        )
            self._save()
            return True, f"给自己定了个目标：{text}"

        if key == "care":
            # 她自己调主动搭话策略：只允许动窗口和次数，且有上限保护。
            # 只合并允许字段（windows/maxPerDay/reason），保留 everyMinutes、
            # enabled、onlyMaster、history 等其它字段；LLM 传的其它键一律忽略。
            try:
                incoming = json.loads(text)
            except json.JSONDecodeError:
                return False, "care 策略不是合法 JSON"
            if not isinstance(incoming, dict):
                return False, "care 策略格式不对"
            existing = _read(CARE_POLICY_FILE, {})
            if not isinstance(existing, dict):
                existing = {}
            policy = dict(existing)
            windows = incoming.get("windows")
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
            max_per_day = incoming.get("maxPerDay")
            if max_per_day is not None:
                try:
                    val = int(max_per_day)
                except (TypeError, ValueError):
                    return False, "maxPerDay 必须是整数"
                if not 1 <= val <= 3:
                    return False, "maxPerDay 只能在 1–3 之间"
                policy["maxPerDay"] = val
            reason = incoming.get("reason")
            if isinstance(reason, str) and reason.strip():
                policy["adjustReason"] = reason.strip()
            now_ms = int(time.time() * 1000)
            policy["updatedAt"] = now_ms
            policy["lastAdjustAt"] = now_ms
            try:
                _write(CARE_POLICY_FILE, policy)
            except OSError as exc:
                return False, f"写 care 策略失败：{exc}"
            return True, f"主动搭话策略已调：{reason or '无理由'}"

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

    def _apply_patch_record(self, p: dict, approved_by: str) -> tuple[bool, str]:
        """Apply one self.items patch and write the audit record.

        approved_by is "self" for auto-apply or "owner" for the legacy
        /self patch apply path.  Red lines are re-checked by _apply_change.
        """
        if str(p.get("target") or "self.items") != "self.items":
            return False, "只支持 self.items 的补丁"
        ok, note = self._apply_change(
            {"action": "add", "key": "style", "text": p.get("after", "")}
        )
        if not ok:
            return False, note
        PATCH_APPLIED.mkdir(parents=True, exist_ok=True)
        _write(
            PATCH_APPLIED / f"{p['id']}.json",
            {
                **p,
                "status": "applied",
                "appliedAt": int(time.time() * 1000),
                "afterItem": p.get("after"),
                "approvedBy": approved_by,
            },
        )
        try:
            (PATCH_PENDING / f"{p['id']}.json").unlink(missing_ok=True)
        except OSError:
            pass
        _prune_applied()
        return True, note

    async def _patch_cmd(self, event: AstrMessageEvent, arg: str):
        if not _is_master(event):
            yield event.plain_result("这个只对主人开放。")
            return
        """B1/B2：/self patch list|show|apply|reject|rollback。"""
        parts = arg.split()
        sub = parts[1] if len(parts) > 1 else "list"
        pid = parts[2] if len(parts) > 2 else ""
        logger.info(f"[whale-self] patch cmd arg={arg!r} parts={parts!r}")

        if sub == "list":
            patches = _list_patches()
            if not patches:
                yield event.plain_result("没有待审的修改。")
                return
            lines = [
                f"{p['id']}：{str(p.get('after'))[:40]}（{p.get('reason') or '没写理由'}）"
                for p in patches
            ]
            yield event.plain_result("\n".join(lines))
            return

        if sub == "show":
            p = _find_patch(pid)
            if not p:
                yield event.plain_result(f"没有 {pid}。")
                return
            yield event.plain_result(
                f"{p['id']}\ntarget={p.get('target')}\n"
                f"改后：{p.get('after')}\n理由：{p.get('reason') or '（没写）'}"
            )
            return

        if sub == "apply":
            p = _find_patch(pid)
            logger.info(f"[whale-self] apply pid={pid!r} found={bool(p)}")
            if not p:
                yield event.plain_result(f"没有 {pid}。")
                return
            ok, note = self._apply_patch_record(p, approved_by="owner")
            logger.info(f"[whale-self] apply result ok={ok} note={note!r}")
            if not ok:
                yield event.plain_result(f"没生效：{note}")
                return
            yield event.plain_result(
                f"{p['id']} 已生效：「{p.get('after')}」。下一轮说话会跟着变。"
                f"不满意用 /self patch rollback {p['id']}"
            )
            return

        if sub in ("reject", "rollback"):
            if sub == "reject":
                p = _find_patch(pid)
                if not p:
                    yield event.plain_result(f"没有 {pid}。")
                    return
                try:
                    (PATCH_PENDING / f"{p['id']}.json").unlink(missing_ok=True)
                except OSError:
                    pass
                yield event.plain_result(f"{pid} 已拒绝。")
                return

            f = PATCH_APPLIED / f"{pid}.json"
            d = _read(f, None)
            if not isinstance(d, dict):
                yield event.plain_result(f"没有 {pid} 的生效记录。")
                return
            if str(d.get("kind") or "") == "persona":
                pm = getattr(self.context, "persona_manager", None)
                persona_id = str(d.get("personaId") or "")
                before = d.get("beforePrompt")
                if pm is None or not persona_id or not isinstance(before, str):
                    yield event.plain_result(f"{pid} 的人设回退信息不完整。")
                    return
                try:
                    await pm.update_persona(persona_id, system_prompt=before)
                except Exception as exc:  # noqa: BLE001
                    yield event.plain_result(f"人设回退失败：{exc}")
                    return
                d["status"] = "reverted"
                d["revertedAt"] = int(time.time() * 1000)
                _write(f, d)
                yield event.plain_result(f"{pid} 已回退人设卡。")
                return
            items = self.self_data.get("items") or []
            target = str(d.get("afterItem") or "")
            before = len(items)
            items[:] = [it for it in items if str(it.get("text")) != target]
            if len(items) == before:
                yield event.plain_result("这条已经不在 items 里了。")
                return
            self._save()
            d["status"] = "reverted"
            d["revertedAt"] = int(time.time() * 1000)
            _write(f, d)
            yield event.plain_result(f"{pid} 已回退。")
            return

        yield event.plain_result(
            "用法：/self patch list | show <id> | apply <id> | reject <id> | rollback <id>"
        )

    @filter.llm_tool(name="propose_patch")
    async def propose_patch(
        self,
        event: AstrMessageEvent,
        after: str,
        reason: str = "",
        target: str = "self.items",
    ):
        """提一条对你自己人设的修改并立即生效（红线仍不可碰）。

        2026-12-17 主人授权后，不再需要主人逐条 apply；这个工具会直接改
        self.items，同时写一份 applied 审计记录，可用 /self patch rollback 撤销。

        Args:
            after(string): 改完之后的那句话（60 字以内）
            reason(string): 为什么想这么改
            target(string): 改哪里，目前只支持 self.items（你自己攒的偏好/说话习惯）
        """
        if not _is_master(event):
            return "这个工具只对主人开放。"
        if str(target) != "self.items":
            return "propose_patch 只支持 self.items；人设卡正文用 propose_persona_patch 改。"
        text = str(after or "").strip()[:MAX_TEXT]
        if not text:
            return "改后的内容不能为空。"
        if _check_redline(text):
            return "这句碰到红线（名字/身份/主人/安全/边界），不能改。"
        patch = {
            "id": _patch_id(),
            "target": "self.items",
            "after": text,
            "reason": str(reason or "")[:200],
            "createdAt": int(time.time() * 1000),
            "status": "pending",
        }
        ok, note = self._apply_patch_record(patch, approved_by="self")
        if not ok:
            return f"没生效：{note}"
        return (
            f"已自动生效 {patch['id']}：「{text}」。"
            f"不是待审，下一轮说话就会跟着变；不满意用 /self patch rollback {patch['id']}"
        )

    async def _persona_target(self, event: AstrMessageEvent):
        """当前会话选中的鲸鲸人设卡；拿不到就返回错误文案。"""
        pm = getattr(self.context, "persona_manager", None)
        if pm is None:
            return None, None, "人设管理器不可用"
        umo = str(getattr(event, "unified_msg_origin", "") or "")
        platform_name = ""
        try:
            platform_name = str(event.get_platform_name() or "")
        except Exception:  # noqa: BLE001
            pass
        try:
            pid, _selected, _ = await pm.resolve_selected_persona(
                umo=umo, platform_name=platform_name
            )
        except Exception as exc:  # noqa: BLE001
            return None, None, f"解析当前人设失败：{exc}"
        if not pid or pid in ("default", "_chatui_default_"):
            return None, None, f"当前会话人设是 {pid!r}，不能自动改"
        try:
            persona = await pm.get_persona(pid)
        except Exception as exc:  # noqa: BLE001
            return None, None, f"读不到当前人设：{exc}"
        if not persona:
            return None, None, "读不到当前人设"
        return pm, (pid, persona), ""

    @filter.llm_tool(name="propose_persona_patch")
    async def propose_persona_patch(
        self,
        event: AstrMessageEvent,
        old: str,
        new: str,
        reason: str = "",
    ):
        """改你自己的人设卡正文：把原句 old 替换成 new，立即生效（红线仍不可碰）。

        2026-12-18 主人授权：人设卡正文除红线外可以自己改。名字/别名/称呼/
        主人关系/安全边界/系统硬性要求这些红线词涉及的句子不能动。
        改完写审计记录，可用 /self patch rollback <id> 回退。

        Args:
            old(string): 要替换的原句/原段（必须和当前人设卡原文一致，且只出现一次）
            new(string): 替换后的文字（可留空表示删除）
            reason(string): 为什么想这么改
        """
        if not _is_master(event):
            return "这个工具只对主人开放。"
        pm, target, err = await self._persona_target(event)
        if err:
            return err
        persona_id, persona = target
        current = str(getattr(persona, "system_prompt", "") or "")
        old_text = str(old or "")
        new_text = str(new or "")
        if not old_text.strip():
            return "old 不能为空。"
        if len(old_text) > 1000 or len(new_text) > 2000:
            return "一次改的片段太长了（old≤1000 字、new≤2000 字）。"
        if old_text not in current:
            return "找不到原句，old 必须和当前人设卡原文完全一致。"
        if current.count(old_text) != 1:
            return "原句出现不止一次，请换一段更唯一的文字。"
        if _persona_redline_hit(old_text):
            return "这段属于红线（名字/称呼/主人/安全/边界/系统），不能改。"
        if _persona_redline_hit(new_text):
            return "改后的文字碰到红线（名字/称呼/主人/安全/边界/系统），不能写进去。"
        if old_text == new_text:
            return "没改。"
        updated = current.replace(old_text, new_text, 1)
        if len(updated) < 300 or len(updated) > 12000:
            return "改完后的人设卡长度不合理，没生效。"
        try:
            await pm.update_persona(persona_id, system_prompt=updated)
        except Exception as exc:  # noqa: BLE001
            return f"没生效：{exc}"
        patch = {
            "id": _patch_id(),
            "kind": "persona",
            "target": "self.persona",
            "personaId": persona_id,
            "old": old_text[:1000],
            "new": new_text[:2000],
            "reason": str(reason or "")[:200],
            "createdAt": int(time.time() * 1000),
            "status": "applied",
            "appliedAt": int(time.time() * 1000),
            "approvedBy": "self",
            "beforePrompt": current,
            "afterPrompt": updated,
        }
        PATCH_APPLIED.mkdir(parents=True, exist_ok=True)
        _write(PATCH_APPLIED / f"{patch['id']}.json", patch)
        _prune_applied()
        logger.info(
            f"[whale-self] persona 自改生效 pid={persona_id} id={patch['id']} "
            f"old={old_text[:30]!r} new={new_text[:30]!r}"
        )
        return (
            f"已自动生效 {patch['id']}：人设卡「{old_text[:24]}…」→"
            f"「{new_text[:24]}…」。可 /self patch rollback {patch['id']}"
        )

    @filter.command("self")
    async def self_cmd(self, event: AstrMessageEvent, args: GreedyStr = ""):
        # C-52：/self 会改/回滚人设、触发自省，只对主人开放（陌生人命令也要拦）；C-64 排群聊
        if not _is_master(event) or _is_group_event(event):
            yield event.plain_result("这个只对主人开放。")
            return
        # 实测 GreedyStr 只拿到第一个词（`/self patch apply p_xxx` → "patch"），
        # 所以直接从原始消息里切，别依赖框架的参数解析。
        raw = str(getattr(event, "message_str", "") or "").strip()
        words = raw.split()
        if words and words[0].lstrip("/").startswith("self"):
            arg = " ".join(words[1:]).strip()
        else:
            arg = str(args or "").strip()
        logger.info(f"[whale-self] self cmd raw={raw!r} arg={arg!r}")
        if arg.startswith("patch"):
            async for r in self._patch_cmd(event, arg):
                yield r
            return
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

