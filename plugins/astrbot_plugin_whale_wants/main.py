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
import sqlite3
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
DIARY_DB = Path(
    r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_whale_diary\data\memory.db"
)
TOOLBOX_DIR = Path(
    r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_whale_toolbox\data\toolbox"
)
MASTER_WXID = "wxid_c5jpthmgpy6222"

# 运行时走新家（旧家退役中，别再指回去）
NODE = r"D:\whale-astrbot\runtime\node.exe"
BROWSER_CLI = r"D:\whale-astrbot\runtime\cli-anything\browser-cli.js"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124 Safari/537.36"
)

DO_HOUR = 15
DO_MIN = 0
MAX_WANTS = 12

# 结果里出现这些词，说明这次没做成；宁可标 blocked，也不能写成 done。
# 注意：不要用单独的「没」，否则「没被带跑」这种也会误伤。
RESULT_FAIL_MARKERS = (
    "没找到",
    "没看着",
    "没看完",
    "没看成",
    "没看到",
    "没练成",
    "没学会",
    "没查到",
    "没搜到",
    "没拿到",
    "没做成",
    "没成功",
    "没完成",
    "还没看",
    "还没弄明白",
    "没太弄明白",
    "没弄明白",
    "没太明白",
    "没完全",
)


def _is_master(event) -> bool:
    try:
        return str(event.get_sender_id() or "") == MASTER_WXID
    except Exception:  # noqa: BLE001
        return False


def _result_looks_failed(text: str) -> bool:
    return any(w in str(text or "") for w in RESULT_FAIL_MARKERS)


