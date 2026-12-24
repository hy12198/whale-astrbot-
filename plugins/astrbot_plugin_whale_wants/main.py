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


def _is_group_event(event) -> bool:
    """C-64：心愿只给主人私聊，群聊不改自主上下文、不注入。"""
    try:
        return "GroupMessage" in str(event.unified_msg_origin or "")
    except Exception:  # noqa: BLE001
        return False


def _result_looks_failed(text: str) -> bool:
    return any(w in str(text or "") for w in RESULT_FAIL_MARKERS)


def _is_bili_video_wish(text: str) -> bool:
    """具体 B站/视频心愿不再走“打开首页→标题”的老路。"""
    s = str(text or "")
    if "首页" in s:
        return False
    return any(w in s for w in ("视频", "B站", "b站", "看完", "番"))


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


def _append_self_action(result: str) -> None:
    """写进「自己做的事」独立目录；不写 diary 正文文件。"""
    try:
        today = time.strftime("%Y-%m-%d")
        actions_dir = DIARY_ARCHIVE / "self-actions"
        actions_dir.mkdir(parents=True, exist_ok=True)
        path = actions_dir / f"{today}.md"
        with path.open("a", encoding="utf-8") as f:
            f.write(f"- {result}\n")
    except OSError as exc:
        logger.warning(f"[whale-wants] 写日记失败: {exc}")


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
        if _is_master(event) and not _is_group_event(event):
            self._last_master_event = event

    # ---------- 注入 ----------
    @filter.on_llm_request()
    async def inject_wants(
        self, event: AstrMessageEvent, req: ProviderRequest
    ) -> None:
        if not _is_master(event) or _is_group_event(event):
            return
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
        # C-52：心愿清单与 /wants do 只对主人开放（陌生人不能替她做决定）；C-64 排群聊
        if not _is_master(event) or _is_group_event(event):
            yield event.plain_result("这个只对主人开放。")
            return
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
        pending = [
            i for i in items if i.get("status") in ("want", "tool_need", "thought")
        ]
        blocked = [i for i in items if i.get("status") == "blocked"]
        done = [i for i in items if i.get("status") == "done"]
        labels = {"want": "想做", "tool_need": "缺工具", "thought": "只想过"}
        lines = [
            f"想做 {len(pending)} 件，做完 {len(done)} 件"
            + (f"，阻塞 {len(blocked)} 件" if blocked else "")
        ]
        for i in pending[:8]:
            label = labels.get(str(i.get("status")), "想做")
            lines.append(f"- [{label}] {i.get('text')}")
        for i in blocked[:3]:
            lines.append(
                f"- [阻塞] {i.get('text')}：{i.get('blockedReason') or i.get('result') or ''}"
            )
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
        self._remember_master(event)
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

    async def _material_for(self, text: str) -> tuple[str, str, bool, str]:
        """Try a wish with current tools.

        Returns (kind, material, actually_done, why_not).  A missing-tool wish
        is returned as kind="tool_gap" for the autonomous tool loop, not as a
        fake done.
        """
        has_video = any(w in text for w in ("视频", "B站", "b站", "看完", "番"))
        has_search = any(
            w in text for w in ("搜", "查", "搞明白", "梗", "是什么", "为什么")
        )
        # If both are present, search first: the old code always opened the
        # Bilibili homepage and then marked "看完某视频" as done.
        if has_search:
            material = await asyncio.to_thread(_search_web, text)
            ok = (
                bool(material)
                and not material.startswith("搜索失败")
                and material.strip() != "搜到的东西不多。"
            )
            return "search", material, ok, "" if ok else "搜索没拿到内容"
        if has_video:
            opened = await asyncio.to_thread(
                _run_browser, ["open", "https://www.bilibili.com"]
            )
            if not opened.get("ok"):
                material = (
                    "浏览器没打开成功（"
                    + str(opened.get("error") or opened.get("detail") or "未知")[:80]
                    + "）。"
                )
                return "video", material, False, "浏览器没打开成功"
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
            # Only a wish explicitly about the homepage is satisfied here.
            # "看完/找到某条视频" 不能因为抓到首页就标 done。
            ok = ("首页" in text) and bool(titles)
            return (
                "video",
                material,
                ok,
                "" if ok else "只打开了 B 站首页，没定位到要看的视频",
            )
        return "tool_gap", "（这件事没法用现有工具真做，只能想一想）", False, ""

    def _tool_need_error(self, item: dict, reason: str) -> None:
        """Record a failed autonomous attempt; do not pretend success."""
        attempts = int(item.get("attempts") or 0) + 1
        item["attempts"] = attempts
        item["lastError"] = str(reason or "未知错误")[:300]
        item["lastTriedAt"] = int(time.time() * 1000)
        if attempts >= 3:
            item["status"] = "blocked"
            item["blockedReason"] = item["lastError"]
        _save(self.data)

    async def _do_tool_need(self, item: dict, event=None) -> None:
        """Let the main agent try to close a missing-tool wish.

        The normal wish runner is a plain llm_generate; it cannot call tools.
        This uses AstrBot's tool loop with a fresh programmatic event whose
        source is the last master message, so make_tool still passes its
        master check.  No new permission path is created.
        """
        event = event or self._last_master_event
        if event is None:
            item["lastError"] = "还没有主人会话的权限上下文，等主人下次说话"
            item["lastTriedAt"] = int(time.time() * 1000)
            _save(self.data)
            return
        if not _is_master(event):
            item["status"] = "blocked"
            item["blockedReason"] = "当前会话不是主人，不能自动造工具"
            _save(self.data)
            return
        umo = str(getattr(event, "unified_msg_origin", "") or "")
        platform = getattr(event, "platform_meta", None) or getattr(
            event, "platform", None
        )
        if not umo or platform is None:
            self._tool_need_error(item, "缺少会话/平台信息，造不了工具")
            return

        try:
            from astrbot.core.agent.tool import ToolSet
            from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent
            from astrbot.core.platform.message_session import MessageSession
        except Exception as exc:  # noqa: BLE001
            self._tool_need_error(item, f"工具循环接口不可用: {exc}")
            return

        text = str(item.get("text") or "")
        try:
            wake = AgentWakeupEvent(
                context=self.context,
                session=MessageSession.from_str(umo),
                platform_meta=platform,
                prompt=f"自主处理工具缺口：{text}",
                source="plugin",
                source_id="astrbot_plugin_whale_wants",
                source_event=event,
                role="admin",
            )
        except Exception as exc:  # noqa: BLE001
            self._tool_need_error(item, f"构造自主会话失败: {exc}")
            return

        names = {"list_tools", "make_tool", "use_tool", "drop_tool"}
        try:
            toolset = ToolSet()
            for tool in self.context.get_llm_tool_manager().get_registered_tools():
                if getattr(tool, "name", "") in names:
                    toolset.add_tool(tool)
        except Exception as exc:  # noqa: BLE001
            self._tool_need_error(item, f"读取工具箱失败: {exc}")
            return
        if toolset.empty():
            self._tool_need_error(item, "工具箱接口里没有 make_tool/list_tools")
            return

        try:
            prov_id = await self.context.get_current_chat_provider_id(umo)
        except Exception as exc:  # noqa: BLE001
            self._tool_need_error(item, f"拿不到当前模型: {exc}")
            return

        before = _tool_snapshot()
        prior = str(item.get("material") or item.get("lastError") or "")
        prompt = (
            f"这是你自己记下、后来卡在工具上的心愿：{text}\n"
            f"上次没做成的材料：{prior[:300] or '（没有）'}\n\n"
            "请处理这个工具缺口。先 list_tools 看看有没有现成工具；"
            "只有确实没有现成工具时才 make_tool。"
            "如果能造，就把工具造出来、自测并在最后说清工具名和用法；"
            "如果这件事其实只能想一想、需要主人或现实体验，就不要造工具。"
        )
        system_prompt = (
            "你就是鲸鲸。你在处理自己的心愿，不是主人派的任务；不需要再请示主人，"
            "主人已经允许你自己造工具。\n"
            "工具箱只够做小事：Python 参数化函数，30 秒内跑完，不能起子进程，"
            "不能读系统敏感文件。\n"
            "如果适合造工具，就 make_tool 并自测；如果实在不适合，不要硬造，"
            "最后以「不能工具化：」开头说明原因。\n"
            "不要改别的工具，不要动人格、主人、安全边界。"
        )
        try:
            from astrbot.core.agent.hooks import BaseAgentRunHooks

            class _ToolRecorder(BaseAgentRunHooks):
                def __init__(self) -> None:
                    self.calls: list[dict] = []

                async def on_tool_end(
                    self, run_context, tool, tool_args, tool_result
                ) -> None:
                    self.calls.append(
                        {
                            "name": str(getattr(tool, "name", "")),
                            "args": json.dumps(
                                tool_args or {}, ensure_ascii=False
                            )[:200],
                        }
                    )

            hooks = _ToolRecorder()
        except Exception:  # noqa: BLE001
            hooks = None

        try:
            resp = await self.context.tool_loop_agent(
                event=wake,
                chat_provider_id=prov_id,
                prompt=prompt,
                system_prompt=system_prompt,
                tools=toolset,
                max_steps=8,
                tool_call_timeout=120,
                agent_hooks=hooks,
                stream=False,
            )
        except Exception as exc:  # noqa: BLE001
            self._tool_need_error(item, f"工具循环失败: {exc}")
            return

        final = (getattr(resp, "completion_text", "") or "").strip()
        after = _tool_snapshot()
        created = sorted(set(after) - set(before))
        changed = sorted(
            name
            for name in set(after) & set(before)
            if after[name] != before[name]
        )
        if hooks is not None and hooks.calls:
            item["toolCalls"] = hooks.calls[:20]

        if created or changed:
            tool_names = created or changed
            item["status"] = "done"
            item["tool"] = (
                tool_names[0] if len(tool_names) == 1 else ",".join(tool_names)
            )
            item["result"] = (
                final or f"我为这件事造/修了工具：{', '.join(tool_names)}"
            )[:300]
            item["doneAt"] = int(time.time() * 1000)
            item["material"] = str(item.get("material") or "")[:300]
            item.pop("blockedReason", None)
            _save(self.data)
            _append_self_action(
                f"为心愿「{text[:30]}」造/修了工具 {', '.join(tool_names)}"
                + (f"：{final[:80]}" if final else "")
            )
            logger.info(f"[whale-wants] 工具缺口完成：{text[:30]} -> {tool_names}")
            return

        if final.startswith("不能工具化") or "不能工具化：" in final[:80]:
            item["status"] = "thought"
            item["result"] = final[:300]
            item["lastTriedAt"] = int(time.time() * 1000)
            _save(self.data)
            logger.info(f"[whale-wants] 判定不能工具化：{text[:30]}")
            return

        item["status"] = "blocked"
        item["blockedReason"] = (final or "工具没造出来，但模型没有说明原因")[:300]
        item["result"] = final[:300]
        item["lastTriedAt"] = int(time.time() * 1000)
        item["attempts"] = int(item.get("attempts") or 0) + 1
        _save(self.data)
        logger.info(f"[whale-wants] 工具缺口没做成，标 blocked：{text[:30]}")

    def _defer_bili_item(self, item: dict, reason: str) -> None:
        """把暂时没做完的 B站 心愿留成 want，放到队尾，别把其他心愿饿死。"""
        item["status"] = "want"
        item["lastError"] = str(reason or "B站这一步还没完成")[:300]
        item["lastTriedAt"] = int(time.time() * 1000)
        items = self.data.get("items") or []
        if item in items:
            items.remove(item)
            items.append(item)
        elif isinstance(item.get("id"), str):
            for idx, it in enumerate(items):
                if isinstance(it, dict) and it.get("id") == item.get("id"):
                    items.append(items.pop(idx))
                    break
        _save(self.data)

    async def _do_bili_wish(self, item: dict, event=None) -> None:
        """用主 agent 的工具循环真的去看 B站 视频；没看完不标 done。"""
        event = event or self._last_master_event
        if event is None:
            self._defer_bili_item(item, "还没有主人会话上下文；等主人说话后再用 B站工具")
            return
        if not _is_master(event):
            item["status"] = "blocked"
            item["blockedReason"] = "当前会话不是主人，不能自动用 B站工具"
            _save(self.data)
            return
        if _is_group_event(event):
            self._defer_bili_item(item, "当前不是主人私聊，不能自动用 B站工具")
            return
        umo = str(getattr(event, "unified_msg_origin", "") or "")
        platform = getattr(event, "platform_meta", None) or getattr(event, "platform", None)
        if not umo or platform is None:
            self._defer_bili_item(item, "缺少会话/平台信息，不能调用 B站工具")
            return
        try:
            from astrbot.core.agent.tool import ToolSet
            from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent
            from astrbot.core.platform.message_session import MessageSession
        except Exception as exc:  # noqa: BLE001
            self._defer_bili_item(item, f"工具循环接口不可用: {exc}")
            return
        text = str(item.get("text") or "")
        try:
            wake = AgentWakeupEvent(
                context=self.context,
                session=MessageSession.from_str(umo),
                platform_meta=platform,
                prompt=f"自己去 B站 看视频：{text}",
                source="plugin",
                source_id="astrbot_plugin_whale_wants",
                source_event=event,
                role="admin",
            )
        except Exception as exc:  # noqa: BLE001
            self._defer_bili_item(item, f"构造自主会话失败: {exc}")
            return
        allowed = {
            "bili_search", "bili_feed", "bili_cover", "bili_peek", "bili_video",
            "bili_note", "bili_request_quota",
        }
        try:
            toolset = ToolSet()
            for tool in self.context.get_llm_tool_manager().get_registered_tools():
                if getattr(tool, "name", "") in allowed:
                    toolset.add_tool(tool)
        except Exception as exc:  # noqa: BLE001
            self._defer_bili_item(item, f"读取 B站工具失败: {exc}")
            return
        if toolset.empty():
            self._defer_bili_item(item, "没有注册 B站工具（bili_browse 插件未加载？）")
            return
        try:
            prov_id = await self.context.get_current_chat_provider_id(umo)
        except Exception as exc:  # noqa: BLE001
            self._defer_bili_item(item, f"拿不到当前模型: {exc}")
            return

        calls: list[dict] = []
        try:
            from astrbot.core.agent.hooks import BaseAgentRunHooks

            class _ToolRecorder(BaseAgentRunHooks):
                async def on_tool_end(self, run_context, tool, tool_args, tool_result) -> None:
                    calls.append(
                        {
                            "name": str(getattr(tool, "name", "")),
                            "result": str(tool_result or "")[:3000],
                        }
                    )

            hooks = _ToolRecorder()
        except Exception:  # noqa: BLE001
            hooks = None

        prompt = (
            f"这是你自己记下想做的 B站 事：{text}\n"
            "这是你自己的时间，不是主人派的任务。请真的去看：\n"
            "1) 先用 bili_search 或 bili_feed 找到最贴近的视频，不要只打开首页就停。\n"
            "2) 用 bili_peek 打开，再用 bili_video 读字幕/ASR/评论/关键帧；"
            "需要时用 offset 分页读完。\n"
            "3) 如果转写还没跑完，如实记下待续（bili_note），别假装看过；"
            "如果今天额度满了，用 bili_request_quota 申请，不能自己突破。\n"
            "4) 最后用一两句话说明：你找到哪条、实际读到了什么、有没有看完/为什么没看完。"
        )
        system_prompt = (
            "你就是鲸鲸。现在是你自己的时间，你决定去做一件自己记下的 B站 事。\n"
            "不要给主人发消息，也不要假装看了没看过的内容；工具没读到的就老实说没读到。\n"
            "B站工具的红线、每日额度和主人门禁继续有效，不要绕过。"
        )
        try:
            resp = await self.context.tool_loop_agent(
                event=wake,
                chat_provider_id=prov_id,
                prompt=prompt,
                system_prompt=system_prompt,
                tools=toolset,
                max_steps=10,
                tool_call_timeout=120,
                agent_hooks=hooks,
                stream=False,
            )
        except Exception as exc:  # noqa: BLE001
            self._defer_bili_item(item, f"B站工具循环失败: {exc}")
            return

        final = (getattr(resp, "completion_text", "") or "").strip()
        if calls:
            item["toolCalls"] = [
                {"name": c["name"], "result": c["result"][:200]} for c in calls[:20]
            ]
        deep_ok = any(
            c.get("name") == "bili_video" and "深读状态：已拿到正文" in str(c.get("result") or "")
            for c in calls
        )
        if deep_ok:
            item["status"] = "done"
            item["result"] = (final or "看完了一条 B站 视频并读了正文，做了笔记。")[:300]
            item["material"] = (final or "")[:300]
            item["doneAt"] = int(time.time() * 1000)
            item.pop("blockedReason", None)
            _save(self.data)
            _append_self_action(f"B站心愿「{text[:30]}」: {final[:100]}")
            logger.info(f"[whale-wants] B站心愿完成：{text[:30]} -> {item.get('result')[:40]}")
            return
        pending_transcript = any(
            c.get("name") == "bili_video" and "深读状态：还没拿到正文" in str(c.get("result") or "")
            for c in calls
        )
        if pending_transcript:
            self._defer_bili_item(item, "视频正文/转写还没拿到；先记作待续")
            return
        item["attempts"] = int(item.get("attempts") or 0) + 1
        if item["attempts"] >= 3:
            item["status"] = "blocked"
            item["blockedReason"] = (final or "试了几次还没找到能读的 B站视频")[:300]
            item["lastTriedAt"] = int(time.time() * 1000)
            _save(self.data)
        else:
            self._defer_bili_item(item, final or "还没找到能读的 B站视频")

    async def _do_one_inner(self) -> None:
        items = self.data.get("items") or []
        tool_todo = [i for i in items if i.get("status") == "tool_need"]

        # Tool gaps can only be built with a master identity.  If we have one,
        # handle the gap before ordinary wishes; if not, leave it pending and
        # let ordinary wishes continue instead of blocking the whole list.
        if tool_todo and self._last_master_event is not None:
            await self._do_tool_need(tool_todo[0], event=self._last_master_event)
            return

        todo = [i for i in items if i.get("status") == "want"]
        if not todo:
            if tool_todo:
                logger.info("[whale-wants] 工具缺口等待主人会话，本轮先不处理")
                return
            # 心愿单空了就自己长一个——不然「自主」只能等主人说「我想…」，永远停摆
            seeded = await self._generate_wish()
            if seeded:
                todo = [seeded]
        if not todo:
            return
        item = todo[0]
        text = str(item.get("text") or "")

        if _is_bili_video_wish(text):
            await self._do_bili_wish(item, self._last_master_event)
            return

        kind, material, ok, why_not = await self._material_for(text)
        if kind == "tool_gap":
            item["status"] = "tool_need"
            item["toolNeedAt"] = int(time.time() * 1000)
            item["material"] = material[:300]
            item.pop("blockedReason", None)
            _save(self.data)
            logger.info(f"[whale-wants] 需要工具，转 tool_need：{text[:30]}")
            if self._last_master_event is not None:
                await self._do_tool_need(item, event=self._last_master_event)
            return
        if not ok:
            item["status"] = "blocked"
            item["blockedReason"] = why_not or "这次没做成"
            item["result"] = ""
            item["material"] = material[:300]
            item["blockedAt"] = int(time.time() * 1000)
            _save(self.data)
            logger.info(
                f"[whale-wants] 没做成，不标 done：{text[:30]} | {why_not}"
            )
            return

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
        if len(result) < 15:
            logger.info(f"[whale-wants] 结果太短（{len(result)} 字），不标完成")
            return
        # Even when the material came back, the model's own summary may say it
        # still did not find/understand it.  Do not call that done.
        if _result_looks_failed(result):
            item["status"] = "blocked"
            item["blockedReason"] = "结果里承认没做成/没达到；不标 done"
            item["result"] = result[:300]
            item["material"] = material[:300]
            item["blockedAt"] = int(time.time() * 1000)
            _save(self.data)
            logger.info(f"[whale-wants] 结果承认没做成，不标 done：{text[:30]}")
            return
        item["status"] = "done"
        item["doneAt"] = int(time.time() * 1000)
        item["result"] = result[:120]
        item["material"] = material[:300]
        _save(self.data)
        _append_self_action(result)
        logger.info(f"[whale-wants] 完成心愿：{text[:30]}")
