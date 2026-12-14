"""鲸鲸情绪插件：把旧家 src/services/emotionState.js 的状态机移植成 Python。

参数与旧家完全一致：
  DEFAULT_INTENSITY=0.3  DECAY_PER_HOUR=0.85  SWITCH_MIN_DELTA=0.35
  STRONG_DELTA=0.6  MIN_RESIDENT_HOURS=2  MAX_DAILY_DELTA=1.0
  SAME_SOURCE_COOLDOWN=1h  累积窗口=6h  MAX_HISTORY=60

每轮 on_llm_request：
  1. 惰性衰减（不跑定时器）
  2. 按用户消息匹配 triggers → applyEvent
  3. 注入当前情绪（core/tone/lexicon/action/avoid）
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

from astrbot.api import logger, star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest

DATA_DIR = Path(__file__).parent / "data"
ATLAS_FILE = DATA_DIR / "emotion-atlas.json"
STATE_FILE = DATA_DIR / "emotion-state.json"
OLD_ATLAS = Path(r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_whale_emotion\data\emotion-atlas.json")
OLD_STATE = Path(r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_whale_emotion\data\emotion-state.json")

DEFAULT_INTENSITY = 0.3
DECAY_PER_HOUR = 0.85
SWITCH_MIN_DELTA = 0.35
STRONG_DELTA = 0.6
MIN_RESIDENT_HOURS = 2
MAX_DAILY_DELTA = 1.0
SAME_SOURCE_COOLDOWN = 3600 * 1000
ACCUMULATE_WINDOW = 6 * 3600 * 1000
MAX_HISTORY = 60

# 2026-12-14（H-1d）：情绪以前只靠「用户这句里恰好出现 atlas 触发词」驱动，
# 而 atlas 的触发词是描述性的（「被戳中软肋」），真实聊天里几乎不出现——
# 结果 12-08 之后状态机一次没动过，她永远是「平静 0.30」，昨天的难过也就
# 无从「带到今天」。补两路确定性的驱动：钟点（身体）+ 她自己说的话。
BODY_RULES = (
    (23, 3, "困", "这个点身体在闹"),
    (11, 13, "饿", "饭点早就到了"),
    (17, 19, "饿", "晚饭的点"),
    (6, 9, "平静", "刚睡醒，脑子还没转过来"),
)
REPLY_RULES = (
    (r"笑死|哈哈哈|哈哈|嘿嘿|乐死|绷不住", "嘲笑", "自己都笑了"),
    (r"无语|服了|离谱|什么鬼|绝了", "无语", "被蠢到"),
    (r"烦死|气死|受不了|憋屈", "烦躁", "有点烦"),
    (r"委屈|想哭|难过|心里堵", "委屈", "心里堵着"),
    (r"害羞|脸红|别夸|不好意思", "害羞", "被夸到"),
    (r"心疼|心软", "心动", "被戳到"),
)
BODY_COOLDOWN_H = 2.0


def ambient_event(local_now) -> dict | None:
    """按钟点给一个身体事件（跨零点的时段也认）。"""
    hour = int(local_now.tm_hour)
    for start, end, emotion, why in BODY_RULES:
        hit = start <= hour < end if start <= end else (hour >= start or hour < end)
        if hit:
            return {
                "type": f"body:{emotion}",
                "emotion": emotion,
                "delta": 0.15,
                "why": why,
            }
    return None


def reply_event(text: str) -> dict | None:
    """从她自己说出的话里读情绪（她写「笑死」就是真被逗到了）。"""
    t = str(text or "")
    if not t:
        return None
    for pattern, emotion, why in REPLY_RULES:
        if re.search(pattern, t):
            return {
                "type": f"reply:{emotion}",
                "emotion": emotion,
                "delta": 0.2,
                "why": why,
            }
    return None


def _due_for(state: dict, etype: str, now: int, hours: float) -> bool:
    """同一个来源在 hours 内只算一次，别让身体事件把 history 刷满。"""
    window = hours * 3600 * 1000
    return not any(
        h.get("type") == etype and now - int(h.get("at") or 0) < window
        for h in state.get("history") or []
    )


def clamp(n: float, lo: float, hi: float) -> float:
    try:
        v = float(n)
    except (TypeError, ValueError):
        v = lo
    return min(hi, max(lo, v))


def intensity_word(v: float) -> str:
    if v < 0.35:
        return "有点"
    if v < 0.55:
        return "挺"
    if v < 0.75:
        return "很"
    return "特别"


def _read_json(path: Path, fallback):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:  # noqa: BLE001
        return fallback


def _as_int(v, default: int) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


class EmotionState:
    def __init__(self, atlas_file: Path, state_file: Path) -> None:
        self.atlas_file = atlas_file
        self.state_file = state_file
        self._atlas = None
        self._state = None

    def atlas(self) -> dict:
        if self._atlas is None:
            raw = _read_json(self.atlas_file, {}) or {}
            emotions = raw.get("emotions") or {}
            self._atlas = {
                "default": str(raw.get("default") or "平静"),
                "emotions": emotions,
            }
        return self._atlas

    def has(self, emotion: str) -> bool:
        return bool(emotion) and emotion in self.atlas()["emotions"]

    def load(self) -> dict:
        if self._state is not None:
            return self._state
        now = int(time.time() * 1000)
        raw = _read_json(self.state_file, None)
        if not isinstance(raw, dict):
            self._state = {
                "baseline": self.atlas()["default"],
                "intensity": DEFAULT_INTENSITY,
                "since": now,
                "updatedAt": now,
                "history": [],
            }
            return self._state
        baseline = raw.get("baseline")
        self._state = {
            "baseline": baseline if self.has(baseline) else self.atlas()["default"],
            "intensity": clamp(raw.get("intensity", DEFAULT_INTENSITY), 0.05, 1),
            "since": _as_int(raw.get("since"), now),
            "updatedAt": _as_int(raw.get("updatedAt"), now),
            "history": [
                h
                for h in (raw.get("history") or [])
                if isinstance(h, dict)
            ][-MAX_HISTORY:],
        }
        return self._state

    def save(self) -> dict:
        state = self.load()
        state["updatedAt"] = int(time.time() * 1000)
        try:
            _write_json(self.state_file, state)
        except OSError as exc:
            logger.warning(f"[whale-emotion] 状态落盘失败: {exc}")
        return state

    def _decay(self, state: dict, now: int) -> dict:
        hours = (now - (state.get("updatedAt") or now)) / 3600000
        if hours <= 0:
            return state
        state["intensity"] = clamp(
            DEFAULT_INTENSITY
            + (state["intensity"] - DEFAULT_INTENSITY) * (DECAY_PER_HOUR**hours),
            0.05,
            1,
        )
        if state["intensity"] < DEFAULT_INTENSITY + 0.08 and state["baseline"] != self.atlas()["default"]:
            state["baseline"] = self.atlas()["default"]
            state["intensity"] = DEFAULT_INTENSITY
            state["since"] = now
        state["updatedAt"] = now
        return state

    def _daily_used(self, state: dict, now: int) -> float:
        # 只统计真正切换过底色的记录；未切换的日常反应不占额度，
        # 否则聊几小时就把 24h 额度占满，之后强事件也换不了情绪。
        return sum(
            float(h.get("delta") or 0)
            for h in state.get("history") or []
            if h.get("switched")
            and now - int(h.get("at") or 0) < 24 * 3600000
        )

    def _same_source_recently(self, state: dict, etype: str, now: int) -> bool:
        if not etype:
            return False
        return any(
            h.get("type") == etype and now - int(h.get("at") or 0) < SAME_SOURCE_COOLDOWN
            for h in state.get("history") or []
        )

    def apply_event(self, event: dict, now: int | None = None) -> dict:
        now = now or int(time.time() * 1000)
        state = self.load()
        self._decay(state, now)
        emotion = str(event.get("emotion") or "")
        if not self.has(emotion):
            return {"switched": False, "reaction": None, "state": state}
        etype = str(event.get("type") or "")
        if self._same_source_recently(state, etype, now):
            return {"switched": False, "reaction": None, "state": state}

        delta = clamp(event.get("delta", 0.1), 0.02, STRONG_DELTA)
        why = str(event.get("why") or "")

        if emotion == state["baseline"]:
            state["intensity"] = clamp(state["intensity"] + delta, 0.05, 1)
            state["updatedAt"] = now
            state["history"].append(
                {"at": now, "type": etype, "emotion": emotion, "delta": delta, "why": why, "switched": False, "add": True}
            )
            state["history"] = state["history"][-MAX_HISTORY:]
            return {"switched": False, "reaction": {"emotion": emotion, "delta": delta, "why": why}, "state": self.save()}

        recent_same = sum(
            float(h.get("delta") or 0)
            for h in state["history"]
            if h.get("emotion") == emotion and now - int(h.get("at") or 0) < ACCUMULATE_WINDOW
        )
        accumulated = recent_same + delta
        resident_hours = (now - int(state.get("since") or now)) / 3600000
        can_switch = accumulated >= STRONG_DELTA or (
            accumulated >= SWITCH_MIN_DELTA and resident_hours >= MIN_RESIDENT_HOURS
        )

        if not can_switch:
            state["history"].append(
                {"at": now, "type": etype, "emotion": emotion, "delta": delta, "why": why, "switched": False}
            )
            state["history"] = state["history"][-MAX_HISTORY:]
            state["updatedAt"] = now
            self.save()
            return {"switched": False, "reaction": {"emotion": emotion, "delta": delta, "why": why}, "state": state}

        if self._daily_used(state, now) >= MAX_DAILY_DELTA:
            return {"switched": False, "reaction": {"emotion": emotion, "delta": delta, "why": why}, "state": state}

        state["baseline"] = emotion
        # 切换后的强度必须高于回落阈值（DEFAULT_INTENSITY + 0.08），
        # 否则弱切换（accumulated≈0.35）刚切过去就会被 _decay 弹回默认。
        state["intensity"] = clamp(
            max(accumulated, DEFAULT_INTENSITY + 0.09), 0.05, 1
        )
        state["since"] = now
        state["updatedAt"] = now
        state["history"].append(
            {"at": now, "type": etype, "emotion": emotion, "delta": accumulated, "why": why, "switched": True}
        )
        state["history"] = state["history"][-MAX_HISTORY:]
        return {"switched": True, "reaction": {"emotion": emotion, "delta": accumulated, "why": why}, "state": self.save()}

    def current(self, now: int | None = None) -> dict:
        now = now or int(time.time() * 1000)
        state = self.load()
        self._decay(state, now)
        last = next(
            (h for h in reversed(state["history"]) if h.get("emotion") == state["baseline"] and h.get("why")),
            None,
        )
        meta = self.atlas()["emotions"].get(state["baseline"]) or {}
        return {
            "baseline": state["baseline"],
            "intensity": round(state["intensity"], 2),
            "word": intensity_word(state["intensity"]),
            "sticker": str(meta.get("sticker") or ""),
            "why": str(last.get("why") or "") if last else "",
            "sinceHours": round(max(0, (now - int(state.get("since") or now)) / 3600000), 1),
            "core": str(meta.get("core") or ""),
            "tone": str(meta.get("tone") or ""),
            "action": str(meta.get("action") or ""),
            "lexicon": [str(x) for x in (meta.get("lexicon") or [])],
            "avoid": str(meta.get("avoid") or ""),
        }


def _seed_data() -> None:
    """首次运行：把旧家的档案和状态复制过来（只读旧家）。

    seeding 失败不能让插件加载失败——用内置默认值也能跑。
    """
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        if not ATLAS_FILE.exists() and OLD_ATLAS.exists():
            ATLAS_FILE.write_text(
                OLD_ATLAS.read_text(encoding="utf-8-sig"), encoding="utf-8"
            )
        if not STATE_FILE.exists() and OLD_STATE.exists():
            STATE_FILE.write_text(
                OLD_STATE.read_text(encoding="utf-8-sig"), encoding="utf-8"
            )
    except (OSError, UnicodeDecodeError) as exc:
        logger.warning(f"[whale-emotion] 档案 seeding 失败，用内置默认值：{exc}")


class Main(star.Star):
    def __init__(self, context: star.Context) -> None:
        self.context = context
        _seed_data()
        self.emotion = EmotionState(ATLAS_FILE, STATE_FILE)
        atlas = self.emotion.atlas()
        logger.info(f"[whale-emotion] 档案 {len(atlas['emotions'])} 条，默认 {atlas['default']}")

    @filter.on_llm_request()
    async def inject_emotion(
        self, event: AstrMessageEvent, req: ProviderRequest
    ) -> None:
        text = (req.prompt or "")[:500]
        now = int(time.time() * 1000)

        # 身体节律先走：这个点该困就是困，与聊了什么无关
        amb = ambient_event(time.localtime())
        if amb and _due_for(self.emotion.load(), amb["type"], now, BODY_COOLDOWN_H):
            self.emotion.apply_event(amb, now)

        # 按 triggers 关键词匹配，做一轮事件注入
        emotions = self.emotion.atlas()["emotions"]
        for name, meta in emotions.items():
            triggers = [str(t) for t in (meta.get("triggers") or [])]
            if any(t and t in text for t in triggers):
                kind = str(meta.get("kind") or "reaction")
                delta = 0.3 if kind == "baseline" else 0.2
                self.emotion.apply_event(
                    {"type": f"chat:{name}", "emotion": name, "delta": delta, "why": "聊天里被戳到"},
                    now,
                )
                break  # 一轮最多注入一个情绪事件

        cur = self.emotion.current(now)
        lines = [
            f"【当前情绪：{cur['baseline']}（{cur['word']} {cur['intensity']:.2f}，已持续 {cur['sinceHours']} 小时）】"
        ]
        if cur["core"]:
            lines.append(cur["core"])
        if cur["tone"]:
            lines.append(f"说话方式：{cur['tone']}")
        if cur["lexicon"]:
            lines.append("可以用：" + "、".join(cur["lexicon"][:4]))
        if cur["action"]:
            lines.append(f"动作感：{cur['action']}")
        if cur["avoid"]:
            lines.append(f"注意：{cur['avoid']}")
        block = "\n".join(lines)
        req.system_prompt += f"\n\n{block}\n"

    @filter.on_decorating_result()
    async def feel_reply(self, event: AstrMessageEvent) -> None:
        """她自己说出口的话也会反过来影响她（说完「笑死」自己也乐一下）。"""
        try:
            res = event.get_result()
            text = (res.get_plain_text() if res else "") or ""
        except Exception:  # noqa: BLE001
            return
        ev = reply_event(text)
        if not ev:
            return
        now = int(time.time() * 1000)
        if not _due_for(self.emotion.load(), ev["type"], now, 1.0):
            return
        try:
            self.emotion.apply_event(ev, now)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[whale-emotion] 她自己的话没算进去：{exc}")
