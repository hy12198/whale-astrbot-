"""能力中间层（capability-broker 的 Python 重写，去掉工单系统）。

保留：
  - 能力目录（读旧家 registry.json，20 条，作为“我会什么”）
  - 适配器（浏览器 / ffmpeg / 桌面 / 文件 / 记忆）
  - 权限闸：只读自动执行，写操作先记待确认，主人说“确认”才执行

去掉：
  - capability-requests 工单系统（DSH 对话本身就是实施通道）

执行器全部复用旧家资产（只读）：
  node.exe browser-cli.js / runtime/ffmpeg / desktop-control/desktop.py
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import urllib.parse
import re
import subprocess
import time
from pathlib import Path

from PIL import Image, ImageOps

from astrbot.api import logger, star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest

# 运行时从旧家复制到了新家（解耦）：node / browser-cli 不再依赖旧家目录
RUNTIME = Path(r"D:\whale-astrbot\runtime")
NODE = RUNTIME / "node.exe"
BROWSER_CLI = RUNTIME / "cli-anything" / "browser-cli.js"
FFMPEG = RUNTIME / "ffmpeg" / "bin" / "ffmpeg.exe"
DESKTOP = Path(r"D:\whale-astrbot\data\desktop-control\desktop.py")
# desktop.py 要 uiautomation + pywin32，AstrBot 的 venv 里没有这两个；
# 用新家自带的完整解释器（旧家 runtime 那个已退役，别再借）。
WHALE_PYTHON = Path(r"D:\whale-astrbot\python\python.exe")
REGISTRY = Path(r"D:\whale-astrbot\data\capabilities\registry.json")
# 记忆数据已复制到新家（解耦）
MEMORY_DIR = Path(r"D:\whale-astrbot\memory\chats")

MASTER_WXID = "wxid_c5jpthmgpy6222"
DATA_DIR = Path(__file__).parent / "data"
STATE_FILE = DATA_DIR / "state.json"
REMINDERS_FILE = Path(r"D:\whale-astrbot\reminders.json")


class _RemindersLock:
    """跨进程互斥（relay 8787 与 AstrBot 6185 两个进程都写 reminders.json）。"""

    def __enter__(self):
        import msvcrt
        import time as _t

        self._fh = open(REMINDERS_FILE.with_suffix(".lock"), "a+")
        for _ in range(100):
            try:
                msvcrt.locking(self._fh.fileno(), msvcrt.LK_NBLCK, 1)
                return self
            except OSError:
                _t.sleep(0.02)
        raise TimeoutError("reminders 文件锁超时")

    def __exit__(self, *_a):
        try:
            import msvcrt

            msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
        except Exception:
            pass
        try:
            self._fh.close()
        except Exception:
            pass
MEDIA_ROOT = Path(r"D:\whale-astrbot\data\media")
PENDING_TTL = 600  # 10 分钟

VISION_URL = "http://127.0.0.1:8787/api/vision"
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
MAX_IMAGE_BYTES = 12 * 1024 * 1024
DEFAULT_VISION_PROMPT = "请用中文简短描述这张图片的内容、情绪和适合聊天的场景。"

# 只留无歧义的确认词；“好的/可以/ok”这类日常用语太容易误触发
CONFIRM_WORDS = re.compile(r"^(确认|确定|执行|确认执行|干吧)$", re.I)


def _is_master(event: AstrMessageEvent) -> bool:
    try:
        uid = str(event.get_sender_id() or "")
    except Exception:  # noqa: BLE001
        return False
    return uid == MASTER_WXID


def _is_group_event(event) -> bool:
    """C-63：群聊里不注入提醒失败文本，也不执行待确认写操作。"""
    try:
        return "GroupMessage" in str(event.unified_msg_origin or "")
    except Exception:  # noqa: BLE001
        return False


# C-52：cap_file_read 的只读白名单。根目录之内也有密钥/配置，不能只看前缀。
# C-68（2026-12-23）：主人授权她使用项目内工具读取自己的插件数据；
# 只放开 AstrBot/data/plugins 子树，其他 AstrBot 路径（配置/DB/日志/运行态）继续拦截。
_READ_ROOTS = (
    Path(r"D:\whale-astrbot"),
    Path(r"D:\DeepSeekHarness\memory"),
)
_SECRET_NAMES = {
    ".api-key",
    ".glm-key",
    ".token",
    ".env",
    ".env.local",
    "cmd_config.json",
    "memory.db",
    "data_v4.db",
    "plugins.json",
    "credentials",
}
_SECRET_SUFFIXES = (".key", ".pem", ".pfx")
_BLOCKED_DIRS = {
    "astrbot",
    "venv",
    "python",
    "runtime",
    "backup",
    "state",
    "logs",
    ".git",
    "node_modules",
}


def _read_allowed(target: Path, roots=None) -> bool:
    """target 是否允许 cap_file_read 读（已 resolve）。"""
    roots = tuple(Path(r).resolve() for r in (roots or _READ_ROOTS))
    matched = None
    for root in roots:
        try:
            target.relative_to(root)
            matched = root
            break
        except ValueError:
            continue
    if matched is None:
        return False
    name = target.name.lower()
    if name in _SECRET_NAMES or name.startswith(".env") or name.endswith(_SECRET_SUFFIXES):
        return False
    rel = target.relative_to(matched)
    if matched == roots[0]:
        dirs = {p.lower() for p in rel.parts[:-1]}
        blocked = dirs & _BLOCKED_DIRS
        if blocked:
            parts = [p.lower() for p in rel.parts]
            plugin_data = (
                len(parts) >= 4
                and parts[0] == "astrbot"
                and parts[1] == "data"
                and parts[2] == "plugins"
            )
            # 只豁免项目自己的插件数据树里的 astrbot 目录名；
            # 其它禁区（logs/state/.git/runtime/venv 等）仍然拦截。
            if not (plugin_data and blocked == {"astrbot"}):
                return False
    return True


def _encode_local_image(target: Path) -> str:
    """把本地图片转成给 /api/vision 的 base64 JPEG（动图取第一帧，透明底垫白）。"""
    if target.stat().st_size > MAX_IMAGE_BYTES:
        raise ValueError("image_too_large")
    with Image.open(target) as im:
        if getattr(im, "n_frames", 1) > 1:
            im.seek(0)
        try:
            im = ImageOps.exif_transpose(im)
        except Exception:  # noqa: BLE001
            pass
        if im.mode in ("RGBA", "LA") or (
            im.mode == "P" and "transparency" in im.info
        ):
            rgba = im.convert("RGBA")
            bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            bg.alpha_composite(rgba)
            rgb = bg.convert("RGB")
        else:
            rgb = im.convert("RGB")
        rgb.thumbnail((1024, 1024))
        out = io.BytesIO()
        rgb.save(out, format="JPEG", quality=88, optimize=True)
    return base64.b64encode(out.getvalue()).decode("ascii")


def _describe_local_image(target: Path, prompt: str = "") -> str:
    """调本地 relay 的 /api/vision，把图片交给已配置的多模态 provider 描述。"""
    try:
        image_b64 = _encode_local_image(target)
    except ValueError as exc:
        if str(exc) == "image_too_large":
            return f"图片太大（>{MAX_IMAGE_BYTES // (1024 * 1024)}MB），先压缩再看。"
        return f"读不了这张图片：{exc}"
    except Exception as exc:  # noqa: BLE001
        return f"读不了这张图片：{type(exc).__name__}"
    try:
        import requests

        resp = requests.post(
            VISION_URL,
            json={
                "image": image_b64,
                "mime": "image/jpeg",
                "prompt": (prompt or "").strip() or DEFAULT_VISION_PROMPT,
            },
            timeout=100,
        )
        if resp.status_code != 200:
            return f"识图服务返回 HTTP {resp.status_code}（细节见 relay.log）。"
        data = resp.json()
        if data.get("reason") == "no_vision_provider":
            return "现在没有可用的视觉模型（relay 配置里没有支持 image 的 provider）。"
        text = str(data.get("text") or "").strip()
        return text[:2000] if text else "识图没有返回可用的描述。"
    except Exception as exc:  # noqa: BLE001
        return f"识图服务调用失败：{type(exc).__name__}。"


def _run(cmd: list[str], timeout: int = 120) -> dict:
    try:
        proc = subprocess.run(
            cmd,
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
        return {"ok": False, "error": "empty_output", "detail": (proc.stderr or "")[-300:]}
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {"ok": True, "text": text[:1500]}


def _brief(data: dict, limit: int = 1200) -> str:
    if not data.get("ok"):
        return f"失败：{data.get('error')} {str(data.get('detail') or '')[:200]}"
    parts = []
    for key in ("title", "url"):
        if data.get(key):
            parts.append(f"{key}：{data[key]}")
    text = str(data.get("text") or "").strip()
    if text:
        parts.append(text[:limit])
    return "\n".join(parts)[:limit] or "完成，但没有可读输出。"


class Main(star.Star):
    def __init__(self, context: star.Context) -> None:
        self.context = context
        self.pending: dict[str, dict] = {}
        try:
            self.registry = json.loads(REGISTRY.read_text(encoding="utf-8-sig"))
            caps = self.registry.get("capabilities") or []
        except Exception:  # noqa: BLE001
            caps = []
        self.caps = caps
        logger.info(f"[capability] 能力目录 {len(caps)} 条，待确认动作={bool(self.pending)}")

    # ---------------- 只读能力 ----------------

    @filter.llm_tool(name="cap_web_read")
    async def cap_web_read(self, event: AstrMessageEvent, url: str):
        """读取一个网页的正文和可点击元素（走浏览器 CDP，慢，偶尔 host_call_failed）。

        只是查资料、读正文时优先用 web_read（HTTP，快得多、还带表格）；
        这个工具只在需要「可点击元素/序号」时用。

        Args:
            url(string): 完整网址
        """
        if not _is_master(event):
            return "这个能力只对主人开放。"
        data = await asyncio.to_thread(_run, [str(NODE), str(BROWSER_CLI), "open", url])
        return _brief(data)

    @filter.llm_tool(name="cap_file_read")
    async def cap_file_read(self, event: AstrMessageEvent, path: str):
        """读取本地文本文件（只读，最多 4000 字）。

        Args:
            path(string): 文件绝对路径
        """
        if not _is_master(event):
            return "这个能力只对主人开放。"
        # 只读白名单：限制在项目/档案目录内，并挡掉密钥/配置/运行态目录
        # （防止被提示注入后读 .api-key、cmd_config.json 等；C-52）
        try:
            target = Path(path).resolve()
        except OSError:
            return "路径不合法。"
        if not _read_allowed(target):
            return "这个路径不在允许范围内（只读项目与档案目录，且不含密钥/配置/运行态）。"
        try:
            with target.open("r", encoding="utf-8-sig", errors="replace") as f:
                text = f.read(8000)
        except Exception as exc:  # noqa: BLE001
            return f"读不了：{exc}"
        return text[:4000]

    @filter.llm_tool(name="cap_image_view")
    async def cap_image_view(
        self, event: AstrMessageEvent, path: str, prompt: str = ""
    ):
        """看一张本地图片（本地识图，一次一张，只读）。

        把图片交给本机配置的视觉模型转成文字描述；常用于看自己的表情包、
        截图或项目里的图片。只读且仅主人私聊可用；不支持/超大的图会明确拒绝。

        Args:
            path(string): 图片绝对路径（png/jpg/jpeg/gif/webp/bmp）
            prompt(string): 可选；具体想问什么，不填则描述内容与情绪
        """
        if not _is_master(event):
            return "这个能力只对主人开放。"
        try:
            target = Path(path).resolve()
        except OSError:
            return "路径不合法。"
        if not _read_allowed(target):
            return "这个路径不在允许范围内（只读项目/档案中的图片，且不含密钥/配置/运行态）。"
        if target.suffix.lower() not in IMAGE_SUFFIXES:
            return f"这不是支持的图片格式（支持 {'、'.join(sorted(IMAGE_SUFFIXES))}）。"
        if not target.is_file():
            return "图片文件不存在。"
        if target.stat().st_size > MAX_IMAGE_BYTES:
            return f"图片太大（>{MAX_IMAGE_BYTES // (1024 * 1024)}MB）。"
        text = await asyncio.to_thread(_describe_local_image, target, prompt or "")
        return f"[{target.name}] {text}"

    @filter.llm_tool(name="cap_memory_search")
    async def cap_memory_search(self, event: AstrMessageEvent, query: str):
        """在自己的记忆里搜索关键词（人物卡 + 情节），找不到就说找不到。

        Args:
            query(string): 要搜的词
        """
        if not _is_master(event):
            return "这个能力只对主人开放。"
        q = (query or "").strip()
        if not q:
            return "要搜什么？"
        hits: list[str] = []
        for path in MEMORY_DIR.rglob("*.json"):
            try:
                raw = path.read_text(encoding="utf-8-sig")
            except OSError:
                continue
            if q not in raw:
                continue
            for line in raw.split(","):
                if q in line and len(line) > 8:
                    hits.append(line.strip()[:120])
            if len(hits) >= 8:
                break
        return "\n".join(hits[:8]) if hits else "没搜到。"

    # ---------------- 写操作（先确认） ----------------

    def _queue_write(self, action: dict, summary: str, event: AstrMessageEvent) -> str:
        """按会话隔离待确认动作——不能让 A 会话排队的动作被 B 会话确认。"""
        sid = str(getattr(event, "unified_msg_origin", "") or "")
        self.pending[sid] = {
            "action": action,
            "summary": summary,
            "at": time.time(),
        }
        self._save_state()
        return f"这个动作会改东西，我先不动手。要做的：{summary}。你回「确认」我就执行（10 分钟内有效）。"

    def _save_state(self) -> None:
        # 待确认动作是内存态（10 分钟 TTL），不落盘——
        # 落盘但重启不读回只会留下误导性的死数据。
        return

    @filter.llm_tool(name="cap_media_process")
    async def cap_media_process(
        self,
        event: AstrMessageEvent,
        input_path: str,
        output_path: str,
        args: str = "-y",
    ):
        """用 ffmpeg 处理音视频/图片（写操作，会生成新文件，需要确认）。

        Args:
            input_path(string): 输入文件绝对路径
            output_path(string): 输出文件绝对路径（必须在 D:\\whale-astrbot\\data\\media 下）
            args(string): ffmpeg 参数，放在 -i 之后、输出文件之前。
                正确示例：-vf "fps=12" / -vf "scale=480:-2" / -vf "fps=12,scale=480:-2" / -s 480x360
                注意：缩放用 -vf scale=宽:-2 或 -s 宽x高，不要写 -s 480:-2（-s 不支持 -2）
        """
        if not _is_master(event):
            return "这个能力只对主人开放。"
        # 输出必须落在媒体目录内，且不允许模型覆写任意系统文件
        try:
            out = Path(output_path).resolve()
            MEDIA_ROOT.mkdir(parents=True, exist_ok=True)
            if not str(out).startswith(str(MEDIA_ROOT.resolve()) + "\\"):
                return f"输出路径必须在 {MEDIA_ROOT} 下。"
        except OSError:
            return "输出路径不合法。"
        # 过滤掉会改变输入/强制覆盖的参数（-i/-y/-f 由代码自己控制）
        # 用 shlex.split 处理引号：-vf "fps=12,scale=480:-2" 不能被拆成带引号的 token
        import shlex

        try:
            parts = shlex.split(str(args or ""))
        except ValueError:
            parts = str(args or "").split()
        safe = [
            a
            for a in parts
            if a not in ("-y", "-i", "-f") and not a.startswith("-i")
        ]
        return self._queue_write(
            {
                "kind": "media",
                # ffmpeg 参数顺序：-i 之前只能放输入选项，-vf/-s/-r 这类输出选项
                # 必须放在 -i 之后、输出文件之前，否则报
                # "trying to apply an input option to an output file"
                "cmd": [str(FFMPEG), "-i", input_path, *safe, output_path],
            },
            f"用 ffmpeg 把 {input_path} 处理成 {output_path}",
            event,
        )

    @filter.llm_tool(name="cap_desktop")
    async def cap_desktop(
        self, event: AstrMessageEvent, action: str, text: str = ""
    ):
        """操作桌面（写操作，会动鼠标键盘，需要确认）。action 例：screenshot / click / type。

        Args:
            action(string): screenshot / click / type
            text(string): type 时要输入的文字
        """
        if not _is_master(event):
            return "这个能力只对主人开放。"
        return self._queue_write(
            {"kind": "desktop", "action": action, "text": text},
            f"在桌面上执行 {action} {text[:20]}",
            event,
        )

    # ---------------- 提醒 ----------------

    @filter.on_llm_request()
    async def inject_reminder_status(
        self, event: AstrMessageEvent, req: ProviderRequest
    ) -> None:
        """提醒发失败时，下一轮对话里告诉她一声（别让主人以为提醒还在）。"""
        # C-63：提醒内容可能是主人私事；只给主人私聊，且不替群聊消费通知。
        if not _is_master(event) or _is_group_event(event):
            return
        try:
            data = json.loads(REMINDERS_FILE.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return
        if not isinstance(data, list):
            return
        failed = [
            it
            for it in data
            if it.get("status") == "failed" and not it.get("notifiedFailed")
        ]
        if not failed:
            return
        lines = [f"- {it.get('text')}（{it.get('error') or '发送失败'}）" for it in failed[-3:]]
        req.system_prompt += (
            "\n\n【提醒发送失败】下面这些提醒没能发出去：\n"
            + "\n".join(lines)
            + "\n如果主人问起，就说清楚没发成；不用主动道歉，但别装作发过了。\n"
        )
        # 标记已告知（读-改-写要跨进程加锁：relay 也在写这个文件）
        for it in failed:
            it["notifiedFailed"] = True
        try:
            with _RemindersLock():
                current = json.loads(REMINDERS_FILE.read_text(encoding="utf-8"))
                if isinstance(current, list):
                    ids = {it.get("id") for it in failed}
                    for it in current:
                        if it.get("id") in ids:
                            it["notifiedFailed"] = True
                    REMINDERS_FILE.write_text(
                        json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8"
                    )
        except Exception:  # noqa: BLE001
            pass

    def _relay(self, method: str, path: str, payload: dict | None = None) -> dict:
        import urllib.parse
        import urllib.request

        # C-45：动态的 target 由调用方按 URL 段编码（quote(target, safe="")）；
        # 这里不再对整条 path 再 quote 一次（会双重编码 %），也不再保留 / ? & =。
        url = "http://127.0.0.1:8787" + path
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url, data=data, headers={"Content-Type": "application/json"}, method=method
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)[:160]}

    @filter.llm_tool(name="cap_list_reminders")
    async def cap_list_reminders(self, event: AstrMessageEvent, status: str = "pending"):
        """看主人还有哪些提醒没到点（他说「我有哪些提醒」时用）。

        Args:
            status(string): pending（待提醒，默认）/ done / failed / cancelled / 空=全部
        """
        if not _is_master(event):
            return "这个能力只对主人开放。"
        q = f"?status={urllib.parse.quote(status)}" if status else ""
        data = self._relay("GET", "/api/reminders" + q)
        items = data.get("items") or []
        if not items:
            return "没有待提醒的事。"
        lines = []
        for it in items[-10:]:
            at = it.get("at")
            when = (
                time.strftime("%m-%d %H:%M", time.localtime(int(at) / 1000))
                if at
                else "?"
            )
            lines.append(f"- {it.get('text')}（{when}，{it.get('status')}，id={it.get('id')}）")
        return "\n".join(lines)

    @filter.llm_tool(name="cap_update_reminder")
    async def cap_update_reminder(
        self,
        event: AstrMessageEvent,
        target: str,
        new_text: str = "",
        new_at: str = "",
    ):
        """改一条还没到点的提醒（改内容或改时间）。

        Args:
            target(string): 提醒的 id，或者内容里的几个字（比如「晾衣服」）
            new_text(string): 新内容，不改就留空
            new_at(string): 新时间 HH:MM（过了今天就明天），不改就留空
        """
        if not _is_master(event):
            return "这个能力只对主人开放。"
        payload: dict = {}
        if str(new_text).strip():
            payload["text"] = str(new_text).strip()
        if str(new_at).strip():
            try:
                hh, mm = [int(x) for x in str(new_at).split(":")]
                now = time.localtime()
                tgt = time.mktime(
                    (now.tm_year, now.tm_mon, now.tm_mday, hh, mm, 0, 0, 0, -1)
                )
                if tgt <= time.time():
                    tgt += 86400
                payload["at"] = int(tgt * 1000)
            except Exception:  # noqa: BLE001
                return "时间格式不对，用 HH:MM，比如 08:30。"
        if not payload:
            return "没说要改什么（new_text 或 new_at 至少给一个）。"
        target_q = urllib.parse.quote(str(target or ""), safe="")
        data = self._relay("POST", f"/api/reminders/{target_q}/update", payload)
        if not data.get("ok"):
            return f"没改成：{data.get('error')}"
        it = data.get("item") or {}
        return f"改好了：{it.get('text')}（id={it.get('id')}）"

    @filter.llm_tool(name="cap_cancel_reminder")
    async def cap_cancel_reminder(self, event: AstrMessageEvent, target: str):
        """取消一条还没到点的提醒（主人说「不用提醒了」时用）。

        Args:
            target(string): 提醒的 id，或者内容里的几个字（比如「晾衣服」）
        """
        if not _is_master(event):
            return "这个能力只对主人开放。"
        target_q = urllib.parse.quote(str(target or ""), safe="")
        data = self._relay("POST", f"/api/reminders/{target_q}/cancel", {})
        if not data.get("ok"):
            return f"没取消成：{data.get('error')}"
        it = data.get("item") or {}
        return f"取消了：{it.get('text')}"

    @filter.llm_tool(name="cap_remind")
    async def cap_remind(
        self,
        event: AstrMessageEvent,
        text: str,
        minutes: str = "",
        at: str = "",
    ):
        """设置一个到点提醒（到点会真的发微信，不是只在嘴上答应）。

        Args:
            text(string): 提醒内容，比如“晾衣服”
            minutes(string): 多少分钟后提醒，纯数字
            at(string): 或具体时间 HH:MM（和 minutes 二选一）
        """
        if not _is_master(event):
            return "这个能力只对主人开放。"
        payload: dict = {"text": str(text)[:200]}
        try:
            minutes_val = int(str(minutes).strip()) if str(minutes).strip() else 0
        except ValueError:
            minutes_val = 0
        if minutes_val > 0:
            payload["minutes"] = minutes_val
        elif at:
            try:
                hh, mm = [int(x) for x in str(at).split(":")]
                now = time.localtime()
                target = time.mktime(
                    (now.tm_year, now.tm_mon, now.tm_mday, hh, mm, 0, 0, 0, -1)
                )
                if target <= time.time():
                    target += 86400  # 过了今天就明天
                payload["at"] = int(target * 1000)
            except Exception:  # noqa: BLE001
                return "时间格式不对，用 HH:MM，比如 22:30。"
        else:
            return "要告诉我是多少分钟后，还是具体几点。"
        try:
            import urllib.request

            req = urllib.request.Request(
                "http://127.0.0.1:8787/api/reminders",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            if data.get("ok"):
                when = (
                    f"{minutes} 分钟后"
                    if minutes
                    else f"{at}"
                )
                return f"设好了：{when}提醒你「{text}」。到点会真的发微信。"
            return f"没设上：{data.get('error')}"
        except Exception as exc:  # noqa: BLE001
            return f"设提醒失败：{exc}"

    # ---------------- 确认闸 ----------------

    @filter.on_llm_request()
    async def confirm_gate(
        self, event: AstrMessageEvent, req: ProviderRequest
    ) -> None:
        # 第一道：只认主人（否则任何陌生人回一句“确认”就能执行写操作）；C-63 排除群聊
        if not _is_master(event) or _is_group_event(event):
            return
        text = (req.prompt or "").strip()
        if not CONFIRM_WORDS.match(text):
            return
        sid = str(getattr(event, "unified_msg_origin", "") or "")
        entry = self.pending.get(sid)
        if not entry:
            return
        # 第二道：过期作废
        if time.time() - float(entry.get("at") or 0) > PENDING_TTL:
            self.pending.pop(sid, None)
            self._save_state()
            req.system_prompt += (
                "\n\n【待确认动作已过期】超过 10 分钟，请重新发起。\n"
            )
            return
        action = entry["action"]
        summary = entry.get("summary") or ""
        self.pending.pop(sid, None)
        self._save_state()
        ok, detail = await asyncio.to_thread(self._execute_pending, action)
        req.system_prompt += (
            f"\n\n【待确认动作已执行】{summary}。"
            f"结果：{'成功' if ok else '失败'}。{detail[:300]}\n"
        )

    def _execute_pending(self, action: dict) -> tuple[bool, str]:
        kind = action.get("kind")
        try:
            if kind == "media":
                # ffmpeg 把日志写 stderr、stdout 为空，不能复用 _run 的 JSON 判定
                proc = subprocess.run(
                    action["cmd"], capture_output=True, timeout=300
                )
                detail = (proc.stderr or b"").decode("utf-8", "replace")[-300:]
                return proc.returncode == 0, detail
            if kind == "desktop":
                cmd = [str(WHALE_PYTHON), str(DESKTOP)]
                if action.get("action") == "screenshot":
                    cmd.append("screenshot")
                elif action.get("action") == "type":
                    cmd += ["type", str(action.get("text") or "")]
                else:
                    cmd.append(str(action.get("action")))
                data = _run(cmd, 60)
                return bool(data.get("ok")), str(data)[:300]
        except Exception as exc:  # noqa: BLE001
            return False, str(exc)
        return False, "未知动作"
