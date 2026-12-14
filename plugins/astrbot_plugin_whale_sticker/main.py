"""鲸鲸表情包插件：把旧家 162 张表情包的使用方式交给模型。

旧家设计：发哪一类由**模型**在回复末尾写 [[sticker:分类名]] 决定，
程序只负责剥标记、挑图、发出去（旧家 chat.js / stickerService.js）。
这里只做前半段：告诉模型有哪些分类、怎么写标记。
标记解析和发送在 whale-relay（转述服务）里。
"""

from __future__ import annotations

import json
import random
from pathlib import Path

from astrbot.api import logger, star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest

DATA_DIR = Path(__file__).parent / "data"
# 直接读 relay 实际发图用的图库，不用插件自带副本（副本会和 relay 漂移）
STICKER_DIR = Path(r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_whale_sticker\data\stickers")
CATEGORIES_FILE = Path(r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_whale_sticker\data\sticker-categories.json")

SEED = "对方说「老板居然提前下班」→ 回「还不快跑 [[sticker:开心]]」"


def _available_categories() -> list[str]:
    if not STICKER_DIR.exists():
        return []
    cats: list[str] = []
    for d in sorted(STICKER_DIR.iterdir()):
        if not d.is_dir():
            continue
        if any(p.is_file() for p in d.iterdir()):
            cats.append(d.name)
    return cats


def _chances() -> dict[str, float]:
    try:
        raw = json.loads(CATEGORIES_FILE.read_text(encoding="utf-8-sig"))
        if isinstance(raw, list):
            return {
                str(item.get("label")): float(item.get("chance") or 0)
                for item in raw
                if isinstance(item, dict) and item.get("label")
            }
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[whale-sticker] 分类概率读取失败: {exc}")
    return {}


class Main(star.Star):
    def __init__(self, context: star.Context) -> None:
        self.context = context
        self.categories = _available_categories()
        self.chances = _chances()
        logger.info(
            f"[whale-sticker] 可用分类 {len(self.categories)} 个：{ '、'.join(self.categories[:8]) }…"
        )

    @filter.on_llm_request()
    async def inject_sticker_help(
        self, event: AstrMessageEvent, req: ProviderRequest
    ) -> None:
        if not self.categories:
            return
        lines = [
            "【表情包】你可以在整段回复的最末尾单独写一个标记 [[sticker:分类名]]，"
            "程序会把标记剥掉并另发一张图；一条回复最多写一个标记。",
            "可用分类：" + "、".join(self.categories),
            f"例如：{SEED}",
        ]
        # 概率高的分类提示更容易用，但不强制
        hot = sorted(
            (c for c in self.categories if self.chances.get(c, 0) >= 0.5),
            key=lambda c: self.chances.get(c, 0),
            reverse=True,
        )
        if hot:
            lines.append("常用：" + "、".join(hot[:6]))

        # 旧家 demandChance≈0.7：五到六成轮次在尾部提醒她带一张。
        # 只在"能轻松接话"的场景提醒，难过/求助不提醒（旧家 ensureSend 也排除这两类）。
        text = (req.prompt or "")[:200]
        sad = any(w in text for w in ("难过", "哭", "委屈", "崩溃", "焦虑", "害怕", "帮忙", "怎么办"))
        if not sad and random.random() < 0.7:
            lines.append(
                "这一轮：如果气氛合适，就在最末尾带一个 [[sticker:分类名]]，"
                "从上面的分类里挑最贴的那一个。"
            )
        req.system_prompt += "\n\n" + "\n".join(lines) + "\n"
