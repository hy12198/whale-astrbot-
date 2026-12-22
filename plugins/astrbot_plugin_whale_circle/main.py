"""社交圈：记录主人在对话里提到的人，让她知道"你老板"是谁。

只记录主人提到的人，不做真社交（不主动联系别人）。
数据：D:\\whale-astrbot\\circle.json

用法：
  /circle               看当前认识谁
  /circle add 名字|关系   手动加
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

from astrbot.api import logger, star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest

CIRCLE = Path(r"D:\whale-astrbot\circle.json")
MAX_PEOPLE = 20
MASTER_WXID = "wxid_c5jpthmgpy6222"


def _is_master(event) -> bool:
    try:
        return str(event.get_sender_id() or "") == MASTER_WXID
    except Exception:  # noqa: BLE001
        return False


def _is_group_event(event) -> bool:
    """C-63：群聊里不注入/记录主人的关系圈。"""
    try:
        return "GroupMessage" in str(event.unified_msg_origin or "")
    except Exception:  # noqa: BLE001
        return False

# 常见的关系词，用来从「我老板」「我同事」这类说法里提取
RELATION_WORDS = (
    "老板", "同事", "领导", "上司", "老师", "导师", "同学", "室友",
    "朋友", "哥们", "兄弟", "姐们", "闺蜜", "对象", "女朋友", "男朋友",
    "老婆", "老公", "爸", "妈", "父亲", "母亲", "哥", "姐", "弟", "妹",
    "儿子", "女儿", "外公", "外婆", "爷爷", "奶奶", "客户", "甲方",
)
# 长词优先：同一位置「女朋友」先于「朋友」被匹配，finditer 不会再回退到短词。
RELATION_PATTERN = re.compile(
    "|".join(re.escape(w) for w in sorted(RELATION_WORDS, key=len, reverse=True))
)


def _load() -> dict:
    try:
        data = json.loads(CIRCLE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("people", {})
            return data
    except Exception:  # noqa: BLE001
        pass
    return {"people": {}}


def _save(data: dict) -> None:
    tmp = CIRCLE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(CIRCLE)


def _extract(text: str) -> list[tuple[str, str]]:
    """从一句话里找「我老板」「我同事」这类人，返回 [(名字, 关系)]。

    只认 RELATION_WORDS 里的词，避免把普通名词当人。
    用一条「长词优先」的 alternation 匹配，避免「女朋友」又算一个「朋友」；
    同一条消息里同一个关系词只计一次（「我妈妈」不该算两次「妈」）。
    """
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for m in RELATION_PATTERN.finditer(text):
        word = m.group(0)
        if word in seen:
            continue
        seen.add(word)
        out.append((word, word))
    return out


class Main(star.Star):
    def __init__(self, context: star.Context) -> None:
        self.context = context
        self._last_mtime = 0.0
        self._cache: dict = {"people": {}}
        logger.info("[whale-circle] 社交圈插件已加载")

    def _read(self) -> dict:
        try:
            mt = CIRCLE.stat().st_mtime
        except OSError:
            return self._cache
        if mt != self._last_mtime:
            self._cache = _load()
            self._last_mtime = mt
        return self._cache

    def _remember(self, people: list[tuple[str, str]]) -> None:
        if not people:
            return
        data = _load()
        store = data["people"]
        now = int(time.time() * 1000)
        changed = False
        for name, relation in people:
            item = store.get(name) or {"relation": relation, "mentions": 0}
            item["relation"] = relation
            item["mentions"] = int(item.get("mentions") or 0) + 1
            item["lastMention"] = now
            store[name] = item
            changed = True
        if changed:
            # 超过上限时丢最久没提的
            if len(store) > MAX_PEOPLE:
                ordered = sorted(
                    store.items(),
                    key=lambda kv: int(kv[1].get("lastMention") or 0),
                    reverse=True,
                )
                data["people"] = dict(ordered[:MAX_PEOPLE])
            _save(data)

    @filter.on_llm_request()
    async def inject_circle(
        self, event: AstrMessageEvent, req: ProviderRequest
    ) -> None:
        # C-63：只给主人私聊注入/记录关系圈，群聊和陌生人一律不碰。
        if not _is_master(event) or _is_group_event(event):
            return
        prompt = req.prompt or ""
        people = _extract(prompt)
        if people:
            self._remember(people)
        data = self._read()
        store = data.get("people") or {}
        if not store:
            return
        # 只注入提到次数 >= 2 的，避免一次性的名词混进来
        known = [
            (name, info)
            for name, info in store.items()
            if int(info.get("mentions") or 0) >= 2
        ]
        if not known:
            return
        known.sort(key=lambda kv: int(kv[1].get("mentions") or 0), reverse=True)
        lines = [f"- {name}（{info.get('relation')}，提过 {info.get('mentions')} 次）"
                 for name, info in known[:10]]
        req.system_prompt += "\n\n【主人身边的人】\n" + "\n".join(lines) + "\n"

    @filter.command("circle")
    async def circle_cmd(self, event: AstrMessageEvent, args: str = ""):
        # C-52：社交圈是主人的关系信息，只给主人看/改；C-63 排除群聊
        if not _is_master(event) or _is_group_event(event):
            yield event.plain_result("这个只对主人开放。")
            return
        arg = (args or "").strip()
        if arg.startswith("add"):
            parts = arg[3:].strip().split("|")
            if len(parts) != 2:
                yield event.plain_result("用法：/circle add 名字|关系")
                return
            name, relation = parts[0].strip(), parts[1].strip()
            data = _load()
            data["people"][name] = {
                "relation": relation,
                "mentions": 2,
                "lastMention": int(time.time() * 1000),
            }
            _save(data)
            yield event.plain_result(f"记住了：{name}（{relation}）")
            return
        data = self._read()
        store = data.get("people") or {}
        if not store:
            yield event.plain_result("还没记住谁。跟主人聊到「我老板」这类说法时会自动记。")
            return
        ordered = sorted(
            store.items(), key=lambda kv: int(kv[1].get("mentions") or 0), reverse=True
        )
        lines = ["我认识的人："]
        for name, info in ordered[:15]:
            lines.append(f"- {name}（{info.get('relation')}，提过 {info.get('mentions')} 次）")
        yield event.plain_result("\n".join(lines))
