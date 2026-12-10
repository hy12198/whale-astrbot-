"""鲸鲸的心愿单（任务 2：自主生活）。

她可以自己记“我想做……”（不是主人要求的），每天 15:00 如果有一件“想做”的，
就自己去把它做了，并把结果写进日记。

状态：want → doing → done / abandoned
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import requests

from astrbot.api import logger, star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest
from astrbot.core.star.filter.command import GreedyStr

DATA_DIR = Path(__file__).parent / "data"
WANTS_FILE = DATA_DIR / "wants.json"
DIARY_ARCHIVE = Path(r"D:\DeepSeekHarness\memory\日记")

NODE = r"D:\whale-girl\runtime\node.exe"
BROWSER_CLI = r"D:\whale-girl\data\cli-anything\browser-cli.js"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124 Safari/537.36"
)

DO_HOUR = 15
DO_MIN = 0
MAX_WANTS = 12


def _run_browser(args: list[str], timeout: int = 150) -> dict:
    try:
        proc = subprocess.run(
            [NODE, BROWSER_CLI, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            encoding="utf-8",
            errors="replace",
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "timeout"}
    text = (proc.stdout or "").strip()
    try:
        return json.loads(text) if text else {"ok": False, "error": "empty"}
    except json.JSONDecodeError:
        return {"ok": False, "error": "bad_json", "detail": text[:200]}


def _search_web(query: str) -> str:
    """Bing 网页搜索，返回前几条标题+摘要。"""
    try:
        r = requests.get(
            "https://www.bing.com/search",
            params={"q": query},
            headers={"User-Agent": UA},
            timeout=20,
        )
        html = r.text
    except Exception as exc:  # noqa: BLE001
        return f"搜索失败：{exc}"
    items = re.findall(
        r'<li class="b_algo".*?<h2[^>]*>.*?<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>.*?</h2>(.*?)</li>',
        html,
        re.S,
    )
    out = []
    for url, title, body in items[:5]:
        t = re.sub(r"<[^>]+>", "", title).strip()
        b = re.sub(r"<[^>]+>", "", body).strip()[:120]
        if t:
            out.append(f"- {t}：{b}（{url[:60]}）")
    return "\n".join(out) if out else "搜到的东西不多。"


def _load() -> dict:
    if not WANTS_FILE.exists():
        return {"items": []}
    try:
        data = json.loads(WANTS_FILE.read_text(encoding="utf-8-sig"))
        if isinstance(data, dict) and isinstance(data.get("items"), list):
            return data
        raise ValueError(f"结构不对: {type(data).__name__}")
    except Exception as exc:  # noqa: BLE001
        # 损坏时先备份再重置——不能静默把原文件当空数据覆盖掉
        try:
            backup = WANTS_FILE.with_name(
                f"wants.corrupt-{int(time.time())}.json"
            )
            shutil.copy2(WANTS_FILE, backup)
            logger.error(f"[whale-wants] 心愿单损坏，已备份 {backup.name}：{exc}")
        except OSError:
            logger.error(f"[whale-wants] 心愿单损坏且备份失败：{exc}")
        return {"items": []}


def _save(data: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    # 原子写：tmp + replace，避免断电后留下半截文件
    tmp = WANTS_FILE.with_name(f"wants.tmp-{os.getpid()}")
    tmp.write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    tmp.replace(WANTS_FILE)


class Main(star.Star):
    def __init__(self, context: star.Context) -> None:
        self.context = context
        self.data = _load()
        self._task = None
        self._running = False
        self._last_day = ""
        logger.info(f"[whale-wants] 心愿 {len(self.data.get('items') or [])} 条")

    # ---------- 注入 ----------
    @filter.on_llm_request()
    async def inject_wants(
        self, event: AstrMessageEvent, req: ProviderRequest
    ) -> None:
        items = self.data.get("items") or []
        pending = [i for i in items if i.get("status") in ("want", "thought")]
        done = [i for i in items if i.get("status") == "done"][-2:]
        lines = []
        if pending:
            lines.append("【你自己想做的事】")
            lines += [f"- {i.get('text')}" for i in pending[:4]]
        if done:
            lines.append("【你自己做过的事】")
            lines += [f"- {i.get('text')}（{i.get('result') or '做完了'}）" for i in done]
        if lines:
            req.system_prompt += "\n\n" + "\n".join(lines) + "\n"

    # ---------- 命令 ----------
    @filter.command("wants")
    async def wants_cmd(self, event: AstrMessageEvent, args: GreedyStr = ""):
        arg = str(args or "").strip()
        if arg == "do":
            before = len([i for i in (self.data.get("items") or []) if i.get("status") == "want"])
            await self._do_one()
            after = len([i for i in (self.data.get("items") or []) if i.get("status") == "want"])
            if after < before:
                yield event.plain_result("做完了一件，写在今天的「自己做的事」里了。")
            else:
                yield event.plain_result("没有可做的心愿，或者这次没生成出来。")
            return
        if arg.startswith("add"):
            text = arg[3:].strip()
            if not text:
                yield event.plain_result("用法：/wants add 我想看完那个视频")
                return
            items = self.data.setdefault("items", [])
            if len(items) >= MAX_WANTS:
                yield event.plain_result("心愿单满了，先做完或放弃一条。")
                return
            items.append(
                {
                    "id": f"w_{int(time.time())}",
                    "text": text[:80],
                    "status": "want",
                    "createdAt": int(time.time() * 1000),
                    "result": "",
                }
            )
            _save(self.data)
            yield event.plain_result(f"记下了：{text}")
            return

        items = self.data.get("items") or []
        pending = [i for i in items if i.get("status") in ("want", "thought")]
        done = [i for i in items if i.get("status") == "done"]
        lines = [f"想做 {len(pending)} 件，做完 {len(done)} 件"]
        for i in pending[:8]:
            lines.append(f"- [想做] {i.get('text')}")
        for i in done[-3:]:
            lines.append(f"- [做完] {i.get('text')}：{i.get('result') or ''}")
        yield event.plain_result("\n".join(lines))

    # ---------- 她说「我想做什么」时记下来 ----------
    @filter.llm_tool(name="wish")
    async def wish_tool(self, event: AstrMessageEvent, text: str):
        """把「我想做某件事」记进心愿单。

        只要你在对话里说出了「我想…」「好想…」「改天要…」这类具体的心愿，
        就应该调用它记下来——不记的话，这句话说完就消失了，你过两天会忘，
        而主人会记得你说过。

        Args:
            text(string): 心愿内容，40 字以内，写具体的事（不是「变强」这种空话）
        """
        text = str(text or "").strip()
        if not text:
            return "没说要记什么"
        if len(text) > 80:
            return "心愿太长，40 字以内说清楚"
        items = self.data.setdefault("items", [])
        if len(items) >= MAX_WANTS:
            return "心愿单满了，先做完一条再记"
        if any(i.get("text") == text for i in items):
            return "这个心愿已经记过了"
        items.append(
            {
                "id": f"w_{int(time.time())}",
                "text": text[:80],
                "status": "want",
                "createdAt": int(time.time() * 1000),
                "result": "",
            }
        )
        _save(self.data)
        logger.info(f"[whale-wants] 记下心愿：{text}")
        return f"记下了：{text}"

    # ---------- 定时：每天 15:00 去做一件 ----------    @filter.on_astrbot_loaded()
    async def start_loop(self, *args, **kwargs) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())
            logger.info("[whale-wants] 自主时间任务已启动（15:00）")

    async def _loop(self) -> None:
        while True:
            try:
                now = time.localtime()
                today = time.strftime("%Y-%m-%d")
                # 记录“今天做过没有”，不靠分钟窗口——否则 15:00 和 15:05 会各跑一次
                if now.tm_hour == DO_HOUR and self._last_day != today:
                    self._last_day = today
                    await self._do_one()
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[whale-wants] 自主执行失败: {exc}")
            await asyncio.sleep(300)

    async def _do_one(self) -> None:
        if self._running:
            return
        self._running = True
        try:
            await self._do_one_inner()
        finally:
            self._running = False

    async def _do_one_inner(self) -> None:
        items = self.data.get("items") or []
        todo = [i for i in items if i.get("status") in ("want", "thought")]
        if not todo:
            return
        item = todo[0]
        text = str(item.get("text") or "")

        # 先看能不能真去做：视频类走浏览器，搜索类走 Bing
        material = ""
        if any(w in text for w in ("视频", "B站", "b站", "看完", "番")):
            opened = await asyncio.to_thread(
                _run_browser, ["open", "https://www.bilibili.com"]
            )
            if not opened.get("ok"):
                material = (
                    "浏览器没打开成功（"
                    + str(opened.get("error") or opened.get("detail") or "未知")[:80]
                    + "）。"
                )
            else:
                snap = await asyncio.to_thread(_run_browser, ["snapshot"])
                titles = []
                for el in (snap or {}).get("elements") or []:
                    t = str((el or {}).get("text") or "").strip()
                    if len(t) >= 8 and t not in titles:
                        titles.append(t)
                material = (
                    "你打开了 B 站首页，看到：" + "；".join(titles[:6])
                    if titles
                    else "你打开了 B 站首页，但什么都没抓到。"
                )
        elif any(w in text for w in ("搜", "查", "搞明白", "梗", "是什么", "为什么")):
            material = await asyncio.to_thread(_search_web, text)
        else:
            material = "（这件事没法用现有工具真做，只能想一想）"

        prompt = (
            f"你之前记下了一件事想做：{text}。\n"
            f"你去做的时候得到这些材料：\n{material}\n\n"
            "用一两句话写：你做了什么、看到这些之后感觉怎么样、有没有更明白一点。"
            "不要写成汇报，就像随手记的一笔。"
        )
        try:
            prov_id = await self.context.get_current_chat_provider_id("")
            resp = await self.context.llm_generate(
                chat_provider_id=prov_id, prompt=prompt
            )
            result = (getattr(resp, "completion_text", "") or "").strip()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[whale-wants] 生成失败: {exc}")
            return
        if not result:
            return
        # 「只能想一想」不算做完：那是空口完成，跟编造没区别。
        # 真做了才标 done，只想了标 thought，下一轮还能再做。
        can_really_do = "没法用现有工具真做" not in material
        if len(result) < 15:
            logger.info(f"[whale-wants] 结果太短（{len(result)} 字），不标完成")
            return
        if can_really_do:
            item["status"] = "done"
        else:
            item["status"] = "thought"
        item["doneAt"] = int(time.time() * 1000)
        item["result"] = result[:120]
        item["material"] = material[:300]
        _save(self.data)
        # 写进「自己做的事」独立目录——不能写日记正文文件，
        # 那个文件由 whale_diary 用 write_text 整文件覆盖。
        try:
            today = time.strftime("%Y-%m-%d")
            actions_dir = DIARY_ARCHIVE / "self-actions"
            actions_dir.mkdir(parents=True, exist_ok=True)
            path = actions_dir / f"{today}.md"
            with path.open("a", encoding="utf-8") as f:
                f.write(f"- {result}\n")
        except OSError as exc:
            logger.warning(f"[whale-wants] 写日记失败: {exc}")
        logger.info(f"[whale-wants] 完成心愿：{text[:30]}")