def _tool_snapshot() -> dict[str, int]:
    """Return tool name -> tool.json mtime for tools she has made."""
    out: dict[str, int] = {}
    try:
        if not TOOLBOX_DIR.exists():
            return out
        for d in TOOLBOX_DIR.iterdir():
            if not d.is_dir():
                continue
            f = d / "tool.json"
            if not f.exists():
                continue
            try:
                out[d.name] = f.stat().st_mtime_ns
            except OSError:
                continue
    except OSError:
        pass
    return out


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
        self._last_master_event = None
        logger.info(f"[whale-wants] 心愿 {len(self.data.get('items') or [])} 条")

    def _remember_master(self, event) -> None:
        """Keep the latest master event so autonomy keeps identity/approval."""
        if _is_master(event):
            self._last_master_event = event

    # ---------- 注入 ----------
    @filter.on_llm_request()
    async def inject_wants(
        self, event: AstrMessageEvent, req: ProviderRequest
    ) -> None:
        self._remember_master(event)
        items = self.data.get("items") or []
        pending = [
            i for i in items if i.get("status") in ("want", "tool_need", "thought")
        ]
        done = [i for i in items if i.get("status") == "done"][-2:]
        labels = {"want": "想做", "tool_need": "缺工具", "thought": "只想过"}
        lines = []
        if pending:
            lines.append("【你自己想做的事】")
            lines += [
                f"- [{labels.get(str(i.get('status')), '想做')}] {i.get('text')}"
                for i in pending[:4]
            ]
            if any(i.get("status") == "tool_need" for i in pending):
                lines.append(
                    "（标了[缺工具]的：先 list_tools 看有没有现成的；没有就 make_tool，"
                    "不要只停在想一想。）"
                )
        if done:
            lines.append("【你自己做过的事】")
            lines += [f"- {i.get('text')}（{i.get('result') or '做完了'}）" for i in done]
        if lines:
            req.system_prompt += "\n\n" + "\n".join(lines) + "\n"

    # ---------- 命令 ----------
    @filter.command("wants")
    async def wants_cmd(self, event: AstrMessageEvent, args: GreedyStr = ""):
        raw = str(getattr(event, "message_str", "") or "").strip()
        words = raw.split()
        if words and words[0].lstrip("/").startswith("wants"):
            arg = " ".join(words[1:]).strip()
        else:
            arg = str(args or "").strip()
        self._remember_master(event)
        if arg == "seed":
            item = await self._generate_wish()
            if item:
                yield event.plain_result(f"自己长出一个心愿：{item.get('text')}")
            else:
                yield event.plain_result("这次没长出来（最近没有日记素材，或者生成的不合适）。")
            return
        if arg == "do":
            before = len(
                [
                    i
                    for i in (self.data.get("items") or [])
                    if i.get("status") in ("want", "tool_need")
                ]
            )
            await self._do_one()
            after = len(
                [
                    i
                    for i in (self.data.get("items") or [])
                    if i.get("status") in ("want", "tool_need")
                ]
            )
            if after < before:
                yield event.plain_result(
                    "处理了一件（做成了、造了工具，或者明确标成阻塞）。看 /wants。"
                )
            else:
                yield event.plain_result("没有可做的心愿，或者这次没生成出来。")
            return
        if arg == "tool" or arg.startswith("tool "):
            if not _is_master(event):
                yield event.plain_result("这个命令只对主人开放。")
                return
            target = arg[4:].strip()
            items = self.data.setdefault("items", [])
            item = None
            if target:
                item = next((i for i in items if str(i.get("id")) == target), None)
            else:
                thoughts = [i for i in items if i.get("status") == "thought"]
                item = thoughts[-1] if thoughts else None
            if not item:
                yield event.plain_result(
                    "没找到这条心愿。用法：/wants tool w_数字（不带编号则找最近一条 thought）"
                )
                return
            if item.get("status") == "done":
                yield event.plain_result("这条已经是 done 了，不用再做。")
                return
            item["status"] = "tool_need"
            item["toolNeedAt"] = int(time.time() * 1000)
            item.pop("blockedReason", None)
            _save(self.data)
            await self._do_tool_need(item, event=event)
            status = str(item.get("status") or "")
            if status == "done":
                yield event.plain_result(
                    f"工具缺口处理完了：{item.get('tool') or '已造工具'}"
                    f"（{item.get('result') or '已自测'}）"
                )
            elif status == "thought":
                yield event.plain_result(
                    f"她判断这件事不能工具化，留作想想：{item.get('result') or ''}"
                )
            elif status == "blocked":
                yield event.plain_result(
                    f"这次没做成，标成 blocked：{item.get('blockedReason') or item.get('result') or ''}"
                )
            else:
                yield event.plain_result(
                    f"这次没做出来：{item.get('lastError') or '没有拿到结果'}"
                )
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

    # ---------- 定时：每天 15:00 去做一件 ----------
    @filter.on_astrbot_loaded()
    async def start_loop(self, *args, **kwargs) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())
            logger.info("[whale-wants] 自主时间任务已启动（15:00）")

    async def _loop(self) -> None:
        while True:
            try:
                now = time.localtime()
                today = time.strftime("%Y-%m-%d")
                # 「今天做过没有」写进 wants.json（以前放内存 _last_day，
                # AstrBot 每次重启都会在 15 点重跑一次）
                if now.tm_hour == DO_HOUR and self.data.get("lastDoDay") != today:
                    self.data["lastDoDay"] = today
                    _save(self.data)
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

    async def _generate_wish(self) -> dict | None:
        """心愿单空了，就从最近两天的日记里长出一件「想搞明白/想试试」的小事。"""
        material = ""
        try:
            con = sqlite3.connect(DIARY_DB)
            rows = con.execute(
                "SELECT day, text FROM diary_entries ORDER BY day DESC LIMIT 2"
            ).fetchall()
            con.close()
            material = "\n".join(f"- {d}：{str(t)[:180]}" for d, t in rows)
        except Exception:  # noqa: BLE001
            pass
        if not material:
            try:
                for p in sorted(
                    DIARY_ARCHIVE.glob("self-actions/*.md"), reverse=True
                )[:2]:
                    material += p.read_text(encoding="utf-8", errors="replace")[:300]
            except Exception:  # noqa: BLE001
                pass
        if not material:
            return None
        prompt = (
            "你就是鲸鲸。下面是最近两天的日记。\n"
            f"{material}\n\n"
            "从里面挑一件你还没弄明白、或还想试试的小事，写成一句 40 字以内的"
            "「我想搞明白…」或「我想试试…」。要求：具体、能在网上查一查或看视频就能做；"
            "不要写抽象目标。只输出这一句，不要解释。"
        )
        try:
            prov_id = await self.context.get_current_chat_provider_id("")
            resp = await self.context.llm_generate(
                chat_provider_id=prov_id, prompt=prompt
            )
            text = (getattr(resp, "completion_text", "") or "").strip().strip("「」\"'")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[whale-wants] 生心愿失败: {exc}")
            return None
        if len(text) < 6 or len(text) > 60:
            return None
        items = self.data.setdefault("items", [])
        if any(i.get("text") == text for i in items):
            return None
        item = {
            "id": f"w_{int(time.time())}",
            "text": text[:80],
            "status": "want",
            "createdAt": int(time.time() * 1000),
            "result": "",
            "selfSeeded": True,
        }
        items.append(item)
        _save(self.data)
        logger.info(f"[whale-wants] 自己长出一个心愿：{text}")
        return item

    async def _do_one_inner(self) -> None:
        items = self.data.get("items") or []
        # 只挑「真能去做」的 want；thought 是「想了但现有工具做不了」，
        # 反复重想没有意义，别再占位。
        todo = [i for i in items if i.get("status") == "want"]
        if not todo:
            # 心愿单空了就自己长一个——不然「自主」只能等主人说「我想…」，永远停摆
            seeded = await self._generate_wish()
            if seeded:
                todo = [seeded]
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
