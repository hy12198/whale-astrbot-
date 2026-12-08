"""主动分享插件（daily-share 简化版）。

旧家版自己找热点、自己写分享；这里复用它已经刷到的素材：
  - 读 astrbot_plugin_bili_browse 的 state.json
  - 有素材且距上次投递 > 6 小时，就 POST 到 relay 的 /api/share/pending
  - relay 的 care 通道取走 → 桥接发送

注意：分享和主动搭话共用 care 的每日名额（旧家 care.maxPerDay=1）。
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import requests

from astrbot.api import logger, star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest

RELAY = "http://127.0.0.1:8787"
BILI_STATE = (
    Path(r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_bili_browse\data\state.json")
)
SELF_STATE = Path(__file__).parent / "data" / "state.json"
MIN_INTERVAL = 6 * 3600


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


class Main(star.Star):
    def __init__(self, context: star.Context) -> None:
        self.context = context
        self._last_post = 0.0
        self._backoff_until = 0.0
        state = _read(SELF_STATE)
        self._last_post = float(state.get("lastPostAt") or 0)
        logger.info(f"[daily-share] 上次投递 {int(self._last_post)}")

    def _post_videos(self, videos: list[str]) -> bool:
        try:
            r = requests.post(
                f"{RELAY}/api/share/pending",
                json={"videos": videos},
                timeout=5,
            )
            return r.status_code == 200
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[daily-share] 投递失败: {exc}")
            return False

    @filter.on_llm_request()
    async def queue_share(
        self, event: AstrMessageEvent, req: ProviderRequest
    ) -> None:
        now = time.time()
        # 退避：失败后不要每轮都重试（relay 挂了会拖慢每次回复）
        if now - self._last_post < MIN_INTERVAL:
            return
        backoff = self._backoff_until or 0
        if now < backoff:
            return
        bili = _read(BILI_STATE)
        rounds = bili.get("rounds") or []
        if not rounds:
            return
        videos = [v.get("title") for v in (rounds[-1].get("videos") or [])[:4] if v.get("title")]
        if not videos:
            return
        ok = await asyncio.to_thread(self._post_videos, videos)
        if ok:
            self._last_post = now
            self._backoff_until = 0
            _write(SELF_STATE, {"lastPostAt": now, "videos": videos})
            logger.info(f"[daily-share] 已投递 {len(videos)} 条素材给 relay")
        else:
            # 失败退避 5 分钟，避免挂在回复关键路径上反复超时
            self._backoff_until = now + 300
            logger.warning("[daily-share] 投递失败，5 分钟后再试")
