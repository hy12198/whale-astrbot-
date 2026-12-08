"""浏览器工具插件（移植自 cli-anything 的 browser-cli 部分）。

把旧家 browser-cli.js（Edge CDP）注册成模型可调用的工具：
  - browser_open / browser_snapshot / browser_eval / browser_screenshot
只对主人开放。命令执行走旧家 node.exe（只读复用）。
"""

from __future__ import annotations

import asyncio
import json
import subprocess

from astrbot.api import logger, star
from astrbot.api.event import AstrMessageEvent, filter

NODE = r"D:\whale-astrbot\runtime\node.exe"
CLI = r"D:\whale-astrbot\runtime\cli-anything\browser-cli.js"
MASTER_WXID = "wxid_c5jpthmgpy6222"


def _is_master(event: AstrMessageEvent) -> bool:
    try:
        uid = str(event.get_sender_id() or "")
    except Exception:  # noqa: BLE001
        uid = ""
    return uid == MASTER_WXID


def _run(args: list[str], timeout: int = 90) -> dict:
    try:
        proc = subprocess.run(
            [NODE, CLI, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            encoding="utf-8",
            errors="replace",
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "timeout"}
    text = (proc.stdout or "").strip()
    if not text:
        return {"ok": False, "error": "empty_output", "detail": (proc.stderr or "")[-200:]}
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {"ok": False, "error": "bad_json", "detail": text[:300]}


def _brief(data: dict, max_chars: int = 900) -> str:
    if not data.get("ok"):
        return f"失败：{data.get('error')} {str(data.get('detail') or '')[:200]}"
    parts = []
    if data.get("title"):
        parts.append(f"标题：{data['title']}")
    if data.get("url"):
        parts.append(f"网址：{data['url']}")
    text = str(data.get("text") or "").strip()
    if text:
        parts.append(text[:max_chars])
    elements = data.get("elements") or []
    if elements:
        rows = []
        for el in elements[:12]:
            if isinstance(el, dict):
                t = str(el.get("text") or "").strip()[:50]
                if t:
                    rows.append(f"[{el.get('i', '?')}] {t}")
        if rows:
            parts.append("元素：\n" + "\n".join(rows))
    return "\n".join(parts)[:1800]


class Main(star.Star):
    MAX_CALLS_PER_TOOL = 1
    CALL_TTL = 120  # 秒：计数按滑动窗口，不是“一辈子”

    def __init__(self, context: star.Context) -> None:
        self.context = context
        self._calls: dict[str, dict[str, tuple[int, float]]] = {}
        logger.info("[cli-anything] 浏览器工具已注册")

    def _allow(self, event: AstrMessageEvent, tool: str) -> bool:
        """同一会话同一工具在 TTL 窗口内最多调 N 次。

        浏览器一次调用要 15–17 秒。计数必须带时间窗口，
        否则“本轮最多 1 次”会变成“这个会话以后永远不能再用”。
        """
        import time

        try:
            sid = str(event.unified_msg_origin)
        except Exception:  # noqa: BLE001
            sid = "default"
        now = time.time()
        bucket = self._calls.setdefault(sid, {})
        count, ts = bucket.get(tool, (0, 0.0))
        if now - ts > self.CALL_TTL:
            count = 0
        count += 1
        bucket[tool] = (count, now)
        return count <= self.MAX_CALLS_PER_TOOL

    def _refuse(self, tool: str) -> str:
        return (
            f"「{tool}」这一轮已经调了 {self.MAX_CALLS_PER_TOOL} 次，别再用它试了。"
            "要么换一种方法，要么直接告诉主人没成功、失败在哪。"
        )

    @filter.llm_tool(name="browser_open")
    async def browser_open(self, event: AstrMessageEvent, url: str):
        """用浏览器打开一个网页并读取页面内容。需要看网页、点链接、查正文时用。

        Args:
            url(string): 完整网址，例如 https://www.bilibili.com
        """
        if not _is_master(event):
            return "这个工具只对主人开放。"
        if not self._allow(event, "browser_open"):
            return self._refuse("browser_open")
        data = await asyncio.to_thread(_run, ["open", url])
        return _brief(data)

    @filter.llm_tool(name="browser_snapshot")
    async def browser_snapshot(self, event: AstrMessageEvent):
        """读取当前浏览器页面上的文字和可点击元素（不重新打开网页）。"""
        if not _is_master(event):
            return "这个工具只对主人开放。"
        if not self._allow(event, "browser_snapshot"):
            return self._refuse("browser_snapshot")
        data = await asyncio.to_thread(_run, ["snapshot"])
        return _brief(data)

    @filter.llm_tool(name="browser_eval")
    async def browser_eval(self, event: AstrMessageEvent, js: str):
        """在当前页面执行一段 JavaScript 并返回结果。用来提取结构化数据。

        Args:
            js(string): 要执行的 JS 表达式
        """
        if not _is_master(event):
            return "这个工具只对主人开放。"
        if not self._allow(event, "browser_eval"):
            return self._refuse("browser_eval")
        data = await asyncio.to_thread(_run, ["eval", js])
        return _brief(data, 1200)
